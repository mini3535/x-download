"""Functional checks for the dedicated site. Source and media responses are local fixtures."""
import asyncio
import copy
import hashlib
import re
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from backend import media_api as media, live_api as live, cookies, site_wechat, wechat
from backend.accounts import AccountError, Accounts, DownloadLimit, HASHER, public_origin, SESSION_TTL
from backend.invite_app import create_app, prepare_spool, sweep, TransferLimit, Window
from backend.live_rooms import Variant
from backend.sharing import member, valid_source, MediaGrants

ORIGIN = 'https://video.example.org'
PUBLIC = 'https://www.bilibili.com/video/BV1234'
ROOM = 'https://live.douyin.com/123'
MEDIA = 'https://media.example.org/sample.mp4'
LIVE = 'https://media.example.org/list.m3u8'
DETAIL = {'source': PUBLIC, 'title':'示例', 'url':MEDIA, 'formats':[
    {'format_id':'demo', 'url':MEDIA, 'acodec':'none'}]}
TEST_PASS = 'sample-password-for-local-tests'


class ConfigTests(unittest.TestCase):
    def test_loopback_and_tls(self):
        for origin in ('http://127.0.0.1:18113', ORIGIN):
            with patch.dict(os.environ, XDOWNLOAD_ORIGIN=origin):
                self.assertEqual(public_origin(),origin)
        for origin in ('http://video.example.org','http://0.0.0.0:18113', 'https://video.example.org/path'):
            with patch.dict(os.environ, XDOWNLOAD_ORIGIN=origin), self.assertRaises(ValueError):
                public_origin()

    def test_opt_in(self):
        with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'), self.assertRaises(RuntimeError):
            create_app()
        with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1'), self.assertRaises(HTTPException):
            member(Request({'type':'http'}))

    def test_spool_requires_dedicated_directory(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'notes';path.write_text('keep')
            with self.assertRaises(RuntimeError):
                prepare_spool(path.parent)
            self.assertEqual(path.read_text(),'keep')
            prepare_spool(path.parent/'isolated')
            (path.parent/'isolated/jobs/old').write_text('expired')
            prepare_spool(path.parent/'isolated')
            self.assertFalse((path.parent/'isolated/jobs/old').exists())
            self.assertEqual(path.read_text(),'keep')

    def test_budget_replenishes(self):
        budget=Window(2)
        with patch('backend.invite_app.time.monotonic', side_effect=[1,2,3,4,62]):
            self.assertEqual([budget.allow(x) for x in ('a','a','a','b','a')],[True,True,False,True,True])

    def test_grants_expire_by_account(self):
        store = MediaGrants(3)
        store.parsed(1, DETAIL)
        self.assertTrue(store.allows(1,'media',MEDIA))
        self.assertFalse(store.allows(2,'media',MEDIA))
        with patch('backend.sharing.time.monotonic',return_value=time.monotonic()+3601):
            self.assertFalse(store.allows(1,'media',MEDIA))
        self.assertTrue(valid_source(PUBLIC))
        self.assertFalse(valid_source('https://unsupported.example.org/a'))

    def test_one_winner_for_same_invitation(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td));token=db.issue('member1')
            def activate(_):
                try:return bool(db.authenticate('member1',TEST_PASS,token))
                except AccountError:return False
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sum(pool.map(activate,[1,2])),1)

    def test_invite_expiry_reissue_and_reset(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td));token=db.issue('member1',hours=1)
            with patch('backend.accounts.time.time',return_value=time.time()+3601), self.assertRaises(AccountError):
                db.authenticate('member1',TEST_PASS,token)
            new=db.issue('member1')
            with self.assertRaises(AccountError):db.authenticate('member1',TEST_PASS,token)
            session=db.authenticate('member1',TEST_PASS,new)
            self.assertIsNotNone(db.lookup(session))
            with patch('backend.accounts.time.time',return_value=time.time()+SESSION_TTL+1):
                self.assertIsNone(db.lookup(session))
            reset=db.issue('member1',reset=True)
            self.assertIsNone(db.lookup(session))
            self.assertTrue(db.lookup(db.authenticate('member1',TEST_PASS+'2',reset)))
            self.assertEqual(db.path.stat().st_mode & 0o777,0o600)

    def test_member_policy_and_atomic_daily_download_limit(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td))
            token=db.provision('member1', member_days=1, daily_limit=2, max_sessions=1)
            session=db.authenticate('member1',TEST_PASS,token)
            uid=db.lookup(session)['id']
            db.reserve_download(uid,source=PUBLIC,title='第一条')
            db.reserve_download(uid,source=PUBLIC,title='第二条')
            with self.assertRaisesRegex(AccountError,'次数已用完'):
                db.reserve_download(uid,source=PUBLIC,title='第三条')
            self.assertEqual(len(db.download_history(uid)),2)
            db.update_policy('member1',daily_limit=5,max_sessions=1)
            db.reserve_download(uid,source=PUBLIC,title='第三条')
            db.update_policy('member1',member_days=None,tier='lifetime',daily_limit=None)
            self.assertIsNone(db.list_members()[0]['member_until'])
            self.assertEqual(db.list_members()[0]['tier'],'lifetime')
            self.assertIsNone(db.list_members()[0]['daily_limit'])

    def test_admin_role_initialized_and_member_expiry_revokes_lookup(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td))
            password=db.initialize_admin()
            session=db.authenticate('admin',password)
            self.assertEqual(db.lookup(session)['role'],'admin')
            token=db.provision('member1',member_days=1)
            member_session=db.authenticate('member1',TEST_PASS,token)
            with patch('backend.accounts.time.time',return_value=time.time()+86401):
                self.assertIsNone(db.lookup(member_session))
                with self.assertRaises(AccountError): db.authenticate('member1',TEST_PASS)

    def test_parallel_download_reservations_and_utc_reset(self):
        with tempfile.TemporaryDirectory() as td:
            store = Accounts(Path(td))
            midnight = 21000 * 86400
            with patch('backend.accounts.time.time', return_value=midnight - 10):
                token = store.provision('bounded', daily_limit=3)
                uid = store.lookup(store.authenticate('bounded', TEST_PASS, token))['id']
            gate = threading.Barrier(8)

            def reserve(i):
                gate.wait(timeout=10)
                try:
                    return store.reserve_download(uid, source=PUBLIC, title=f'作品 {i}')
                except DownloadLimit:
                    return None

            with patch('backend.accounts.time.time', return_value=midnight - 1):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    accepted = [record for record in pool.map(reserve, range(8)) if record is not None]
                self.assertEqual(len(accepted), 3)
                self.assertEqual(store.list_members(uid)[0]['used_today'], 3)
                self.assertEqual(store.list_members(uid)[0]['quota_resets_at'], midnight)
                store.finish_download(accepted[0], 'refunded')
                store.reserve_download(uid, source=PUBLIC)
                with self.assertRaises(DownloadLimit):
                    store.reserve_download(uid, source=PUBLIC)
            with patch('backend.accounts.time.time', return_value=midnight):
                self.assertEqual(store.list_members(uid)[0]['used_today'], 0)
                store.reserve_download(uid, source=PUBLIC)
                self.assertEqual(store.list_members(uid)[0]['used_today'], 1)
                self.assertEqual(len(store.download_history(uid)), 5)

    def test_legacy_schema_keeps_passwords_and_sessions_without_restoring_expired_login(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'accounts.sqlite3'
            now = int(time.time())
            password_hash = HASHER.hash(TEST_PASS)
            admin_token, member_token = 'a' * 43, 'b' * 43
            with sqlite3.connect(path) as db:
                db.execute('''CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                    password_hash TEXT, enabled INTEGER NOT NULL DEFAULT 1, invite_hash BLOB UNIQUE,
                    invite_until INTEGER)''')
                db.execute('''CREATE TABLE sessions (digest BLOB PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id), expires INTEGER NOT NULL)''')
                db.executemany('INSERT INTO users(id,name,password_hash,enabled) VALUES (?,?,?,?)',
                               [(1, 'admin', password_hash, 1), (2, 'legacy', password_hash, 1),
                                (3, 'disabled', password_hash, 0)])
                for uid, token in enumerate((admin_token, member_token), 1):
                    db.execute('INSERT INTO sessions VALUES (?,?,?)',
                               (hashlib.sha256(token.encode()).digest(), uid, now + SESSION_TTL))
            store = Accounts(Path(td))
            self.assertEqual(store.lookup(admin_token)['role'], 'admin')
            self.assertEqual(store.lookup(member_token)['role'], 'member')
            self.assertIsNone(store.initialize_admin())
            legacy = store.list_members(2)[0]
            self.assertEqual((legacy['member_until'], legacy['daily_limit'], legacy['max_sessions']), (None, None, 5))
            self.assertFalse(store.list_members(3)[0]['enabled'])
            self.assertTrue(store.authenticate('admin', TEST_PASS))
            self.assertTrue(store.authenticate('legacy', TEST_PASS))
            store.update_policy('legacy', member_days=1)
            with patch('backend.accounts.time.time', return_value=now + 86410):
                self.assertIsNone(store.lookup(member_token))
                store.update_policy('legacy', member_days=10)
                self.assertIsNone(store.lookup(member_token))
                self.assertTrue(store.authenticate('legacy', TEST_PASS))
            self.assertEqual(Accounts(Path(td)).list_members(2)[0]['max_sessions'], 5)

    def test_web_policy_rejects_bool_and_protects_admin(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td)); password=db.initialize_admin(); token=db.provision('member1')
            with self.assertRaises(AccountError): db.update_policy('member1', daily_limit=True)
            with self.assertRaises(AccountError): db.update_policy('member1', max_sessions=True)
            with self.assertRaises(AccountError): db.enable('admin', False, web=True)
            with self.assertRaises(AccountError): db.provision('admin')
            self.assertTrue(db.authenticate('member1', TEST_PASS, token))
            db.update_policy('member1', member_days=None, tier='lifetime')
            rows=db.list_members()
            member=next(row for row in rows if row['name']=='member1')
            self.assertIsNone(member['member_until'])
            self.assertEqual(db.list_users()[0]['name'], 'admin')
            self.assertTrue(password)

    def test_old_record_table_migrates_and_signed_urls_are_not_stored(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'accounts.sqlite3'
            import sqlite3
            with sqlite3.connect(path) as db:
                db.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY,name TEXT UNIQUE NOT NULL,password_hash TEXT,enabled INTEGER NOT NULL DEFAULT 1,invite_hash BLOB UNIQUE,invite_until INTEGER); CREATE TABLE sessions(digest BLOB PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),expires INTEGER NOT NULL); CREATE TABLE download_records(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),created_at INTEGER NOT NULL,source TEXT NOT NULL DEFAULT '',title TEXT NOT NULL DEFAULT '',kind TEXT NOT NULL DEFAULT 'video');")
                db.execute("INSERT INTO users(name) VALUES ('member1')")
                db.execute("INSERT INTO download_records(user_id,created_at,source,title,kind) VALUES (1,1,'old','old','video')")
            store=Accounts(Path(td))
            with store.connect() as db:
                self.assertIn('status',{r[1] for r in db.execute('PRAGMA table_info(download_records)')})
                self.assertEqual(db.execute('SELECT status FROM download_records').fetchone()[0], 'ready')
            token=store.provision('member2', daily_limit=2)
            uid=store.lookup(store.authenticate('member2',TEST_PASS,token))['id']
            store.reserve_download(uid,source=PUBLIC+'?token=secret',title='作品 https://media.example/a?sig=secret')
            row=store.download_history(uid)[0]
            self.assertEqual(row['source'],'bilibili.com')
            self.assertNotIn('secret',str(row))



class TransferLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_limits_apply_until_the_body_finishes_and_release_on_cancellation(self):
        release = asyncio.Event()
        arrived = asyncio.Queue()
        messages = []

        async def app(scope, receive, send):
            if scope['method'] == 'HEAD':
                return
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            arrived.put_nowait(scope['xd_member'])
            await release.wait()
            await send({'type': 'http.response.body', 'body': b'ok'})

        async def send(message):
            messages.append(message)

        limit = TransferLimit(app)

        async def transfer(member_id, method='GET'):
            await limit({'type': 'http', 'path': '/api/stream', 'method': method,
                         'xd_member': member_id}, None, send)

        tasks = []
        try:
            for owner in (1, 2, 3):
                tasks.extend(asyncio.create_task(transfer(owner)) for _ in range(6))
            for _ in range(18):
                await asyncio.wait_for(arrived.get(), timeout=2)
            self.assertEqual(limit.total, 18)
            await transfer(4)
            self.assertEqual(messages[-2]['status'], 429)
            await transfer(1, 'HEAD')
            self.assertEqual(limit.total, 18)
            tasks[6].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await tasks[6]
            self.assertEqual(limit.total, 17)
            await transfer(1)
            self.assertEqual(messages[-2]['status'], 429)
            tasks.append(asyncio.create_task(transfer(4)))
            self.assertEqual(await asyncio.wait_for(arrived.get(), timeout=2), 4)
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual((limit.total, limit.members), (0, {}))


class SiteTests(unittest.TestCase):
    def setUp(self):
        td=self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,XDOWNLOAD_DATA=td,XDOWNLOAD_SPOOL=td+'/cache',XDOWNLOAD_ORIGIN=ORIGIN,XDOWNLOAD_INVITE_MODE='1'))
        for module, key in ((media,'_cache'),(media,'_download_jobs'),(live,'_recent_results'),(live,'_recordings')):
            self.enterContext(patch.object(module,key,{}))
        self.app=create_app()
        self.store=self.app.state.accounts
        self.c=self.enterContext(TestClient(self.app,base_url=ORIGIN,headers={'Origin':ORIGIN},follow_redirects=False))

    def activate(self,name='alice'):
        token=self.store.issue(name)
        r=self.c.post('/api/auth/activate',json={'name':name,'token':token,'password':TEST_PASS})
        self.assertEqual(r.status_code,200,r.text)
        return token,r

    def test_login_required_and_ready_probe(self):
        self.assertEqual(self.c.get('/').headers['location'],'/login')
        self.assertEqual(self.c.get('/readyz').status_code, 404)
        self.assertEqual(self.c.get('/readyz', headers={'Host':'127.0.0.1:18113'}).json(), {'ok':True,'mode':'invite'})
        login = self.c.get('/login')
        self.assertRegex(login.headers['x-xd-instance'], r'^[a-f0-9]{32}$')
        other = self.c.get('/login', headers={'Host':'other.example.org'})
        self.assertEqual(other.status_code, 400)
        self.assertEqual(other.headers['x-xd-instance'], login.headers['x-xd-instance'])
        self.assertNotIn('x-xd-instance', self.c.get('/api/me').headers)
        self.assertIn('登录账号',self.c.get('/login').text)
        for path in ['/api/health','/api/me','/api/live/media','/api/stream','/docs','/openapi.json']:
            self.assertEqual(self.c.get(path).status_code,401,path)
        self.assertEqual(self.c.post('/api/parse',json={'url':PUBLIC}).status_code,401)
        self.assertEqual(self.c.post('/api/auth/login',json={},headers={'Origin':'https://other.example'}).status_code,403)
        self.assertEqual(self.c.post('/api/auth/login',json={'name':'x'*33000}).status_code,413)

    def test_login_art_is_public_but_workbench_scripts_require_a_session(self):
        login_assets = ('theme.css', 'coast.svg', 'x-download-mark.svg', 'x-download-logo.svg')
        workbench_assets = ('workbench.css', 'workbench.js', 'platforms.js', 'conductor.svg', 'harbor.svg')
        for name in login_assets:
            response = self.c.get('/assets/' + name)
            self.assertEqual(response.status_code, 200, name)
            self.assertTrue(response.content)
        for name in workbench_assets:
            self.assertEqual(self.c.get('/assets/' + name).status_code, 401, name)
        self.activate()
        for name in workbench_assets:
            response = self.c.get('/assets/' + name)
            self.assertEqual(response.status_code, 200, name)
            self.assertIn('no-store', response.headers['cache-control'])

    def test_shared_homepage_is_personalized_only_after_login(self):
        self.assertEqual(self.c.get('/index.html').headers['location'], '/login')
        self.assertEqual(self.c.get('/assets/players/hls.min.js').status_code, 401)
        self.activate()
        template = (Path(__file__).resolve().parents[1] / 'web/index.html').read_text(encoding='utf-8')
        previous = None
        for path in ('/', '/index.html'):
            response = self.c.get(path)
            nonce = re.search(r"'nonce-([^']+)'", response.headers['content-security-policy'])[1]
            self.assertNotEqual(nonce, previous)
            previous = nonce
            page = response.text.replace(f'<script nonce="{nonce}">', '<script>')
            page, count = re.subn(r'<main data-member-id="[0-9]+" data-role="member" data-account="alice">', '<main>', page)
            self.assertEqual(count, 1)
            self.assertEqual(page, template)

    def test_lifecycle(self):
        token,r=self.activate()
        for part in ('__Host-xd_session=', 'Secure','HttpOnly','SameSite=strict','Path=/'):
            self.assertIn(part,r.headers['set-cookie'])
        self.assertEqual(self.c.get('/api/me').json()['name'],'alice')
        self.assertEqual(self.c.post('/api/auth/activate',json={'name':'alice','token':token,'password':TEST_PASS}).status_code,400)
        for path in ['/','/index.html']:
            r=self.c.get(path);self.assertIn('alice',r.text);self.assertNotIn('%%NONCE%%',r.text)
            self.assertIn('no-store',r.headers['cache-control']);self.assertIn('frame-ancestors',r.headers['content-security-policy'])
        self.assertEqual(self.c.get('/docs').status_code,404)
        self.assertEqual(self.c.post('/api/auth/logout').status_code,200)
        self.assertEqual(self.c.get('/api/me').status_code,401)

    def test_admin_api_validates_types_and_invitation_reset(self):
        admin_password=self.store.initialize_admin()
        admin=TestClient(self.app,base_url=ORIGIN,headers={'Origin':ORIGIN},follow_redirects=False)
        self.assertEqual(admin.post('/api/auth/login',json={'name':'admin','password':admin_password}).status_code,200)
        self.assertEqual(admin.post('/api/admin/invitations',json={'name':'member02','daily_limit':True}).status_code,400)
        created=admin.post('/api/admin/invitations',json={'name':'member02','tier':'vip','member_days':30,'daily_limit':2})
        self.assertEqual(created.status_code,200,created.text)
        self.assertEqual(admin.post('/api/admin/members/member02/enabled',json={'enabled':'false'}).status_code,400)
        old=created.json()['url'].split('/')[-1]
        replaced=admin.post('/api/admin/members/member02/invitation',json={'reset':False})
        self.assertEqual(replaced.status_code,200,replaced.text)
        self.assertNotEqual(old,replaced.json()['url'].split('/')[-1])
        self.assertEqual(admin.post('/api/admin/members/admin/enabled',json={'enabled':False}).status_code,400)


    def test_admin_dashboard_and_member_api_are_role_protected(self):
        admin_password=self.store.initialize_admin()
        self.activate('regular')
        self.activate('alice')
        self.assertEqual(self.c.get('/admin').headers['location'],'/membership')
        member_page = self.c.get('/membership')
        self.assertIn('data-admin="false"',member_page.text)
        for asset in ('membership.js', 'membership.css'):
            self.assertEqual(self.c.get('/assets/' + asset).status_code, 200)
        self.assertEqual(self.c.get('/api/admin/members').status_code,403)
        self.assertEqual(self.c.get('/api/admin/downloads').status_code,403)
        self.assertEqual(self.c.get('/api/me/downloads').status_code,200)
        admin=TestClient(self.app,base_url=ORIGIN,headers={'Origin':ORIGIN},follow_redirects=False)
        self.assertEqual(admin.post('/api/auth/login',json={'name':'admin','password':admin_password}).status_code,200)
        self.assertIn('data-admin="true"',admin.get('/admin').text)
        self.assertIn('data-admin="false"',admin.get('/membership').text)
        self.assertEqual(self.c.post('/api/admin/invitations',json={'name':'forbidden'}).status_code,403)
        admin=TestClient(self.app,base_url=ORIGIN,headers={'Origin':ORIGIN},follow_redirects=False)
        self.assertEqual(admin.post('/api/auth/login',json={'name':'admin','password':admin_password}).status_code,200)
        page=admin.get('/admin')
        self.assertEqual(page.status_code,200)
        self.assertIn('一次性邀请',page.text)
        created=admin.post('/api/admin/invitations',json={'name':'member02','member_days':30,'daily_limit':4,'max_sessions':1})
        self.assertEqual(created.status_code,200,created.text)
        self.assertIn('/login#member02/',created.json()['url'])
        listing=admin.get('/api/admin/members').json()['members']
        self.assertEqual(next(x for x in listing if x['name']=='member02')['daily_limit'],4)
        self.assertEqual(admin.post('/api/admin/members/member02/enabled',json={'enabled':False}).status_code,200)
        self.assertFalse(next(x for x in admin.get('/api/admin/members').json()['members'] if x['name']=='member02')['enabled'])
        self.assertEqual(self.c.post('/api/auth/login',json={'name':'alice','password':TEST_PASS}).status_code,200)
        self.store.enable('alice',False)
        self.assertEqual(self.c.get('/api/me').status_code,401)
        self.store.enable('alice',True)
        self.assertEqual(self.c.get('/api/me').status_code,401)

    def test_parser_grants_and_cookies(self):
        self.activate()
        with patch.object(media,'_parse_url',return_value=DETAIL) as parse:
            for i in range(2):self.assertTrue(self.c.post('/api/parse',json={'url':PUBLIC}).json()['success'])
            self.assertEqual(parse.call_count,1)
            with patch.object(media,'_proxy_stream',return_value=media.Response(b'demo',media_type='video/mp4')):
                self.assertEqual(self.c.get('/api/stream',params={'url':MEDIA}).content,b'demo')
            self.activate('bob')
            self.assertEqual(self.c.get('/api/stream',params={'url':MEDIA}).status_code,403)
            self.assertTrue(self.c.post('/api/parse',json={'url':PUBLIC}).json()['success'])
            self.assertEqual(parse.call_count,2)
        self.assertFalse(any(cookies.load_cookies().values()))
        self.assertEqual(cookies.cookie_header_for_url(PUBLIC),'')
        self.assertIsNone(cookies.ytdlp_cookiefile())
        health=self.c.get('/api/health').json();self.assertTrue(health['ok']);self.assertFalse(health['douyin_cookie'])

    def test_oversized_parse_is_returned_with_grants_but_not_retained(self):
        self.activate()
        data = {**DETAIL, 'desc': '图' * (media._SITE_CACHE_ENTRY_BYTES // 3 + 1)}
        with patch.object(media, '_parse_url', return_value=data) as parse:
            for _ in range(2):
                response = self.c.post('/api/parse', json={'url': PUBLIC})
                self.assertEqual(response.json()['data'], data)
            self.assertEqual(parse.call_count, 2)
            self.assertFalse(media._cache)
            self.assertTrue(self.app.state.grants.allows(1, 'media', MEDIA))

    def test_wechat_consent_and_cached_grants_are_scoped_to_the_account(self):
        self.activate()
        short = 'https://weixin.qq.com/sph/PublicExample'
        link = 'https://finder.video.qq.com/sample.mp4'
        with (patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC='0', XDOWNLOAD_WECHAT_ASK='1'),
              patch.object(wechat, '_official_feed', return_value={'feedInfo': {'description': '作品'},
                                                                  'authorInfo': {'nickname': '作者'}}),
              patch.object(site_wechat, '_mto_feed', return_value={'h264_url': link, 'author': '作者',
                                                                   'description': '作品'}) as public,
              patch.object(wechat, '_probe_format', return_value={'url': link, 'vcodec': 'h264', 'duration': 15})):
            self.assertEqual(self.c.get('/api/health').json()['wechat_mode'], 'ask')
            start = self.c.post('/api/parse', json={'url': short})
            self.assertTrue(start.json()['can_retry_mto'])
            self.assertFalse(self.app.state.grants.allows(1, 'media', link))
            public.assert_not_called()
            consent = {'url': short + '?tracking=private', 'wechat_mto': True, 'wechat_offer': start.json()['wechat_offer']}
            result = self.c.post('/api/parse', json=consent)
            self.assertEqual(result.json()['data']['url'], link)
            self.assertTrue(self.app.state.grants.allows(1, 'media', link))
            consent['wechat_offer'] = self.c.post('/api/parse', json={'url': short}).json()['wechat_offer']
            self.activate('bob')
            self.assertEqual(self.c.post('/api/parse', json=consent).status_code, 403)
            self.assertEqual(self.c.get('/api/stream', params={'url': link}).status_code, 403)
            self.assertTrue(self.c.post('/api/parse', json={'url': short}).json()['can_retry_mto'])
            public.assert_awaited_once_with(short)

    def test_site_reports_safe_parse_categories(self):
        self.activate()
        for reason, expected in [('Sign in to confirm', '登录'), ('HTTP Error 429', '频率'),
                                 ('HTTP Error 403', '拒绝'), ('站点仅允许访问公网媒体地址。', 'DNS'),
                                 ('timed out', 'x diagnose'), ('Fresh cookies are needed', '登录')]:
            with patch.object(media, '_parse_url', side_effect=RuntimeError(reason + ' ?token=hidden')):
                result = self.c.post('/api/parse', json={'url': PUBLIC}).json()
                self.assertIn(expected, result['error'])
                self.assertNotIn('hidden', result['error'])

    def test_jobs_are_private_and_limited(self):
        self.activate()
        self.app.state.grants.parsed(1,DETAIL)
        path='/api/download-jobs';body={'url':PUBLIC,'format_id':'demo'}
        with patch.object(media._download_executor,'submit'):
            response=self.c.post(path,json=body)
            self.assertEqual(response.status_code,202,response.text)
            uid=response.json()['job_id'];job=media._download_jobs[uid]
            self.assertEqual(Path(job['directory']).parent,self.app.state.job_dir/'1')
            self.assertEqual(self.c.post(path,json=body).status_code,429)
        output=Path(job['directory'])/'test.mp4';output.write_bytes(b'0123456789')
        job.update(output=str(output),status='ready')
        url=path+'/'+uid
        self.assertEqual(self.c.get(url+'/file',headers={'Range':'bytes=0-3'}).content,b'0123')
        self.activate('bob');self.assertEqual(self.c.get(url).status_code,404)
        self.assertEqual(self.c.get(url+'/file').status_code,404)
        self.assertEqual(self.c.post(path,json=body).status_code,403)
        self.assertTrue(output.is_file());job['updated_at']=time.time()-3610
        sweep(self.store);self.assertFalse(output.exists())

    def test_live_access_and_cleanup(self):
        self.activate()
        body={'url':ROOM};path='/api/live/recordings'
        with patch.object(live,'_validate_remote_url'),patch.object(live,'_room_details',return_value={'variants':[Variant('hd1','hls',LIVE)]}):
            d=self.c.post('/api/live/parse',json=body).json()['data']
        params={'url':d['source'],'result_id':d['result_id'],'stream_name':d['formats'][0]['stream_name']}
        with patch.object(live._record_executor,'submit'):
            r=self.c.post(path,json=params);self.assertEqual(r.status_code,202,r.text)
            uid=r.json()['data']['job_id']
            self.assertEqual(self.c.post(path,json=params).status_code,429)
        job=live._recordings[uid];record=Path(job['path']);self.assertEqual(record.parent,self.app.state.recording_dir/'1')
        record.parent.mkdir();record.write_bytes(b'12345')
        url=path+'/'+uid
        segment='https://media.example.org/s.ts'
        with patch.object(live,'_fetch_manifest',return_value=live._rewrite_manifest('#EXTM3U\ns.ts\n',LIVE,{})):
            self.assertEqual(self.c.get('/api/live/manifest',params={'url':LIVE}).status_code,200)
            self.assertTrue(self.app.state.grants.allows(1,'live',segment))
        self.activate('bob')
        self.assertEqual(self.c.post(path,json=params).status_code,409)
        self.assertEqual(self.c.get(url).status_code,404)
        self.assertEqual(self.c.post(url+'/stop').status_code,404)
        self.assertFalse(job['stop_event'].is_set())
        self.assertEqual(self.c.get('/api/live/manifest',params={'url':LIVE}).status_code,403)
        self.assertEqual(self.c.get('/api/live/media',params={'url':segment}).status_code,403)
        self.store.enable('alice',False);sweep(self.store);self.assertTrue(job['stop_event'].is_set())
        job.update(status='finished',bytes_written=5,updated_at=time.time()-43201)
        self.assertEqual(self.c.get(url+'/file').status_code,404)
        sweep(self.store);self.assertFalse(record.exists())

    def test_only_supported_sources(self):
        self.activate()
        with patch.object(media,'_parse_url') as parse:
            for path in ['parse','info','ytdlp','tkinfo','download']:
                self.assertEqual(self.c.post('/api/'+path,json={'url':'https://unsupported.example.org/a'}).status_code,400)
            parse.assert_not_called()
        for path in ['/api/gallery-download','/api/ytdlp-download']:
            self.assertEqual(self.c.get(path,params={'source':PUBLIC,'url':PUBLIC,'format_id':'hd'}).status_code,403)


    def test_media_file_completion_and_partial_transfer(self):
        self.activate()
        self.app.state.grants.parsed(1,DETAIL)
        def make_file(source,fmt,merge,folder,progress=None):
            file=folder/'test.mp4';file.write_bytes(b'0123456789');return file
        with patch.object(media,'_download_selected_file',side_effect=make_file):
            job=self.c.post('/api/download-jobs',json={'url':PUBLIC,'format_id':'demo'}).json()
            endpoint='/api/download-jobs/'+job['job_id']
            for _ in range(60):
                state=self.c.get(endpoint).json()
                if state['status']=='ready':break
                time.sleep(.01)
            self.assertEqual(state['status'],'ready')
            part=self.c.get(state['download_url'],headers={'Range':'bytes=3-5'})
            self.assertEqual((part.status_code,part.content),(206,b'345'))
            self.assertEqual(self.c.get(state['download_url']).content,b'0123456789')
            self.assertEqual(self.c.get(endpoint).status_code,404)
            quota = self.c.get('/api/me/download-quota').json()
            self.assertEqual(quota['used_today'], 1)
            self.assertEqual(len(self.store.download_history(1)), 1)

    def test_recording_reads_fixture_and_returns_only_to_creator(self):
        from io import BytesIO
        from unittest.mock import MagicMock
        self.activate()
        sample=b'FLV'+bytes(85)
        src='https://media.example.org/data.flv'
        with patch.object(live,'_validate_remote_url'),patch.object(live,'_room_details',return_value={'variants':[Variant('hd1','flv',src)]}):
            d=self.c.post('/api/live/parse',json={'url':ROOM}).json()['data']
        plan={'url':d['source'],'result_id':d['result_id'],'stream_name':d['formats'][0]['stream_name']}
        stream=MagicMock();stream.open.return_value=BytesIO(sample)
        with patch.object(live,'_new_streamlink_session'),patch.object(live,'_record_stream',return_value=stream):
            job=self.c.post('/api/live/recordings',json=plan).json()['data']
            endpoint='/api/live/recordings/'+job['job_id']
            for _ in range(60):
                state=self.c.get(endpoint).json()['data']
                if state['status']=='finished':break
                time.sleep(.01)
            self.assertEqual(state['status'],'finished',state)
            self.assertEqual(state['bytes_written'],len(sample))
            self.assertEqual(self.c.get(state['download_url']).content,sample)
            self.assertEqual(self.c.get(endpoint).status_code,404)

    def test_budget_rejects_new_tasks_on_low_disk(self):
        from types import SimpleNamespace
        self.activate()
        with patch('backend.invite_app.shutil.disk_usage',return_value=SimpleNamespace(free=12345)):
            for url in ['/api/download-jobs','/api/live/recordings']:
                self.assertEqual(self.c.post(url,json={}).status_code,507)

    def test_short_lived_auth_is_excluded_from_url_and_body(self):
        token,response=self.activate()
        self.assertEqual(response.json(), {'success':True})
        self.assertNotIn(token,self.c.get('/').text)
        self.assertNotIn(token,self.store.path.read_bytes().decode('latin-1'))
        self.assertNotIn(TEST_PASS,self.store.path.read_bytes().decode('latin-1'))
        self.assertEqual(self.c.get('/api/me').headers['referrer-policy'],'no-referrer')
