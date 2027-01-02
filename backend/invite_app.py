"""Single-worker, same-origin site for a small group of invited users."""
from __future__ import annotations

import asyncio
from html import escape
import os
import re
import secrets
import shutil
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, nullcontext, suppress
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from backend import __version__, live_api, live_workspace, media_api, studio
from backend.accounts import Accounts, AccountError, HISTORY_TTL, SESSION_TTL, account_name, public_origin, state_path
from backend.paths import ROOT, WEB
from backend.sharing import MediaGrants, shared

LOGIN = ROOT / 'backend/templates/login.html'
MAX_BODY = 32768


def error(message: str, status: int):
    return JSONResponse({'success': False, 'error': message}, status_code=status)


class Window:
    """Bounded, process-local budget for one ASGI event loop."""
    def __init__(self, limit, seconds=60):
        self.limit, self.seconds = limit, seconds
        self.calls = OrderedDict()

    def allow(self, key):
        now = time.monotonic()
        times = self.calls.setdefault(key, deque())
        self.calls.move_to_end(key)
        while len(self.calls) > 4096:
            self.calls.popitem(last=False)
        while times and times[0] <= now - self.seconds:
            times.popleft()
        if len(times) >= self.limit:
            return False
        times.append(now)
        return True


def spool_path() -> Path:
    return Path(os.getenv('XDOWNLOAD_SPOOL', state_path() / 'cache')).expanduser().resolve()


def prepare_spool(directory: Path):
    # Only remove files in the service's own disposable, explicitly marked cache.
    if directory == state_path() or directory == ROOT or directory in state_path().parents:
        raise RuntimeError('请选择独立的临时文件目录。')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = directory / '.x-download-spool-v1'
    if not marker.is_file():
        if any(directory.iterdir()):
            raise RuntimeError('临时目录非空，拒绝接管。请指定独立的空目录。')
        marker.touch(mode=0o600, exist_ok=False)
    for name in ('jobs', 'recordings', 'studio'):
        path = directory / name
        if path.is_symlink():
            raise RuntimeError('临时目录不能为符号链接。')
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(mode=0o700)


def sweep(store, conversions=None, lives=None):
    media_api._cleanup_download_jobs()
    live_api._cleanup_recordings()
    with store.connect(write=True) as db:
        now = int(time.time())
        db.execute('DELETE FROM download_records WHERE created_at<?', (now - HISTORY_TTL,))
        disabled = {r[0] for r in db.execute('SELECT id FROM users WHERE enabled=0 OR member_until<=?', (now,))}
        db.execute('''DELETE FROM sessions WHERE expires<=? OR user_id IN
                      (SELECT id FROM users WHERE enabled=0 OR member_until<=?)''', (now, now))
    if conversions is not None:
        conversions.prune(disabled)
    if lives is not None:
        lives.prune_owners(disabled)
        lives.expire_library()
    with live_api._recordings_lock:
        for job in live_api._recordings.values():
            if job.get('owner') in disabled and job.get('stop_event') is not None:
                job['stop_event'].set()


def prune_caches(grants: MediaGrants) -> None:
    # Mutate these dictionaries only on the ASGI event loop that owns them.
    grants.prune()
    media_api._prune_cache()
    live_api._prune_results()


async def maintenance(store, grants, conversions=None, lives=None):
    import logging
    while True:
        await asyncio.sleep(60)
        try:
            prune_caches(grants)
            await asyncio.to_thread(sweep, store, conversions, lives)
        except Exception:
            logging.getLogger('uvicorn.error').exception('临时文件清理失败，下分钟重试')


class BodyLimit:
    """Reject oversized or chunked requests before buffering application JSON."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and scope['method'] == 'POST':
            headers = dict(scope['headers'])
            size = headers.get(b'content-length', b'')
            limit = studio.CHUNK if studio.CHUNK_PATH.fullmatch(scope.get('path', '')) else MAX_BODY
            if live_workspace.UPLOAD_PATH.fullmatch(scope.get('path', '')):
                limit = live_workspace.UPLOAD_CHUNK
            if not size.isdigit() or len(size) > 8 or int(size) > limit or b'transfer-encoding' in headers:
                return await error(f'请提交不超过 {limit // 1024} KiB 的请求。', 413)(scope, receive, send)
        return await self.app(scope, receive, send)


class TransferLimit:
    """Bound concurrent file streams until the response body finishes."""
    def __init__(self, app):
        self.app, self.members, self.total = app, {}, 0

    async def __call__(self, scope, receive, send):
        path, owner = scope.get('path', ''), scope.get('xd_member')
        transfer = (path in {'/api/stream', '/api/download', '/api/ytdlp-download', '/api/gallery-download',
                             '/api/live/media', '/api/live/manifest'}
                    or (path.startswith(('/api/download-jobs/', '/api/live/recordings/', '/api/studio/')) and path.endswith('/file')))
        if not owner or not transfer or scope['method'] == 'HEAD':
            return await self.app(scope, receive, send)
        if self.members.get(owner, 0) >= 6 or self.total >= 18:
            return await error('同时传输的文件较多，请稍后重试。', 429)(scope, receive, send)
        self.members[owner] = self.members.get(owner, 0) + 1
        self.total += 1
        try:
            return await self.app(scope, receive, send)
        finally:
            self.total -= 1
            self.members[owner] -= 1
            if self.members[owner] == 0:
                del self.members[owner]


def create_app() -> FastAPI:
    if not shared():
        raise RuntimeError('站点服务须通过 backend.invited 启动。')
    origin = public_origin()
    site_host = urlsplit(origin).netloc
    # Public, per-process marker. The installer can distinguish this worker from
    # a different HTTPS virtual host before showing the login details.
    instance = secrets.token_hex(16)
    tls = origin.startswith('https://')
    direct = os.getenv('XDOWNLOAD_DIRECT_HTTPS') == '1'
    http_bind = os.getenv('XDOWNLOAD_HTTP_BIND') if not tls else None
    cookie = '__Host-xd_session' if tls else ('xd_test_session' if http_bind else 'xd_local_session')
    accounts = Accounts(state_path())
    spool = spool_path()
    login_budget = Window(20)
    account_budget = Window(10)
    password_budget = Window(5)
    parse_budget = Window(20)
    global_login = Window(80)
    # One 64 MiB Argon2 operation at a time. Queued logins stay inexpensive.
    slots = asyncio.Semaphore(1)
    active = {}

    @asynccontextmanager
    async def lifespan(app):
        import fcntl
        with (state_path() / 'instance.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('同一数据目录只能启动一个服务进程。') from exc
            prepare_spool(spool)
            app.state.recording_dir = spool / 'recordings'
            app.state.job_dir = spool / 'jobs'
            def live_owner_allowed(uid):
                with accounts.connect() as db:
                    row = db.execute('SELECT enabled,member_until FROM users WHERE id=?', (uid,)).fetchone()
                return bool(row and row[0] and (row[1] is None or row[1] > time.time()))
            app.state.live_workspace = live_workspace.LiveWorkspace(live_workspace.state_root())
            await asyncio.to_thread(app.state.live_workspace.start, owner_check=live_owner_allowed,
                                    auth_origin=f'http://127.0.0.1:{os.getenv("XDOWNLOAD_LOCAL_PORT", "18113")}')
            if direct or http_bind:
                from backend.direct_https import listen
            async with listen(app, origin, http_bind) if direct or http_bind else nullcontext():
                cleanup = asyncio.create_task(maintenance(accounts, app.state.grants, app.state.studio, app.state.live_workspace))
                try:
                    yield
                finally:
                    app.state.studio.prune(stop=True)
                    await asyncio.to_thread(app.state.live_workspace.stop)
                    cleanup.cancel()
                    with suppress(asyncio.CancelledError):
                        await cleanup

    app = FastAPI(title='x-download', version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None, redirect_slashes=False, lifespan=lifespan)
    app.state.grants = MediaGrants(capacity=8192)
    app.state.accounts = accounts
    app.state.studio = studio.Studio(spool / 'studio')
    app.add_middleware(TransferLimit)
    app.add_middleware(BodyLimit)
    login = LOGIN.read_text(encoding='utf-8')
    admin = (WEB / 'admin.html').read_text(encoding='utf-8')
    index = (WEB / 'index.html').read_text(encoding='utf-8')
    if index.count('<main>') != 1 or index.count('<script>') != 1:
        raise RuntimeError('请检查主页的账号栏和脚本入口。')
    public = {'/login', '/assets/x-download-mark.svg', '/assets/x-download-logo.svg',
              '/assets/theme.css', '/assets/coast.svg', '/api/auth/login', '/api/auth/activate'}
    costly = {'/api/parse','/api/info','/api/tkinfo','/api/ytdlp','/api/live/parse',
              '/api/gallery-download','/api/ytdlp-download','/api/download','/api/download-jobs',
              '/api/live/recordings', '/api/studio'}

    async def authorize(request, call_next):
        path = request.scope['path']
        # No unauthenticated routes beyond the login page, its two images, sign-in and readiness.
        if path.startswith('/api/') and path.endswith('/'):
            return error('未找到接口。', 404)
        if path == '/api/live/ingest/auth' and request.method == 'POST':
            lives = getattr(app.state, 'live_workspace', None)
            if (lives is not None and request.client and request.client.host in ('127.0.0.1', '::1')
                    and secrets.compare_digest(request.query_params.get('key', ''), lives.ingest_auth)):
                return await call_next(request)
            return error('未找到接口。', 404)
        if path == '/readyz' and request.method == 'GET':
            if ((direct and request.scope['scheme'] == 'https') or
                    (http_bind and (request.scope.get('server') or (None, None))[1] == urlsplit(origin).port) or
                    request.headers.get('host', '').partition(':')[0] not in ('127.0.0.1', 'localhost')):
                return error('未找到接口。', 404)
            return JSONResponse({'ok': True, 'mode': 'invite'})
        if request.headers.get('host', '').lower() != site_host:
            return error('访问地址与服务配置不一致。请使用安装完成时显示的站点地址。', 400)
        if request.method not in ('GET', 'HEAD', 'POST'):
            return error('不支持此操作。', 405)
        if request.method in ('GET', 'HEAD') and (match := live_workspace.PLAY_PATH.fullmatch(path)):
            lives = getattr(app.state, 'live_workspace', None)
            if lives and await asyncio.to_thread(lives.allow_play, match[1], match[2]):
                return await call_next(request)
            return error('未找到直播源。', 404)
        if request.headers.get('sec-fetch-site') == 'cross-site' and path not in ('/login', '/', '/index.html'):
            return error('请从本站发起请求。', 403)
        if request.method == 'POST' and request.headers.get('origin') != origin:
            return error('请使用原站点提交请求。', 403)
        if path in public:
            return await call_next(request)
        session = request.cookies.get(cookie, '')
        user = await asyncio.to_thread(accounts.lookup, session)
        if not user:
            if path in ('/', '/index.html', '/admin', '/membership'):
                return RedirectResponse('/login', status_code=303)
            return error('请先登录，或重新登录后继续。', 401)
        uid = user['id']
        role = user.get('role', 'member')
        if (path == '/admin' or path.startswith('/api/admin/')) and role != 'admin':
            if path == '/admin':
                return RedirectResponse('/membership', status_code=303)
            return error('仅管理员可以访问。', 403)
        request.state.member_id, request.state.name, request.state.role = uid, user['name'], role
        # This counter is released by the ASGI middleware after the last byte,
        # including if a browser disconnects or the upstream rejects the request.
        request.scope['xd_member'] = uid
        if path in costly:
            if not parse_budget.allow(uid) or active.get(uid, 0) >= 2 or sum(active.values()) >= 3:
                return error('正在处理的请求较多，请稍后重试。', 429)
            if path in ('/api/download-jobs','/api/live/recordings','/api/ytdlp-download','/api/gallery-download','/api/download'):
                if shutil.disk_usage(spool).free < 3 * 1024**3:
                    return error('服务器剩余空间不足，请联系管理员。', 507)
            active[uid] = active.get(uid, 0) + 1
            try:
                return await call_next(request)
            finally:
                active[uid] -= 1
                if not active[uid]:
                    active.pop(uid)
        return await call_next(request)

    @app.middleware('http')
    async def guard(request: Request, call_next):
        request.state.nonce = secrets.token_urlsafe(18)
        response = await authorize(request, call_next)
        if request.method == 'GET' and request.scope['path'] == '/login':
            response.headers['X-XD-Instance'] = instance
        response.headers.update({
            'Cache-Control':'private, no-store', 'Referrer-Policy':'no-referrer',
            'X-Content-Type-Options':'nosniff', 'X-Frame-Options':'DENY',
            'Cross-Origin-Resource-Policy':'same-origin',
            'Permissions-Policy':'camera=(), microphone=(), geolocation=()',
            'Content-Security-Policy':(
                "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
                f"script-src 'self' 'nonce-{request.state.nonce}'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob: https:; media-src 'self' blob:; connect-src 'self'; worker-src 'self' blob:"
            ),
        })
        return response

    @app.get('/login')
    async def login_page(request: Request):
        return HTMLResponse(login.replace('%%NONCE%%',request.state.nonce))

    @app.get('/')
    @app.get('/index.html')
    async def home(request: Request):
        # The desktop serves this same template unchanged. Only authenticated
        # responses carry member data and the nonce used by the response CSP.
        main = (f'<main data-member-id="{int(request.state.member_id)}" data-role="{escape(request.state.role, quote=True)}" '
                f'data-account="{escape(request.state.name, quote=True)}">')
        script = f'<script nonce="{request.state.nonce}">'
        return HTMLResponse(index.replace('<script>', script, 1).replace('<main>', main, 1))

    @app.post('/api/auth/login')
    @app.post('/api/auth/activate')
    async def sign_in(request: Request):
        client = request.client.host if request.client else '-'
        # Only a local HTTPS proxy that replaces this header is trusted.
        if tls and not direct and client in ('127.0.0.1', '::1'):
            header = 'x-forwarded-for' if site_host.endswith('.ts.net') else 'x-real-ip'
            client = request.headers.get(header, client)[:64]
        if not login_budget.allow(client) or not global_login.allow('site'):
            return error('请求过于频繁，请等一分钟再试。', 429)
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            return error('请填写账号和密码。', 400)
        activation = request.scope['path'] == '/api/auth/activate'
        keys = ['name','password'] + (['token'] if activation else [])
        if not isinstance(body, dict) or any(not isinstance(body.get(k),str) for k in keys):
            return error('请填写完整的登录信息。', 400)
        name, pwd = body['name'], body['password']
        if not account_budget.allow(name.strip().lower()[:32]):
            return error('请等一分钟再试。', 429)
        token = body['token'] if activation else None
        if activation and not re.fullmatch('[a-zA-Z0-9_-]{43}', token):
            return error('邀请链接无效。请重新打开完整链接。', 400)
        try:
            async with slots:
                value = await asyncio.to_thread(accounts.authenticate, name, pwd, token)
        except AccountError as exc:
            return error(str(exc), 400 if activation else 401)
        except UnicodeError:
            return error('请检查输入的字符。', 400)
        return signed_in(value)

    def signed_in(value):
        response = JSONResponse({'success':True})
        response.set_cookie(cookie, value, max_age=SESSION_TTL, path='/', secure=tls,
                            httponly=True, samesite='strict')
        return response

    @app.post('/api/auth/password')
    async def change_password(request: Request):
        uid = request.state.member_id
        if not password_budget.allow(uid) or not global_login.allow('site'):
            return error('操作过于频繁，请等一分钟再试。', 429)
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            return error('请填写当前密码和新密码。', 400)
        if (not isinstance(body, dict) or set(body) != {'current_password', 'new_password'}
                or not all(isinstance(value, str) for value in body.values())):
            return error('请填写当前密码和新密码。', 400)
        try:
            async with slots:
                value = await asyncio.to_thread(accounts.change_password, uid, request.cookies[cookie],
                                                body['current_password'], body['new_password'])
        except AccountError as exc:
            return error(str(exc), 400)
        except UnicodeError:
            return error('请检查输入的字符。', 400)
        return signed_in(value)

    @app.post('/api/auth/logout')
    async def sign_out(request: Request):
        await asyncio.to_thread(accounts.logout, request.cookies[cookie])
        response = JSONResponse({'success': True})
        response.delete_cookie(cookie, path='/', secure=tls, httponly=True, samesite='strict')
        return response

    @app.get('/api/me')
    async def me(request: Request):
        return {'name': request.state.name}

    @app.get('/api/me/download-quota')
    async def member_quota(request: Request):
        rows = await asyncio.to_thread(accounts.list_members, request.state.member_id)
        if not rows:
            return error('账号不存在。', 403)
        row = rows[0]
        return {key: row[key] for key in ('daily_limit', 'used_today', 'quota_resets_at')}

    @app.get('/api/me/downloads')
    async def member_downloads(request: Request):
        uid = request.state.member_id
        rows = await asyncio.to_thread(accounts.list_members, uid)
        if not rows:
            return error('账号不存在。', 403)
        keys = ('tier', 'member_until', 'daily_limit', 'used_today', 'quota_resets_at', 'max_sessions')
        return {'membership': {key: rows[0][key] for key in keys},
                'records': await asyncio.to_thread(accounts.download_history, uid, 100)}

    @app.get('/admin')
    @app.get('/membership')
    async def membership_page(request: Request):
        return HTMLResponse(admin.replace('%%ADMIN%%', str(request.scope['path'] == '/admin').lower()))

    @app.get('/api/admin/members')
    async def admin_members():
        return {'members': await asyncio.to_thread(accounts.list_members)}

    async def admin_body(request, allowed, required=()):
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            raise AccountError('请求格式无效。') from None
        if type(body) is not dict or not body.keys() <= set(allowed) or not set(required) <= body.keys():
            raise AccountError('请求字段无效。')
        return body

    def invitation_link(name, token):
        return {'success': True, 'url': origin + '/login#' + account_name(name) + '/' + token}

    @app.post('/api/admin/invitations')
    async def admin_invitation(request: Request):
        try:
            body = await admin_body(request, ('name', 'hours', 'member_days', 'daily_limit', 'max_sessions', 'tier'), ('name',))
            name = account_name(body.pop('name'))
            token = await asyncio.to_thread(accounts.provision, name, **body)
            return invitation_link(name, token)
        except AccountError as exc:
            return error(str(exc), 400)

    @app.post('/api/admin/members/{name}/policy')
    async def admin_policy(name: str, request: Request):
        try:
            body = await admin_body(request, ('daily_limit', 'max_sessions', 'tier', 'member_days'))
            if not body:
                raise AccountError('请填写要修改的会员设置。')
            await asyncio.to_thread(accounts.update_policy, name, **body)
            return {'success': True}
        except AccountError as exc:
            return error(str(exc), 400)

    @app.post('/api/admin/members/{name}/enabled')
    async def admin_enabled(name: str, request: Request):
        try:
            body = await admin_body(request, ('enabled',), ('enabled',))
            await asyncio.to_thread(accounts.enable, name, body['enabled'], web=True)
            return {'success': True}
        except AccountError as exc:
            return error(str(exc), 400)

    @app.post('/api/admin/members/{name}/invitation')
    async def admin_invitation_again(name: str, request: Request):
        try:
            body = await admin_body(request, ('hours', 'reset'), ('reset',))
            if type(body['reset']) is not bool:
                raise AccountError('请选择重发邀请或重置密码。')
            token = await asyncio.to_thread(accounts.reissue, name, **body)
            return invitation_link(name, token)
        except AccountError as exc:
            return error(str(exc), 400)

    @app.get('/api/admin/downloads')
    async def admin_downloads():
        return {'records': await asyncio.to_thread(accounts.download_history)}

    app.include_router(media_api.router)
    app.include_router(live_api.router)
    app.include_router(live_workspace.router)
    app.include_router(studio.router)
    app.mount('/assets', StaticFiles(directory=str(WEB / 'assets')), name='assets')
    return app
