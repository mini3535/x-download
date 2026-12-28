"""Server accounts. Only the local management command can provision users."""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from backend.paths import ROOT

HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
SESSION_TTL = 12 * 3600
DEFAULT_ORIGIN = 'http://127.0.0.1:18113'
# Exclude visually similar characters when copying from an SSH terminal.
PASSWORD_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'


class AccountError(ValueError):
    """A message that may be displayed to the account holder."""


def public_origin() -> str:
    origin = os.getenv('XDOWNLOAD_ORIGIN', DEFAULT_ORIGIN).strip().rstrip('/').lower()
    url = urlsplit(origin)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.path or url.query or url.fragment or url.port == 0
            or not re.fullmatch(r'[a-z0-9.-]+(:\d+)?', url.netloc)
            or (url.scheme == 'http' and url.hostname not in ('127.0.0.1', 'localhost'))):
        raise ValueError('XDOWNLOAD_ORIGIN 需要完整的 HTTPS 站点地址，只有本机可使用 HTTP。')
    if url.port == (443 if url.scheme == 'https' else 80):
        return url.scheme + '://' + url.hostname
    return origin


def state_path() -> Path:
    return Path(os.getenv('XDOWNLOAD_DATA', ROOT / '.invite-data')).expanduser().resolve()


def account_name(value: str) -> str:
    name = value.strip().lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{2,31}', name):
        raise AccountError('账号需为 3–32 位，以英文字母或数字开头，可包含点、短横线和下划线。')
    return name


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode('utf-8')).digest()


def _validate_password(password: str) -> None:
    if not 12 <= len(password) <= 128 or not password.strip():
        raise AccountError('密码长度应为 12–128 个字符。')


def _new_session(db, user_id: int, now: int) -> str:
    session = secrets.token_urlsafe(32)
    db.execute('DELETE FROM sessions WHERE expires<=?', (now,))
    db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (_digest(session), user_id, now + SESSION_TTL))
    db.execute('''DELETE FROM sessions WHERE user_id=? AND rowid NOT IN
        (SELECT rowid FROM sessions WHERE user_id=? ORDER BY rowid DESC LIMIT 5)''', (user_id, user_id))
    return session


class Accounts:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / 'accounts.sqlite3'
        with self.connect() as db:
            self.path.chmod(0o600)
            db.executescript('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                    password_hash TEXT, enabled INTEGER NOT NULL DEFAULT 1,
                    invite_hash BLOB UNIQUE, invite_until INTEGER
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    digest BLOB PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                    expires INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS session_user ON sessions(user_id);
            ''')

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute('PRAGMA foreign_keys = ON')
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    @staticmethod
    def _assign_password(db, name: str) -> str:
        password = ''.join(secrets.choice(PASSWORD_CHARS) for _ in range(20))
        encoded = HASHER.hash(password)
        db.execute('''INSERT INTO users(name, password_hash) VALUES (?, ?)
                      ON CONFLICT(name) DO UPDATE SET password_hash=excluded.password_hash,
                      invite_hash=NULL, invite_until=NULL''', (name, encoded))
        db.execute('DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE name=?)', (name,))
        return password

    def initialize_admin(self, *, replace_pending=False) -> str | None:
        # Decide under the same lock as the write, including when two installers
        # run concurrently. Never replace a password somebody already set.
        with self.connect(write=True) as db:
            users = db.execute('SELECT * FROM users LIMIT 2').fetchall()
            if users:
                user = users[0]
                if not (replace_pending and len(users) == 1 and user['name'] == 'admin'
                        and user['enabled'] and user['password_hash'] is None and user['invite_hash']):
                    return None
            return self._assign_password(db, 'admin')

    def generate_password(self, name: str, *, reset=False) -> str:
        name = account_name(name)
        with self.connect(write=True) as db:
            user = db.execute('SELECT enabled FROM users WHERE name=?', (name,)).fetchone()
            if reset and not user:
                raise AccountError('没有这个账号，请先新建。')
            if user and not user['enabled']:
                raise AccountError('账号已停用，请先启用。')
            if user and not reset:
                raise AccountError('该账号已存在。需要新密码时请使用 reset。')
            return self._assign_password(db, name)

    def issue(self, name: str, *, hours=24, reset=False) -> str:
        name = account_name(name)
        if not 1 <= hours <= 168:
            raise AccountError('链接有效期为 1–168 小时。')
        token = secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            user = db.execute('SELECT * FROM users WHERE name=?', (name,)).fetchone()
            if user and not user['enabled']:
                raise AccountError('账号已停用，请先启用。')
            if reset and not (user and user['password_hash']):
                raise AccountError('此账号尚未激活，请使用 invite。')
            if not reset and user and user['password_hash']:
                raise AccountError('该账号已激活。需要重新设置密码时请使用 reset。')
            if not user:
                db.execute('INSERT INTO users(name) VALUES (?)', (name,))
            if reset:
                db.execute('DELETE FROM sessions WHERE user_id=?', (user['id'],))
            db.execute('UPDATE users SET invite_hash=?, invite_until=?, password_hash=NULL WHERE name=?',
                       (_digest(token), int(time.time()) + hours * 3600, name))
        return token

    def enable(self, name: str, enabled: bool) -> None:
        with self.connect(write=True) as db:
            user = db.execute('SELECT id FROM users WHERE name=?', (account_name(name),)).fetchone()
            if not user:
                raise AccountError('没有这个账号。')
            if not enabled:
                db.execute('UPDATE users SET invite_hash=NULL, invite_until=NULL WHERE id=?', (user['id'],))
                db.execute('DELETE FROM sessions WHERE user_id=?', (user['id'],))
            db.execute('UPDATE users SET enabled=? WHERE id=?', (int(enabled), user['id']))

    def list_users(self):
        with self.connect() as db:
            return db.execute('SELECT name, enabled, password_hash IS NOT NULL AS active, invite_until FROM users ORDER BY name').fetchall()

    def authenticate(self, name: str, password: str, token: str | None = None) -> str:
        name = account_name(name)
        _validate_password(password)
        invitation = token is not None
        failed = AccountError('邀请已过期、已使用或已撤销。请联系管理员重新邀请。' if invitation else '账号或密码不正确，或账号已停用。')
        with self.connect() as db:
            row = db.execute('SELECT * FROM users WHERE name=? AND enabled=1', (name,)).fetchone()
        if invitation:
            if (not row or not row['invite_hash'] or row['invite_until'] <= time.time()
                    or not secrets.compare_digest(row['invite_hash'], _digest(token))):
                raise failed
            encoded = HASHER.hash(password)
        else:
            if not row or not row['password_hash']:
                # Spend one normal Argon2 operation even for an unavailable account.
                HASHER.hash(password)
                raise failed
            encoded = row['password_hash']
            try:
                HASHER.verify(encoded, password)
            except VerificationError:
                raise failed from None
        with self.connect(write=True) as db:
            now = int(time.time())
            if invitation:
                changed = db.execute('''UPDATE users SET password_hash=?, invite_hash=NULL, invite_until=NULL
                    WHERE id=? AND enabled=1 AND invite_hash=? AND invite_until>?''',
                    (encoded, row['id'], _digest(token), now))
                if changed.rowcount != 1:
                    raise failed
            elif not db.execute('SELECT id FROM users WHERE id=? AND enabled=1 AND password_hash=?',
                                (row['id'], encoded)).fetchone():
                raise failed
            return _new_session(db, row['id'], now)

    def change_password(self, user_id: int, session: str, current: str, new: str) -> str:
        _validate_password(new)
        if current == new:
            raise AccountError('新密码不能与当前密码相同。')
        with self.connect() as db:
            row = db.execute('SELECT password_hash FROM users WHERE id=? AND enabled=1', (user_id,)).fetchone()
        if not row or not row['password_hash'] or not 12 <= len(current) <= 128:
            raise AccountError('当前密码不正确。')
        try:
            HASHER.verify(row['password_hash'], current)
        except VerificationError:
            raise AccountError('当前密码不正确。') from None
        encoded = HASHER.hash(new)
        with self.connect(write=True) as db:
            # A logout, reset or another password change may have happened
            # while Argon2 was running. Recheck before rotating every session.
            now = int(time.time())
            changed = db.execute('''UPDATE users SET password_hash=?, invite_hash=NULL, invite_until=NULL
                WHERE id=? AND enabled=1 AND password_hash=? AND EXISTS
                (SELECT 1 FROM sessions WHERE digest=? AND user_id=? AND expires>?)''',
                (encoded, user_id, row['password_hash'], _digest(session), user_id, now))
            if changed.rowcount != 1:
                raise AccountError('登录状态已变化，请重新登录后再试。')
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
            return _new_session(db, user_id, now)

    def lookup(self, session: str):
        if not session or len(session) != 43:
            return None
        with self.connect() as db:
            row = db.execute('''SELECT u.id, u.name FROM sessions s JOIN users u ON s.user_id=u.id
                WHERE s.digest=? AND s.expires>? AND u.enabled=1''', (_digest(session), int(time.time()))).fetchone()
        return dict(row) if row else None

    def logout(self, session: str):
        with self.connect(write=True) as db:
            db.execute('DELETE FROM sessions WHERE digest=?', (_digest(session),))


def main():
    parser = argparse.ArgumentParser(description='x-download 账号管理')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('list', help='列出账号状态')
    init = commands.add_parser('init-admin', help='为新站点生成首次登录密码')
    init.add_argument('--replace-pending', action='store_true', help='升级时替换旧版唯一的未激活 admin 链接')
    for cmd, help_text in [('create', '新建账号并生成随机密码'), ('reset', '注销全部设备并生成新密码'),
                           ('invite', '生成或重新签发一次性邀请'),
                           ('disable', '停用账号并撤销邀请和登录'), ('enable', '重新启用账号')]:
        sub = commands.add_parser(cmd, help=help_text)
        sub.add_argument('name', type=account_name)
        if cmd in ('invite', 'reset'):
            sub.add_argument('--hours', type=int, help='改用一次性设密链接，指定有效小时数')
    args = parser.parse_args()
    random_password = args.action in ('init-admin', 'create') or (args.action == 'reset' and args.hours is None)
    if random_password and not sys.stdout.isatty():
        parser.error('请在交互式终端生成密码，不要重定向输出。账号和密码未更改。')
    try:
        origin = public_origin()
        store = Accounts(state_path())
        if random_password:
            if args.action == 'init-admin':
                name = 'admin'
                password = store.initialize_admin(replace_pending=args.replace_pending)
                if password is None:
                    print('已保留原账号和密码。登录后可在右上角选择「修改密码」。')
                    return
            else:
                name = args.name
                password = store.generate_password(name, reset=args.action == 'reset')
                print(f'登录网址  {origin}/login')
            label = '新密码' if args.action == 'reset' else '初始密码'
            print(f'登录账号  {name}\n{label}  {password}')
            print('密码仅显示这一次，请妥善保存，勿截图或转发。登录后可在右上角选择「修改密码」。')
        elif args.action == 'list':
            for user in store.list_users():
                status = '已激活' if user['active'] else '待邀请'
                if user['invite_until']:
                    expires = datetime.fromtimestamp(user['invite_until'], timezone.utc)
                    status = '待激活，截止 ' + expires.strftime('%Y-%m-%d %H:%M UTC') if time.time() < user['invite_until'] else '邀请已过期'
                print(user['name'], status if user['enabled'] else '已停用', sep='\t')
        elif args.action in ('enable', 'disable'):
            store.enable(args.name, args.action == 'enable')
            print(args.name, '已启用' if args.action == 'enable' else '已停用')
        else:
            hours = args.hours if args.hours is not None else 24
            token = store.issue(args.name, hours=hours, reset=args.action == 'reset')
            print(f'仅交给 {args.name} 本人。链接一次有效，{hours} 小时后过期。')
            print(f'{origin}/login#{args.name}/{token}')
    except (AccountError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
