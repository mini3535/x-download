"""Generated credentials, legacy upgrades and signed-in password changes on temporary sites."""
import io
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import accounts
from backend.accounts import AccountError, Accounts, PASSWORD_CHARS
from backend.invite_app import create_app

ORIGIN = 'https://media.example.test:8443'
CHANGE = '/api/auth/password'


class PasswordTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_DATA=directory, XDOWNLOAD_ORIGIN=ORIGIN,
                                     XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_SPOOL=directory + '/cache',
                                     XDOWNLOAD_DIRECT_HTTPS='0'))
        self.db = Accounts(Path(directory))

    def cli(self, *args, tty=True):
        output = io.StringIO()
        with (patch.object(sys, 'argv', ['accounts', *args]), patch.object(sys, 'stdout', output),
              patch.object(output, 'isatty', return_value=tty), patch.object(sys, 'stderr', io.StringIO())):
            accounts.main()
        return output.getvalue()

    def test_first_password_is_random_usable_and_only_shown_once(self):
        output = self.cli('init-admin')
        self.assertIn('登录账号  admin', output)
        self.assertNotIn('/login#', output)
        password = re.search(r'^初始密码  (\S+)$', output, re.M)[1]
        self.assertEqual(len(password), 20)
        self.assertTrue(set(password) <= set(PASSWORD_CHARS))
        session = self.db.authenticate('admin', password)
        self.assertNotIn(password.encode(), self.db.path.read_bytes())
        for args in (['list'], ['init-admin'], ['init-admin', '--replace-pending']):
            repeated = self.cli(*args)
            self.assertNotIn(password, repeated)
            self.assertNotIn('初始密码', repeated)
        self.assertEqual(self.db.lookup(session)['name'], 'admin')
        self.assertTrue(self.db.authenticate('admin', password))

    def test_concurrent_initialization_has_one_winner(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.db.initialize_admin(), range(2)))
        self.assertEqual(results.count(None), 1)
        self.assertTrue(self.db.authenticate('admin', next(filter(None, results))))

    def test_only_legacy_upgrade_cancels_a_sole_pending_admin_link(self):
        token = self.db.issue('admin')
        self.assertIsNone(self.db.initialize_admin())
        password = self.db.initialize_admin(replace_pending=True)
        self.assertTrue(self.db.authenticate('admin', password))
        with self.assertRaises(AccountError):
            self.db.authenticate('admin', secrets.token_urlsafe(20), token)
        self.assertIsNone(self.db.list_users()[0]['invite_until'])

    def test_multiple_users_or_disabled_admin_are_left_alone(self):
        admin = self.db.issue('admin')
        self.db.enable('admin', False)
        self.assertIsNone(self.db.initialize_admin(replace_pending=True))
        with self.assertRaises(AccountError):
            self.db.generate_password('admin', reset=True)
        self.db.enable('admin', True)
        self.assertIsNone(self.db.initialize_admin(replace_pending=True))
        admin = self.db.issue('admin')
        other = self.db.generate_password('member')
        self.assertIsNone(self.db.initialize_admin(replace_pending=True))
        self.assertTrue(self.db.authenticate('member', other))
        self.assertTrue(self.db.authenticate('admin', secrets.token_urlsafe(20), admin))

    def test_no_password_or_account_changes_when_redirected(self):
        for args in (['init-admin'], ['create', 'admin']):
            with self.assertRaises(SystemExit):
                self.cli(*args, tty=False)
        self.assertEqual(self.db.list_users(), [])
        token = self.db.issue('admin')
        with self.assertRaises(SystemExit):
            self.cli('init-admin', '--replace-pending', tty=False)
        password = secrets.token_urlsafe(20)
        session = self.db.authenticate('admin', password, token)
        with self.assertRaises(SystemExit):
            self.cli('reset', 'admin', tty=False)
        self.assertIsNotNone(self.db.lookup(session))
        self.assertTrue(self.db.authenticate('admin', password))

    def test_create_reset_and_optional_invites(self):
        output = self.cli('create', 'alice')
        password = re.search(r'^初始密码  (\S+)$', output, re.M)[1]
        session = self.db.authenticate('alice', password)
        with self.assertRaises(AccountError):
            self.db.generate_password('alice')
        with self.assertRaises(AccountError):
            self.db.generate_password('typo', reset=True)
        new = re.search(r'^新密码  (\S+)$', self.cli('reset', 'alice'), re.M)[1]
        self.assertNotEqual(password, new)
        self.assertIsNone(self.db.lookup(session))
        self.assertTrue(self.db.authenticate('alice', new))
        link = self.cli('reset', 'alice', '--hours', '1')
        self.assertIn('/login#alice/', link)
        token = link.strip().rsplit('/', 1)[1]
        self.assertTrue(self.db.authenticate('alice', password, token))
        self.assertIn('/login#member/', self.cli('invite', 'member'))
        self.assertIn('新密码', self.cli('reset', 'member'))

    def test_a_concurrent_logout_cannot_be_undone_by_changing_a_password(self):
        password = self.db.initialize_admin()
        session = self.db.authenticate('admin', password)
        uid = self.db.lookup(session)['id']
        self.db.logout(session)
        with self.assertRaises(AccountError):
            self.db.change_password(uid, session, password, secrets.token_urlsafe(20))
        self.assertIsNone(self.db.lookup(session))
        self.assertTrue(self.db.authenticate('admin', password))

    def site(self):
        return self.enterContext(TestClient(create_app(), base_url=ORIGIN, headers={'Origin': ORIGIN}))

    def test_change_rotates_session_and_preserves_other_accounts(self):
        c = self.site()
        password = self.db.initialize_admin()
        other_session = self.db.authenticate('admin', password)
        other_user = self.db.authenticate('alice', self.db.generate_password('alice'))
        login = {'name': 'admin', 'password': password}
        self.assertEqual(c.post('/api/auth/login', json=login).status_code, 200)
        old = c.cookies['__Host-xd_session']
        new = secrets.token_urlsafe(20)
        response = c.post(CHANGE, json={'current_password': password, 'new_password': new})
        self.assertEqual(response.json(), {'success': True})
        self.assertIn('no-store', response.headers['cache-control'])
        for required in ('__Host-xd_session=', 'Secure', 'HttpOnly', 'SameSite=strict', 'Path=/'):
            self.assertIn(required, response.headers['set-cookie'])
        self.assertNotEqual(old, c.cookies['__Host-xd_session'])
        self.assertIsNone(self.db.lookup(other_session))
        self.assertIsNone(self.db.lookup(old))
        self.assertEqual(self.db.lookup(other_user)['name'], 'alice')
        self.assertEqual(c.get('/api/me').json(), {'name': 'admin'})
        c.post('/api/auth/logout')
        self.assertEqual(c.post('/api/auth/login', json=login).status_code, 401)
        self.assertEqual(c.post('/api/auth/login', json={**login, 'password': new}).status_code, 200)
        self.assertNotIn(new.encode(), self.db.path.read_bytes())

    def test_change_requires_original_session_origin_and_current_password(self):
        c = self.site()
        password = self.db.initialize_admin()
        body = {'current_password': password, 'new_password': secrets.token_urlsafe(20)}
        self.assertEqual(c.post(CHANGE, json=body).status_code, 401)
        c.post('/api/auth/login', json={'name': 'admin', 'password': password})
        session = c.cookies['__Host-xd_session']
        self.assertEqual(c.post(CHANGE, json=body, headers={'Origin': 'https://other.example'}).status_code, 403)
        for update in ({'name': 'other'}, {'new_password': 'short'}, {'new_password': password},
                       {'new_password': 123}, {'current_password': secrets.token_urlsafe(20)}):
            self.assertEqual(c.post(CHANGE, json={**body, **update}).status_code, 400)
        self.assertEqual(c.post(CHANGE, json=body).status_code, 429)
        self.assertEqual(c.cookies['__Host-xd_session'], session)
        self.assertIsNotNone(self.db.lookup(session))
        self.assertTrue(self.db.authenticate('admin', password))
