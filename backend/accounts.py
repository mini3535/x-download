"""SQLite accounts, sessions and per-member download policies for the Linux site."""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import os
import re
import secrets
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from backend.paths import ROOT

HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
SESSION_TTL = 12 * 3600
DEFAULT_ORIGIN = 'http://127.0.0.1:18113'
HISTORY_TTL = 90 * 86400
TIERS = ('standard', 'vip', 'lifetime', 'trial')
_UNCHANGED = object()
# Exclude visually similar characters when copying from an SSH terminal.
PASSWORD_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'


class AccountError(ValueError):
    """A message that may be displayed to the account holder."""


class MembershipInactive(AccountError):
    pass


class DownloadLimit(AccountError):
    pass


def _time_fields(now):
    day = now - now % 86400
    return day, day + 86400


def _integer(value, low, high, label, *, nullable=False):
    if nullable and value is None:
        return
    if type(value) is not int or not low <= value <= high:
        raise AccountError(f'{label}需为 {low}–{high} 的整数。')


def _check_policy(days, daily_limit, max_sessions, tier):
    if days is not _UNCHANGED:
        _integer(days, 1, 36500, '会员有效天数', nullable=True)
    _integer(daily_limit, 1, 10000, '每日下载次数', nullable=True)
    _integer(max_sessions, 1, 5, '同时登录会话数')
    if tier not in TIERS:
        raise AccountError('请选择有效的会员类别。')


def public_origin() -> str:
    origin = os.getenv('XDOWNLOAD_ORIGIN', DEFAULT_ORIGIN).strip().rstrip('/').lower()
    url = urlsplit(origin)
    # Remote HTTP is an explicit, independent test listener. A stray ORIGIN
    # setting must never relax the default local-only policy.
    test_http = False
    if url.scheme == 'http' and os.getenv('XDOWNLOAD_HTTP_BIND'):
        bind = ipaddress.IPv4Address(os.environ['XDOWNLOAD_HTTP_BIND'])
        test_http = (not bind.is_loopback and not bind.is_reserved and not bind.is_multicast
                     and bool(url.port) and url.port >= 1024 and url.hostname != '0.0.0.0'
                     and url.port != int(os.getenv('XDOWNLOAD_LOCAL_PORT', '18113')))
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.path or url.query or url.fragment or url.port == 0
            or not re.fullmatch(r'[a-z0-9.-]+(:\d+)?', url.netloc)
            or (url.scheme == 'http' and not test_http and url.hostname not in ('127.0.0.1', 'localhost'))):
        raise ValueError('XDOWNLOAD_ORIGIN 需要完整的 HTTPS 站点地址，HTTP 直连需在访问向导中单独确认。')
    if url.port == (443 if url.scheme == 'https' else 80):
        return url.scheme + '://' + url.hostname
    return origin


def state_path() -> Path:
    return Path(os.getenv('XDOWNLOAD_DATA', ROOT / '.invite-data')).expanduser().resolve()


def account_name(value: str) -> str:
    name = value.strip().lower() if isinstance(value, str) else ''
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
    user = db.execute('SELECT max_sessions, member_until FROM users WHERE id=?', (user_id,)).fetchone()
    expires = min(now + SESSION_TTL, user['member_until'] or now + SESSION_TTL)
    db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (_digest(session), user_id, expires))
    limit = user['max_sessions']
    db.execute('''DELETE FROM sessions WHERE user_id=? AND rowid NOT IN
        (SELECT rowid FROM sessions WHERE user_id=? ORDER BY rowid DESC LIMIT ?)''', (user_id, user_id, limit))
    return session


class Accounts:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / 'accounts.sqlite3'
        with self.connect(write=True) as db:
            self.path.chmod(0o600)
            db.execute('''CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                password_hash TEXT, enabled INTEGER NOT NULL DEFAULT 1,
                invite_hash BLOB UNIQUE, invite_until INTEGER,
                role TEXT NOT NULL DEFAULT 'member', member_until INTEGER, daily_limit INTEGER,
                max_sessions INTEGER NOT NULL DEFAULT 5, tier TEXT NOT NULL DEFAULT 'standard'
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS sessions (
                digest BLOB PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires INTEGER NOT NULL
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS session_user ON sessions(user_id)')
            columns = {row[1] for row in db.execute('PRAGMA table_info(users)')}
            for name, declaration in (('role', "TEXT NOT NULL DEFAULT 'member'"),
                                      ('member_until', 'INTEGER'), ('daily_limit', 'INTEGER'),
                                      ('max_sessions', 'INTEGER NOT NULL DEFAULT 5'),
                                      ('tier', "TEXT NOT NULL DEFAULT 'standard'")):
                if name not in columns:
                    db.execute(f'ALTER TABLE users ADD COLUMN {name} {declaration}')
            db.execute('''CREATE TABLE IF NOT EXISTS download_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
                created_at INTEGER NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'started'
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS download_user_time ON download_records(user_id, created_at)')
            record_columns = {row[1] for row in db.execute('PRAGMA table_info(download_records)')}
            if 'status' not in record_columns:
                db.execute("ALTER TABLE download_records ADD COLUMN status TEXT NOT NULL DEFAULT 'ready'")
            db.execute('CREATE INDEX IF NOT EXISTS download_time ON download_records(created_at)')
            db.execute("UPDATE users SET role='admin', member_until=NULL, daily_limit=NULL, max_sessions=5 "
                       "WHERE name='admin' AND role!='admin'")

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
        if name == 'admin':
            db.execute("UPDATE users SET role='admin' WHERE name='admin'")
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
            password = self._assign_password(db, 'admin')
            return password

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
                db.execute('INSERT INTO users(name,role) VALUES (?,?)', (name, 'admin' if name == 'admin' else 'member'))
            if reset:
                db.execute('DELETE FROM sessions WHERE user_id=?', (user['id'],))
            db.execute('UPDATE users SET invite_hash=?, invite_until=?, password_hash=NULL WHERE name=?',
                       (_digest(token), int(time.time()) + hours * 3600, name))
        return token

    def provision(self, name: str, *, hours=24, member_days=30, daily_limit=10, max_sessions=1,
                  tier='standard') -> str:
        name = account_name(name)
        _integer(hours, 1, 168, '邀请有效小时数')
        _check_policy(member_days, daily_limit, max_sessions, tier)
        token = secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            self._web_member(db, name, missing_ok=True)
            if db.execute('SELECT 1 FROM users WHERE name=?', (name,)).fetchone():
                raise AccountError('该账号已存在，请在账号列表中管理。')
            now = int(time.time())
            until = now + member_days * 86400 if tier != 'lifetime' and member_days is not None else None
            db.execute('''INSERT INTO users(name, tier, member_until, daily_limit, max_sessions,
                                            invite_hash, invite_until) VALUES (?,?,?,?,?,?,?)''',
                       (name, tier, until, daily_limit, max_sessions, _digest(token), now + hours * 3600))
        return token

    @staticmethod
    def _web_member(db, name, *, missing_ok=False):
        row = db.execute('SELECT * FROM users WHERE name=?', (name,)).fetchone()
        if name == 'admin' or (row and row['role'] == 'admin'):
            raise AccountError('请在服务器终端管理管理员账号。')
        if not row and not missing_ok:
            raise AccountError('没有这个账号。')
        return row

    def reissue(self, name: str, *, hours=24, reset=False) -> str:
        name = account_name(name)
        _integer(hours, 1, 168, '邀请有效小时数')
        token = secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            row = self._web_member(db, name)
            now = int(time.time())
            if not row['enabled'] or (row['member_until'] is not None and row['member_until'] <= now):
                raise AccountError('请先启用账号或续期，再生成链接。')
            if bool(row['password_hash']) != reset:
                raise AccountError('账号状态已变化，请刷新列表后重试。')
            db.execute('DELETE FROM sessions WHERE user_id=?', (row['id'],))
            db.execute('UPDATE users SET invite_hash=?, invite_until=?, password_hash=NULL WHERE id=?',
                       (_digest(token), now + hours * 3600, row['id']))
        return token

    def update_policy(self, name: str, *, member_days=_UNCHANGED, daily_limit=_UNCHANGED, max_sessions=_UNCHANGED, tier=_UNCHANGED):
        name = account_name(name)
        _check_policy(member_days, None if daily_limit is _UNCHANGED else daily_limit,
                      1 if max_sessions is _UNCHANGED else max_sessions,
                      'standard' if tier is _UNCHANGED else tier)
        with self.connect(write=True) as db:
            row = self._web_member(db, name)
            now = int(time.time())
            until = row['member_until']
            if until is not None and until <= now:
                db.execute('DELETE FROM sessions WHERE user_id=?', (row['id'],))
            if member_days is not _UNCHANGED:
                until = None if member_days is None else now + member_days * 86400
            limit = row['daily_limit'] if daily_limit is _UNCHANGED else daily_limit
            sessions = row['max_sessions'] if max_sessions is _UNCHANGED else max_sessions
            new_tier = row['tier'] if tier is _UNCHANGED else tier
            if new_tier == 'lifetime':
                until = None
            db.execute('UPDATE users SET member_until=?, daily_limit=?, max_sessions=?, tier=? WHERE id=?',
                       (until, limit, sessions, new_tier, row['id']))
            db.execute('DELETE FROM sessions WHERE user_id=? AND expires<=?', (row['id'], now))
            if until is not None:
                db.execute('UPDATE sessions SET expires=MIN(expires,?) WHERE user_id=?', (until, row['id']))
            db.execute('''DELETE FROM sessions WHERE user_id=? AND rowid NOT IN
                (SELECT rowid FROM sessions WHERE user_id=? ORDER BY rowid DESC LIMIT ?)''',
                (row['id'], row['id'], sessions))

    def reserve_download(self, user_id: int, *, source='', title='', kind='video') -> int:
        from backend.sharing import source_domain
        # Only persist a known platform domain. Never keep URL paths, signed media addresses or query strings.
        source = source_domain(source)
        title = re.sub(r'https?://\S+', '', title[:2048], flags=re.IGNORECASE)
        title = re.sub(r'[\x00-\x1f\x7f\ud800-\udfff]', '', title).strip()[:512]
        with self.connect(write=True) as db:
            now = int(time.time())
            day, _ = _time_fields(now)
            user = db.execute('SELECT enabled, role, member_until, daily_limit FROM users WHERE id=?', (user_id,)).fetchone()
            if not user or not user['enabled'] or (user['member_until'] is not None and user['member_until'] <= now):
                raise MembershipInactive('会员已停用或过期。')
            if user['role'] != 'admin' and user['daily_limit'] is not None:
                used = db.execute('''SELECT COUNT(*) FROM download_records
                    WHERE user_id=? AND created_at>=? AND status!='refunded' ''', (user_id, day)).fetchone()[0]
                if used >= user['daily_limit']:
                    raise DownloadLimit('今日下载次数已用完，请在额度重置后再试，或联系管理员。')
            cur = db.execute('INSERT INTO download_records(user_id,created_at,source,title,kind) VALUES (?,?,?,?,?)',
                             (user_id, now, source, title, kind))
            return cur.lastrowid

    def finish_download(self, record_id, status):
        if status not in ('ready', 'failed', 'refunded'):
            raise ValueError('unknown download status')
        with self.connect(write=True) as db:
            db.execute("UPDATE download_records SET status=? WHERE id=? AND status='started'", (status, record_id))

    def list_members(self, user_id=None):
        now = int(time.time())
        day, reset = _time_fields(now)
        where = '' if user_id is None else 'WHERE u.id=?'
        args = (now, day) if user_id is None else (now, day, user_id)
        with self.connect() as db:
            rows = db.execute(f'''SELECT u.id,u.name,u.role,u.enabled,u.tier,u.member_until,u.daily_limit,u.max_sessions,
                (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.expires>?) AS sessions,
                (SELECT COUNT(*) FROM download_records d WHERE d.user_id=u.id AND d.created_at>=?
                 AND d.status!='refunded') AS used_today,
                u.password_hash IS NOT NULL AS active,u.invite_until
                FROM users u {where} ORDER BY CASE u.role WHEN 'admin' THEN 0 ELSE 1 END,u.name''', args)
            return [dict(r, quota_resets_at=reset) for r in rows]

    def download_history(self, user_id: int | None = None, limit=200):
        after = int(time.time()) - HISTORY_TTL
        with self.connect() as db:
            if user_id is None:
                rows = db.execute('''SELECT d.created_at,d.source,d.title,d.kind,d.status,u.name FROM download_records d
                    JOIN users u ON u.id=d.user_id WHERE d.created_at>=? ORDER BY d.id DESC LIMIT ?''', (after, limit))
            else:
                rows = db.execute('''SELECT d.created_at,d.source,d.title,d.kind,d.status FROM download_records d
                    WHERE d.user_id=? AND d.created_at>=? ORDER BY d.id DESC LIMIT ?''', (user_id, after, limit))
            return [dict(r) for r in rows]

    def enable(self, name: str, enabled: bool, *, web=False) -> None:
        name = account_name(name)
        if type(enabled) is not bool:
            raise AccountError('请选择启用或停用。')
        with self.connect(write=True) as db:
            user = self._web_member(db, name) if web else db.execute('SELECT id FROM users WHERE name=?', (name,)).fetchone()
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
        failed = AccountError('邀请已过期、已使用或已撤销。请联系管理员重新邀请。' if invitation else '账号或密码不正确，或会员已停用或过期。')
        with self.connect() as db:
            row = db.execute('SELECT * FROM users WHERE name=? AND enabled=1 AND (member_until IS NULL OR member_until>?)',
                             (name, int(time.time()))).fetchone()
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
                    WHERE id=? AND enabled=1 AND invite_hash=? AND invite_until>?
                    AND (member_until IS NULL OR member_until>?)''',
                    (encoded, row['id'], _digest(token), now, now))
                if changed.rowcount != 1:
                    raise failed
            elif not db.execute('''SELECT id FROM users WHERE id=? AND enabled=1 AND password_hash=?
                                AND (member_until IS NULL OR member_until>?)''', (row['id'], encoded, now)).fetchone():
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
                WHERE id=? AND enabled=1 AND password_hash=? AND (member_until IS NULL OR member_until>?) AND EXISTS
                (SELECT 1 FROM sessions WHERE digest=? AND user_id=? AND expires>?)''',
                (encoded, user_id, row['password_hash'], now, _digest(session), user_id, now))
            if changed.rowcount != 1:
                raise AccountError('登录状态已变化，请重新登录后再试。')
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
            return _new_session(db, user_id, now)

    def lookup(self, session: str):
        if not session or len(session) != 43:
            return None
        with self.connect() as db:
            row = db.execute('''SELECT u.id, u.name, u.role FROM sessions s JOIN users u ON s.user_id=u.id
                WHERE s.digest=? AND s.expires>? AND u.enabled=1
                AND (u.member_until IS NULL OR u.member_until>?)''',
                (_digest(session), int(time.time()), int(time.time()))).fetchone()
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
