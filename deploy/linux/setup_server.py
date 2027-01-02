"""Install the service from source or a Linux release and optionally configure HTTPS."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

# Python -I keeps the caller's directory and user packages off sys.path.
if __package__:
    from . import access, certificates, direct, funnel
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import access
    import certificates
    import direct
    import funnel
    sys.path.pop(0)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP = Path('/opt/xd-invite')
MANAGE = APP / 'manage.sh'
SHORTCUT_DIR = Path('/usr/local/bin')
CONFIG = Path('/etc/xd-invite/site.env')
UNIT = Path('/etc/systemd/system/xd-invite.service')
SERVICE_LOG = '请查看 sudo journalctl -u xd-invite -n 30 --no-pager。'
LOCAL = 'http://127.0.0.1:18113'
SITE = Path('/etc/nginx/conf.d/xd-invite.conf')
ACME = Path('/var/www/xd-invite-acme')
LE = Path('/etc/letsencrypt')
HOOK = LE / 'renewal-hooks/deploy/xd-invite'
TERMS = 'https://letsencrypt.org/repository/'
PYTHON = '/usr/bin/python3'
BASE_PACKAGES = ('python3', 'python3-venv', 'ca-certificates', 'curl', 'ffmpeg')
# Unmodified v0.5.0–v0.6.4 use the same SQLite layout and Argon2 password format.
LEGACY_ACCOUNTS_SHA256 = 'c8081a1c18ebaf42cdd4cf54aecf48206f52b87b56e431f930d54902425a7bab'
# v0.7.0–v0.8.2 can upgrade using the membership schema migration.
PRE_MEMBERSHIP_ACCOUNTS_SHA256 = '210815900c2a61994d91ee7ff383a62e6ee70870049d3fb58a1c479bc9269c62'
# v0.8.3–v0.8.4 use the current database schema, before the opt-in HTTP listener.
PRE_HTTP_ACCOUNTS_SHA256 = '8f3b278452677de95088c90b3347aa782230a7d3f8fe05c5952ceff0849bb22f'
# The last offline bundle without photo metadata and image codecs.
PRE_STUDIO_LOCK_SHA256 = '587480970dc058ff8231edc667e0ce96d4bfb9f9864a6b3eb6d0970e22b8e518'
# Only these tracked files may enter the application tree. In particular, no .git,
# local configuration, cookies, credentials, desktop entry point, or user downloads.
BACKEND = ('__init__', 'accounts', 'api_docs', 'cookies', 'diagnostics', 'direct_https', 'douk_adapter', 'download_names', 'engines', 'ffmpeg',
           'invite_app', 'invited', 'live_api', 'live_rooms', 'live_workspace', 'live_store', 'live_media', 'live_ingest', 'live_obs', 'media_api', 'member_downloads', 'paths', 'sharing',
           'site_youtube', 'studio', 'wechat')
MATERIALS = (
    '__init__', 'ai_video', 'applemusic', 'artwork', 'base', 'catalog', 'convert', 'discord', 'douyin', 'emotes',
    'errors', 'eslite', 'gallery_marks', 'hoyoplay', 'huaweimusic', 'js_literal', 'line', 'livephoto',
    'miyoushe', 'music', 'pinterest', 'pixiv', 'pixiv_sketch', 'qqmusic_artwork', 'quality', 'redbook',
    'resolve', 'steam', 'steam_community', 'steam_links', 'steam_store', 'telegram_post', 'threads',
    'wallpaper', 'wallpaper_tex', 'wechat_mp', 'weibo', 'wutheringwaves',
)
PLAYERS = ('hls.min.js', 'mpegts.js', 'NOTICE.txt', 'hls.js-LICENSE.txt', 'mpegts.js-LICENSE.txt')
ASSETS = ('web/index.html', 'web/admin.html', 'web/assets/membership.js', 'web/assets/membership.css', 'backend/templates/login.html', 'web/assets/x-download-logo.svg',
          'web/assets/x-download-mark.svg', 'web/assets/studio.js', 'web/assets/studio.css',
          'web/assets/live-workspace.js', 'web/assets/live-workspace.css', 'scripts/install-mediamtx.py',
          'backend/materials/LICENSE', *(f'backend/materials/{name}.py' for name in MATERIALS),
          'web/assets/theme.css', 'web/assets/workbench.css', 'web/assets/platforms.js',
          'web/assets/workbench.js', 'web/assets/coast.svg', 'web/assets/conductor.svg', 'web/assets/harbor.svg',
          *(f'web/assets/players/{name}' for name in PLAYERS))
DEPLOY = ('install.sh', 'manage.sh', 'requirements.txt', 'site.conf.in', 'smoke.py', 'xd-invite.service',
          'setup_server.py', 'funnel.py', 'direct.py', 'access.py', 'certificates.py',
          'xd-invite-cert.timer', 'xd-invite-cert.service')


class SetupError(Exception):
    pass


def run(*args, capture=False, check=True, **kwargs):
    return subprocess.run([str(a) for a in args], text=True, check=check, capture_output=capture, **kwargs)


def message(text):
    print(text, flush=True)


def hostname(value):
    name = value.strip().lower()
    if len(name) > 253 or not re.fullmatch(r'([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', name):
        raise SetupError('请输入完整域名，不含协议、端口、路径或通配符。')
    return name


def prompt(question):
    try:
        return input(question).strip()
    except EOFError as exc:
        raise SetupError('未收到输入。请在 SSH 终端执行，或使用 --local、--domain 等参数。') from exc


def sources():
    root = HERE if (HERE / 'SHA256SUMS').is_file() else ROOT
    paths = {k: root / k for k in ASSETS}
    paths.update({f'backend/{n}.py': root / 'backend' / f'{n}.py' for n in BACKEND})
    paths.update({k: HERE / k for k in DEPLOY})
    for relative, src in paths.items():
        if not src.is_file() or src.is_symlink() or src.resolve() != src:
            raise SetupError(f'源码缺失或包含符号链接，请重新获取完整仓库。文件为 {relative}')
    return paths


def set_backend_port(number):
    global LOCAL
    direct.LOCAL_PORT = access.backend_port(str(number))
    LOCAL = funnel.TARGET = f'http://127.0.0.1:{direct.LOCAL_PORT}'


def configured_port():
    if CONFIG.is_file() and os.access(CONFIG, os.R_OK):
        values = [line.split('=', 1)[1] for line in CONFIG.read_text().splitlines()
                  if line.startswith('XDOWNLOAD_LOCAL_PORT=')]
        if len(values) > 1:
            raise SetupError('发现重复的本机端口配置。')
        if values:
            return access.backend_port(values[0])
    return 18113


def service_bytes(template):
    return template.read_bytes().replace(b'--port 18113 ', f'--port {direct.LOCAL_PORT} '.encode())


def installed_origin():
    markers = (APP, CONFIG.parent, UNIT, Path('/var/lib/xd-invite'), Path('/var/cache/xd-invite'))
    if not any(os.path.lexists(p) for p in markers):
        if (run('getent', 'passwd', 'xd-invite', capture=True, check=False).returncode == 0 or
                run('getent', 'group', 'xd-invite', capture=True, check=False).returncode == 0 or
                run('systemctl', 'cat', 'xd-invite.service', capture=True, check=False).returncode == 0):
            raise SetupError('检测到同名用户、组或服务。请先核对现有安装。')
        return None
    for p in (APP, MANAGE, CONFIG.parent, CONFIG, UNIT, APP / 'site.conf.in'):
        if (not p.exists() or p.resolve() != p or p.stat().st_uid != 0 or p.stat().st_mode & 0o022):
            raise SetupError(f'发现已有或不完整的安装，已保留原文件。请先检查 {p}')
    if 'backend.invited:app' not in UNIT.read_text() or not os.access(MANAGE, os.X_OK):
        raise SetupError('同名服务不符合本站配置，请先核对已有安装。')
    values = [l.removeprefix('XDOWNLOAD_ORIGIN=') for l in CONFIG.read_text().splitlines()
              if l.startswith('XDOWNLOAD_ORIGIN=')]
    if len(values) != 1 or not values[0].startswith(('http://', 'https://')):
        raise SetupError(f'请检查 {CONFIG} 中的 XDOWNLOAD_ORIGIN。')
    if values[0] != LOCAL and values[0].startswith('http://'):
        site_name(values[0])
    return values[0]


def check_listener():
    with socket.socket() as probe:
        try:
            # A recently stopped worker can have connections in TIME_WAIT.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', direct.LOCAL_PORT))
        except OSError as exc:
            raise SetupError(f'本机 {direct.LOCAL_PORT} 端口已占用或不可用，请检查现有服务或另选 --local-port。') from exc


def check_local_port():
    check_listener()
    if shutil.disk_usage('/var').free < 4 * 1024**3:
        raise SetupError('/var 至少需要 4 GiB 可用空间，请先清理或扩容。')


def preflight_web(domain):
    if os.path.lexists(SITE):
        raise SetupError(f'{SITE} 已存在，请先核对。')
    if shutil.which('nginx'):
        check_site_available(nginx_test(dump=True), domain)
    if occupied_ports():
        raise SetupError('80 或 443 正在使用。请选择自定义端口、已有 HTTPS 反代或免自有域名 HTTPS。')


def occupied_ports():
    busy = []
    for port in (80, 443):
        for family, host in ((socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::')):
            if family == socket.AF_INET6 and not socket.has_ipv6:
                continue
            try:
                with socket.socket(family) as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    if family == socket.AF_INET6:
                        probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    probe.bind((host, port))
            except OSError as exc:
                if exc.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL) and family == socket.AF_INET6:
                    continue
                busy.append(port)
                break
    return busy


def missing(packages):
    return [p for p in packages if run('dpkg-query', '-W', '-f=${db:Status-Status}', p,
                                      capture=True, check=False).stdout != 'installed']


def dependencies(packages):
    need = missing(packages)
    if need:
        message('安装系统依赖  ' + ' '.join(need))
        run('apt-get', '-qq', 'update')
        run('apt-get', '-qq', 'install', '-y', '--no-install-recommends', *need,
            env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive', 'NEEDRESTART_MODE': 'l'})


def prepare_files(stage, paths):
    for relative, source in paths.items():
        target = stage / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o755 if relative.endswith('.sh') else 0o644)


def install_application(paths):
    extra = () if direct.LOCAL_PORT == 18113 else (str(direct.LOCAL_PORT),)
    # Both layouts use the non-root venv, smoke test and systemd checks in install.sh.
    if (HERE / 'SHA256SUMS').is_file():
        if not (HERE / 'wheels').is_dir() or (HERE / 'wheels').is_symlink():
            raise SetupError('离线包缺少依赖目录，请重新解压完整安装包。')
        message('正在使用安装包内已校验的 Python 依赖。')
        run('bash', 'install.sh', '--install', *extra, cwd=HERE)
        return
    message('正在从 PyPI 下载锁定版本的依赖并验证哈希。')
    with tempfile.TemporaryDirectory(prefix='xd-invite-', dir='/var/tmp') as tmp:
        stage = Path(tmp) / 'payload'
        stage.mkdir()
        prepare_files(stage, paths)
        tools = Path(tmp) / 'tools'
        run(PYTHON, '-I', '-m', 'venv', tools)
        run(tools / 'bin/python', '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check',
            'download', '--quiet', '--no-cache-dir', '--only-binary=:all:', '--require-hashes',
            '--index-url', 'https://pypi.org/simple', '--dest', 'wheels', '-r', 'requirements.txt',
            cwd=stage, env={'PATH': '/usr/bin:/bin', 'HOME': tmp, 'PIP_CONFIG_FILE': os.devnull,
                            'LANG': 'C.UTF-8'})
        manifest = []
        for path in sorted(stage.rglob('*')):
            if path.is_file():
                with path.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                manifest.append(f'{digest}  {path.relative_to(stage)}\n')
        (stage / 'SHA256SUMS').write_text(''.join(manifest))
        run('bash', 'install.sh', '--install', *extra, cwd=stage)


def resolve_domain(domain):
    try:
        addresses = socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SetupError('无法解析该域名，请先设置 DNS，再重新执行安装。') from exc
    ipv6 = any(a[0] == socket.AF_INET6 for a in addresses)
    if ipv6 and not (socket.has_ipv6 and Path('/proc/net/if_inet6').is_file()
                     and Path('/proc/net/if_inet6').read_text().strip()):
        raise SetupError('域名含 AAAA 记录，但本机未启用 IPv6，请先调整解析或网络配置。')
    message('当前域名解析为 ' + ', '.join(sorted({a[4][0] for a in addresses})))
    return ipv6


def certificate_mode(domain):
    live = LE / 'live' / domain
    if any(os.path.lexists(p) for p in (live, LE / 'archive' / domain, LE / 'renewal' / (domain + '.conf'))):
        if not all((live / filename).is_file() for filename in ('fullchain.pem', 'privkey.pem')):
            raise SetupError(f'证书目录或续期配置已存在但证书不完整，请先检查 {live}')
        return 'reuse'
    return 'issue'


def certificate_consent(email, agree):
    email = email or prompt('申请证书的联系邮箱  ')
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email) or email.startswith('-'):
        raise SetupError('请输入有效的联系邮箱。')
    if not agree:
        message(f"请阅读 Let's Encrypt 的订户协议  {TERMS}")
        if prompt('同意协议并向证书机构提交该域名和邮箱以申请公开证书？[y/N]  ').lower() not in ('y', 'yes'):
            raise SetupError('已取消申请，没有提交域名和邮箱。')
    return email


def nginx_test(dump=False):
    result = run('nginx', '-T' if dump else '-t', capture=True, check=False)
    if result.returncode or 'conflicting server name' in result.stderr.lower():
        raise SetupError('Nginx 配置无效或站点名冲突，请运行 sudo nginx -t 排查。')
    return result.stdout


def check_site_available(text, domain):
    if os.path.lexists(SITE):
        raise SetupError(f'配置文件 {SITE} 已存在，未覆盖。请检查现有站点。')
    for block in re.findall(r'\bserver_name\s+([^;]+);', re.sub(r'#[^\n]*', '', text), re.I):
        for raw in block.split():
            name = raw.strip("'\"").lower().rstrip('.')
            if (name == domain or name == '.' + domain or
                    (name.startswith('*.') and domain.endswith(name[1:])) or
                    (name.startswith('.') and domain.endswith(name)) or
                    (name.endswith('.*') and domain.startswith(name[:-1]))):
                raise SetupError(f'Nginx 已使用 {domain}，请换专用子域名或手动配置。')
    if not SITE.parent.is_dir() or SITE.parent.resolve() != SITE.parent:
        raise SetupError(f'请检查 Nginx 配置目录 {SITE.parent}。')


def http_config(domain, ipv6, redirect):
    listen6 = '\n    listen [::]:80;' if ipv6 else ''
    action = '301 https://' + domain + '$request_uri' if redirect else '404'
    return f'''# Managed by x-download for {domain}
server {{
    listen 80;{listen6}
    server_name {domain};
    access_log off;
    if ($host != {domain}) {{ return 404; }}
    location ^~ /.well-known/acme-challenge/ {{
        root {ACME};
        default_type text/plain;
        try_files $uri =404;
    }}
    location / {{ return {action}; }}
}}
'''


def tls_config(domain, ipv6):
    text = run(MANAGE, 'nginx', domain, capture=True).stdout
    if ipv6:
        text = text.replace('listen 443 ssl;', 'listen 443 ssl;\n    listen [::]:443 ssl;')
    return http_config(domain, ipv6, True) + '\n' + text


def write_exclusive(path, content, mode):
    # Link a complete file into place atomically without replacing another site's file.
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w') as f:
        f.write(content)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.link(f.name, path)


def matches(path, text):
    return not path.is_symlink() and path.is_file() and path.read_text() == text


def reload_site():
    if f'# configuration file {SITE}:' not in nginx_test(dump=True):
        raise SetupError(f'Nginx 未包含 {SITE}，请检查 http 配置中的 include。')
    run('systemctl', 'reload', 'nginx')


def request(domain, path, *, tls=True, code=False):
    protocol, port = ('https', 443) if tls else ('http', 80)
    flags = ('-o', os.devnull, '-w', '%{http_code}') if code else ('-f',)
    result = run('curl', '-q', '-sS', '--noproxy', '*', '--max-time', '4', '--resolve',
                 f'{domain}:{port}:127.0.0.1', *flags, f'{protocol}://{domain}{path}',
                 check=False, capture=True)
    return result.stdout if result.returncode == 0 else None


def wait_until(probe, failure):
    for _ in range(12):
        if probe():
            return
        time.sleep(0.5)
    raise SetupError(failure)


def application_version(source):
    content = source.read_text(encoding='utf-8').strip()
    if content == '# x-download backend':  # Before the shared version field.
        return (0, 5, 0)
    match = re.search(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', content, re.M)
    if not match:
        raise SetupError('无法识别应用版本，未更改原服务。')
    return tuple(map(int, match.groups()))


def switch_application(candidate, backup):
    service = 'xd-invite.service'

    def start():
        run('systemctl', 'start', service)
        wait_until(lambda: run(MANAGE, 'check', check=False, capture=True).returncode == 0,
                   '服务启动后检查失败。')

    message(f'即将重启服务，原程序将保留在 {backup}')
    try:
        run('systemctl', 'stop', service)
        APP.rename(backup)
        candidate.rename(APP)
        start()
    except BaseException:
        if backup.exists():
            if APP.exists() and not candidate.exists():
                run('systemctl', 'stop', service)
                APP.rename(candidate)
            backup.rename(APP)
        start()
        message('升级未完成，已重新启动原程序。')
        raise


def payload_files(paths):
    runtime = set(DEPLOY) - {'install.sh', 'xd-invite.service'}
    return {name: src for name, src in paths.items() if name.startswith(('backend/', 'web/')) or name in runtime}


def up_to_date(paths):
    return all((APP / name).is_file() and not (APP / name).is_symlink()
               and (APP / name).read_bytes() == src.read_bytes() for name, src in payload_files(paths).items())


def stage_environment(stage):
    """Build a fresh environment as the service account before the old process is stopped."""
    offline = (HERE / 'SHA256SUMS').is_file()
    source = HERE / 'wheels'
    if offline:
        if not source.is_dir() or source.is_symlink():
            raise SetupError('升级包缺少依赖目录，原服务保持运行。')
        wheels = stage / 'wheels'
        wheels.mkdir(mode=0o755)
        for wheel in source.glob('*.whl'):
            if wheel.is_symlink() or not wheel.is_file():
                raise SetupError('安装包中的依赖路径不安全。')
            shutil.copyfile(wheel, wheels / wheel.name)
    venv = stage / '.venv'
    run('install', '-d', '-m', '0700', '-o', 'xd-invite', '-g', 'xd-invite', venv)
    runner = ('runuser', '-u', 'xd-invite', '--', 'env', '-i', 'PATH=/usr/bin:/bin', 'PYTHONUTF8=1',
              'PIP_CONFIG_FILE=/dev/null', f'HOME={venv}')
    run(*runner, PYTHON, '-I', '-m', 'venv', '.venv', cwd=stage)
    pip = (*runner, venv / 'bin/python', '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check')
    index = ('--no-index', '--find-links=./wheels') if offline else ('--index-url', 'https://pypi.org/simple')
    run(*pip, 'install', '--quiet', '--no-cache-dir', *index, '--only-binary=:all:', '--require-hashes',
        '-r', 'requirements.txt', cwd=stage)
    run(*pip, 'check', cwd=stage)
    run('chown', '-Rh', 'root:root', venv)
    run('chmod', '-R', 'u=rwX,go=rX', venv)
    if offline:
        shutil.rmtree(wheels)


def upgrade_application(paths):
    # In-place upgrades are for compatible releases only. Never replace a local
    # systemd unit, accept unknown schema changes or repurpose somebody else's environment.
    legacy_accounts = False
    rebuild = False
    for source, installed in [('xd-invite.service', UNIT), ('requirements.txt', APP / 'requirements.txt'),
                              ('backend/accounts.py', APP / 'backend/accounts.py')]:
        if installed.resolve() != installed or not installed.is_file():
            raise SetupError(f'{source} 路径异常，已保留原安装。')
        content = installed.read_bytes()
        if content == (service_bytes(paths[source]) if source == 'xd-invite.service' else paths[source].read_bytes()):
            continue
        if source == 'requirements.txt' and hashlib.sha256(content).hexdigest() == PRE_STUDIO_LOCK_SHA256:
            rebuild = True
            continue
        if source == 'backend/accounts.py':
            digest = hashlib.sha256(content).hexdigest()
            if digest == LEGACY_ACCOUNTS_SHA256:
                legacy_accounts = True
                continue
            if digest in (PRE_MEMBERSHIP_ACCOUNTS_SHA256, PRE_HTTP_ACCOUNTS_SHA256):
                continue
        raise SetupError(f'{source} 存在差异，需要单独迁移，已保留原安装。')
    venv = APP / '.venv'
    if venv.resolve() != venv or not (venv / 'bin/python').is_file():
        raise SetupError('未找到原服务的独立 Python 环境。')
    old = application_version(APP / 'backend/__init__.py')
    new = application_version(paths['backend/__init__.py'])
    if new < old:
        raise SetupError('升级入口不会降级已安装的程序。')
    payload = payload_files(paths)
    if up_to_date(paths):
        message('已是相同版本，无需重启服务。')
        return False
    if shutil.disk_usage(APP.parent).free < 1024**3:
        raise SetupError('升级需要在 /opt 预留至少 1 GiB 可用空间。')
    # The final venv path stays unchanged. The isolated test uses bin/python
    # explicitly, never a script with an absolute interpreter in its shebang.
    with tempfile.TemporaryDirectory(dir=APP.parent, prefix='.xd-stage-') as temp:
        stage = Path(temp)
        prepare_files(stage, payload)
        stage.chmod(0o755)
        if rebuild:
            message('正在独立安装图片与实况照片依赖，原站点在检查期间继续运行。')
            stage_environment(stage)
        else:
            shutil.copytree(venv, stage / '.venv', symlinks=True)
        run('runuser', '-u', 'xd-invite', '--', 'env', '-i', 'PATH=/usr/bin:/bin', 'PYTHONUTF8=1',
            stage / '.venv/bin/python', '-B', 'smoke.py', cwd=stage)
        backup = APP.with_name(APP.name + '.backup-' + time.strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(3))
        if os.path.lexists(backup):
            raise SetupError('备份目录已存在。')
        switch_application(stage, backup)
    message('服务已升级到 v' + '.'.join(map(str, new)) + '，账号和站点配置已保留。')
    return legacy_accounts


def check_https(domain):
    def ready():
        return (request(domain, '/login', code=True) == '200' and
                request(domain, '/api/me', code=True) == '401' and
                request(domain, '/readyz', code=True) == '404')
    wait_until(ready, '本机 HTTPS 检查失败，请核对证书、域名和 Nginx 监听配置。')


def issue_certificate(domain, email):
    token = secrets.token_hex(16)
    probe = ACME / '.well-known/acme-challenge' / token
    write_exclusive(probe, token, 0o644)
    try:
        wait_until(lambda: request(domain, '/.well-known/acme-challenge/' + token, tls=False) == token,
                   'Nginx 本机域名验证路径不可用，未提交证书申请。')
    finally:
        probe.unlink(missing_ok=True)
    message('正在申请证书。请确保域名指向该服务器，并允许公网访问 TCP 80。')
    run('certbot', 'certonly', '--webroot', '-w', ACME, '--non-interactive', '--agree-tos',
        '--email', email, '--cert-name', domain, '-d', domain)
    if certificate_mode(domain) != 'reuse':
        raise SetupError('未找到签发后的证书。')


def renew_script(domain):
    return f'''#!/bin/sh
set -eu
if [ "${{RENEWED_LINEAGE:-}}" = "{LE}/live/{domain}" ]; then
    /usr/sbin/nginx -t && /usr/bin/systemctl reload nginx
fi
'''


def configure_site(domain, ipv6, email, previous=LOCAL):
    check_site_available(nginx_test(dump=True), domain)
    managed = bool(email) or (LE / 'renewal' / (domain + '.conf')).is_file()
    hook = renew_script(domain)
    if managed and os.path.lexists(HOOK) and not (matches(HOOK, hook) and os.access(HOOK, os.X_OK)):
        raise SetupError(f'已有不同的续期钩子 {HOOK}，请先核对。')
    if run('systemctl', 'is-active', '--quiet', 'nginx', check=False).returncode:
        run('systemctl', 'start', 'nginx')
    challenge = ACME / '.well-known/acme-challenge'
    if challenge.resolve() != challenge:
        raise SetupError('证书验证目录是符号链接，请先核对。')
    challenge.mkdir(mode=0o755, parents=True, exist_ok=True)
    site_text = None
    former, former_address = route_kind(previous), site_name(previous)
    switched = created_hook = False
    try:
        if email:
            initial = http_config(domain, ipv6, False)
            write_exclusive(SITE, initial, 0o644)
            site_text = initial
            reload_site()
            issue_certificate(domain, email)
        final = tls_config(domain, ipv6)
        if site_text is not None:
            if not matches(SITE, site_text):
                raise SetupError('验证期间站点配置已被其他程序修改，未覆盖。')
            SITE.unlink()
        write_exclusive(SITE, final, 0o644)
        site_text = final
        nginx_test()
        switched = True
        run(MANAGE, 'origin', domain)
        reload_site()
        check_https(domain)
        if managed:
            HOOK.parent.mkdir(parents=True, exist_ok=True)
            if not os.path.lexists(HOOK):
                write_exclusive(HOOK, hook, 0o755)
                created_hook = True
            run('systemctl', 'enable', '--now', 'certbot.timer')
        else:
            message('已使用现有证书，请通过原证书管理工具维护续期和 Nginx 重载。')
        run('systemctl', 'enable', 'nginx')
    except BaseException:
        # Keep any issued certificate and the working local app for a retry.
        if created_hook and matches(HOOK, hook):
            HOOK.unlink()
        if site_text is not None and matches(SITE, site_text):
            SITE.unlink()
            if run('nginx', '-t', check=False).returncode == 0:
                run('systemctl', 'reload', 'nginx', check=False)
        if switched and switch_origin(former, former_address, check=False).returncode:
            message('恢复原访问方式失败，请检查 sudo /opt/xd-invite/manage.sh check。')
        raise


def is_direct(origin):
    if not origin or not origin.startswith('https://') or ':' not in origin[8:]:
        return False
    if CONFIG.is_file():
        lines = CONFIG.read_text().splitlines()
        if f'XDOWNLOAD_ORIGIN={origin}' in lines:
            return 'XDOWNLOAD_DIRECT_HTTPS=1' in lines
    return True


def route_kind(origin):
    if origin == LOCAL:
        return 'local'
    if origin.startswith('http://'):
        return 'http'
    if is_direct(origin):
        return 'direct'
    if SITE.is_file() and f'# Managed by x-download for {site_name(origin)}\n' in SITE.read_text():
        return 'domain'
    if origin.endswith('.ts.net') and funnel.running():
        return 'funnel'
    return 'proxy'


def switch_origin(mode, address, *, check=True):
    action = 'proxy-origin' if mode == 'proxy' and ':' in address else 'origin'
    if mode == 'http':
        action = 'http-origin'
    if check:
        return run(MANAGE, action, address)
    return run(MANAGE, action, address, check=False)


def site_name(origin):
    if origin == LOCAL:
        return 'local'
    if origin.startswith('http://'):
        binds = [line.partition('=')[2] for line in CONFIG.read_text().splitlines()
                 if line.startswith('XDOWNLOAD_HTTP_BIND=')]
        if len(binds) != 1:
            raise SetupError('请核对 HTTP 直连监听设置。')
        target = origin[7:] + '@' + binds[0]
        if '@'.join(direct.http_target(target)) != target:
            raise SetupError('HTTP 直连地址无效。')
        return target
    address = origin.removeprefix('https://')
    if ':' in address:
        return direct.endpoint(address) if is_direct(origin) else access.proxy_address(address)
    return hostname(address)


def shortcut():
    # Never replace an existing file, dangling symlink, or command elsewhere on PATH.
    fallback = f'sudo {MANAGE}'
    try:
        SHORTCUT_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
        if (SHORTCUT_DIR.resolve() != SHORTCUT_DIR or SHORTCUT_DIR.stat().st_uid != 0
                or SHORTCUT_DIR.stat().st_mode & 0o022):
            return fallback
        search = f'{SHORTCUT_DIR}:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin'
        candidates = [SHORTCUT_DIR / name for name in ('x', 'xd', 'xdl')]
        for path in candidates:
            if path.is_symlink() and path.readlink() == MANAGE:
                return path.name
        for path in candidates:
            if os.path.lexists(path) or shutil.which(path.name, path=search):
                continue
            try:
                path.symlink_to(MANAGE)
                return path.name
            except FileExistsError:
                continue
    except OSError as exc:
        message(f'快捷命令未安装（{exc}），仍可使用完整管理命令。')
    return fallback


def confirm(question):
    return prompt(question + ' [y/N]  ').lower() in ('yes', 'y')


def ensure_service_ready(origin, installer_unit, *, access=False):
    """Offer to start a cleanly stopped installation only in the interactive wizard."""
    def ready():
        # If a port was taken after a reboot, the local worker can still change it.
        action = 'check-local' if access and (is_direct(origin) or route_kind(origin) == 'http') else 'check'
        return run(MANAGE, action, capture=True, check=False).returncode == 0

    if ready():
        return True
    info = run('systemctl', 'show', UNIT.name, '--property=LoadState,ActiveState,SubState,Result,'
               'FragmentPath,NeedDaemonReload,DropInPaths', capture=True, check=False)
    state = dict(line.split('=', 1) for line in info.stdout.splitlines() if '=' in line)
    if info.returncode or state.get('LoadState') != 'loaded':
        raise SetupError('无法确认 xd-invite 服务状态。请检查 sudo systemctl status xd-invite --no-pager。')
    active = state.get('ActiveState')
    if active == 'inactive' and state.get('SubState') == 'dead' and state.get('Result') == 'success':
        if not (installer_unit and sys.stdin.isatty() and sys.stdout.isatty()):
            raise SetupError('xd-invite 已停止。请在终端运行一键安装向导，或先执行 sudo systemctl start xd-invite 后重试。')
        if (state.get('FragmentPath') != str(UNIT) or state.get('NeedDaemonReload') != 'no'
                or state.get('DropInPaths') or UNIT.read_bytes() != service_bytes(installer_unit)):
            raise SetupError('xd-invite 服务配置与安装包不一致，未启动。请先核对 sudo systemctl cat xd-invite。')
        message(f'检测到 x-download 已停止。启动后会恢复原地址 {origin}，清理临时任务，保留账号和站点配置。')
        if not confirm('启动原服务并继续检查？'):
            message('已取消，服务保持停止，未更改安装。')
            return False
        check_listener()
        if run('systemctl', 'start', UNIT.name, check=False).returncode:
            raise SetupError('原服务启动失败，未升级。' + SERVICE_LOG)
    elif active not in ('active', 'activating'):
        raise SetupError(f'xd-invite 状态为 {active}，未启动或替换程序。' + SERVICE_LOG)

    # Type=simple can be active before the HTTP listener is accepting requests.
    message('正在等待原服务通过本机端口、登录页和登录保护检查…')
    deadline = time.monotonic() + 25
    while not ready():
        if (not access and is_direct(origin) and
                run(MANAGE, 'check-local', capture=True, check=False).returncode == 0):
            raise SetupError(f'本机服务正常，但自定义 HTTPS 端口未就绪。请用 sudo {MANAGE} access 选 5 更改端口或重试。')
        if time.monotonic() >= deadline:
            raise SetupError('原服务尚未通过本机检查，未升级。' + SERVICE_LOG)
        time.sleep(1)
    message('原服务已通过本机检查。')
    return True


def choose_direct(origin):
    message('使用服务器自己的 IPv4 或域名，直接通过 HTTPS 访问。网页不占用 80、443。')
    message('建议使用独立子域名。浏览器可能在同一主机的不同 HTTPS 端口之间共享登录 Cookie。')
    while True:
        value = prompt('服务器 IPv4 或域名（例如 video.example.com，输入 0 返回）  ')
        if value == '0':
            return None
        try:
            host = direct.host_name(value.lower().removeprefix('https://').removesuffix('/'))
            break
        except direct.DirectError as exc:
            message(str(exc))
    default = direct.DEFAULT_PORT
    while True:
        value = prompt(f'HTTPS 端口（1024–65535，回车使用 {default}，输入 0 返回）  ')
        if value == '0':
            return None
        try:
            port = direct.port_number(value or str(default))
            direct.check_port(port, origin)
            return f'{host}:{port}'
        except direct.DirectError as exc:
            message(str(exc))
            if '占用' in str(exc):
                suggested = access.suggest(8443 if default != 8443 else 8444)
                if suggested:
                    default = suggested
                    message(f'可改用 {suggested}，输入其他端口也可以。')


def choose_http():
    message('HTTP 没有加密，账号、密码和会话可能被窃听。只建议在隔离内网临时测试，公网请使用 HTTPS。')
    message('回车保持本机访问。对外测试需要指定服务器网卡的 IPv4，0.0.0.0 会监听所有网卡。')
    bind = prompt('监听 IPv4 [127.0.0.1]，输入 0 返回  ')
    if not bind or bind == '127.0.0.1':
        return 'local', None
    if bind == '0':
        return None
    host = prompt('浏览器使用的 IPv4 或完整域名  ') if bind == '0.0.0.0' else bind
    host = direct.host_name(host)
    direct.http_target(f'{host}:{18115 if direct.LOCAL_PORT != 18115 else 18116}@{bind}')
    default = access.suggest(18115) or 18115
    while True:
        raw = prompt(f'HTTP 测试端口 [{default}]，输入 0 返回  ')
        if raw == '0':
            return None
        try:
            address, bind = direct.http_target(f'{host}:{raw or default}@{bind}')
        except direct.DirectError as exc:
            message(str(exc))
            continue
        if not access.available(int(address.split(':')[1]), bind):
            message('此网卡或端口不可用，请换端口或输入 0 返回。')
            continue
        message(f'将监听 {bind}，明文网址 http://{address}/login。请在防火墙限制可信来源。')
        if prompt('确认了解风险并开启明文访问，请输入大写 HTTP，其他输入取消  ') != 'HTTP':
            return None
        return 'http', address + '@' + bind


def choose_access(origin):
    busy = occupied_ports()
    message('\n  x-download  ·  访问方式管理')
    if busy:
        message('  ' + '、'.join(map(str, busy)) + ' 已占用，不会停止现有网站。')
    message('  推荐  ' + access.environment(busy, bool(origin)))
    menu = ('\n  1  已有 HTTPS 反代   宝塔、Nginx 或 Caddy  ·  https://video.example.com\n'
            '  2  免自有域名       Tailscale Funnel，需授权  ·  https://设备名.ts.net\n'
            '  3  标准 HTTPS       有域名且 80、443 空闲，自动签发和续期\n'
            f'  4  本机 HTTP 测试   仅回环访问，明文传输  ·  {LOCAL}\n'
            '  5  独立 HTTPS       IP 或域名，自选端口  ·  https://video.example.com:8443\n'
            '                     可自动申请、导入或自签证书，80、443 都被占用时可用 DNS 验证\n')
    if origin:
        message(f'  本机服务已启动  ·  当前网址  {origin}/login')
        if is_direct(origin):
            try:
                _, days = direct.details(direct.certificate(site_name(origin)))
                message(f'  独立 HTTPS  ·  证书剩余 {days} 天' + ('，请检查续期' if days <= 14 else ''))
            except (OSError, subprocess.SubprocessError, ValueError):
                message('  无法读取证书，请选 6 检查。')
        menu += ('\n  6  管理证书与续期   7  生成反代配置\n'
                 '  8  检测访问状态     9  恢复上一次访问配置\n')
    menu += '\n 10  HTTP 直连测试    默认仅本机，外部明文访问需明确确认\n'
    message(menu + '  0  返回')
    while True:
        choice = prompt('请选择  ')
        if choice == '0':
            return 'exit', None
        if origin and choice in ('6', '7', '8', '9'):
            return {'6': 'cert', '7': 'guide', '8': 'verify', '9': 'restore'}[choice], None
        if choice == '10':
            try:
                result = choose_http()
                if result:
                    return result
            except direct.DirectError as exc:
                message(str(exc))
            message(menu + '  0  返回')
            continue
        if choice == '4':
            return 'local', None
        if choice == '2':
            return 'funnel', None
        if choice == '5':
            address = choose_direct(origin)
            if address:
                return 'direct', address
            message(menu + '  0  返回')
            continue
        if choice == '3' and busy:
            message('标准端口已被占用，请选 5 自定义端口，或选 1、2。')
            continue
        if choice in ('1', '3'):
            if choice == '1':
                message(f'请在反代中启用 HTTPS，将 / 转到 {LOCAL}，保留完整 Host。无需对外开放本机端口。')
            value = prompt('输入域名，反代可带端口（例如 video.example.com，0 返回）  ').lower()
            if value == '0':
                message(menu + '  0  返回')
                continue
            try:
                if choice == '1':
                    return 'proxy', access.proxy_address(value)
                return 'domain', hostname(value.removeprefix('https://').removesuffix('/'))
            except (SetupError, direct.DirectError) as exc:
                message(str(exc) + ' 请重新选择访问方式。')
                continue
        message('请输入菜单中的数字，不会自动开放端口。')


def probe_url(origin, path, *extra):
    # No redirects, cookies, credentials or proxy environment. Only read status
    # and the public worker marker, never print or store a remote page.
    reply = run('curl', '-q', '-sS', '--noproxy', '*', '--max-time', '6', '-o', os.devnull,
                '-w', '%{http_code} %header{x-xd-instance}', *extra, origin + path,
                check=False, capture=True)
    if reply.returncode:
        return '', ''
    code, _, marker = reply.stdout.partition(' ')
    return code, marker.strip()


def same_worker(domain, current, *, final=False):
    expected = '200' if current == 'https://' + domain else '400'
    local = probe_url(LOCAL, '/login', '-H', 'Host: ' + domain)
    if local[0] != expected or not re.fullmatch('[0-9a-f]{32}', local[1]):
        return False
    remote = 'https://' + domain
    if probe_url(remote, '/login') != local:
        return False
    return not final or (expected == '200' and probe_url(remote, '/api/me')[0] == '401'
                         and probe_url(remote, '/readyz')[0] == '404')


def verify_route(domain, current, *, final=False, wait=False):
    deadline = time.monotonic() + (120 if wait else 0)
    while not same_worker(domain, current, final=final):
        if time.monotonic() >= deadline:
            raise SetupError(f'https://{domain} 未通过本机服务与 HTTPS 入口的一致性检查。'
                             f'请核对 DNS、证书、Host 和上游 {LOCAL}，关闭网页缓存。')
        time.sleep(3)


def configure_route(mode, domain, previous):
    """Check the route before switching. Restore the prior origin on any failure."""
    former, former_address = route_kind(previous), site_name(previous)
    using_funnel = mode == 'funnel'
    was_running = funnel.running() if using_funnel else False
    switched = False
    try:
        if using_funnel:
            expected = domain
            domain = hostname(funnel.start())
            if expected and expected != domain:
                raise SetupError('Funnel 域名已变化，请通过访问菜单重新配置。')
        if mode == 'local':
            new = LOCAL
        elif mode == 'http':
            new = 'http://' + direct.http_target(domain)[0]
        elif mode == 'direct':
            direct.prepare_certificate(domain)
            new = 'https://' + domain
        else:
            new = 'https://' + domain
            message('正在检查 HTTPS 证书、反代目标和登录保护…')
            if previous != new:
                verify_route(domain, previous, wait=using_funnel)
        if previous != new:
            switch_origin(mode, 'local' if new == LOCAL else domain)
            switched = True  # The manager handles rollback if the initial restart fails.
        if mode in ('direct', 'http'):
            # The manager verifies the direct listener on loopback, not via public DNS/hairpin NAT.
            if previous == new:
                run(MANAGE, 'restart')  # Explicitly confirmed repair of a stopped listener.
        elif new != LOCAL:
            verify_route(domain, new, final=True, wait=using_funnel)
        if using_funnel:
            funnel.persist()
        elif switched:
            funnel.stop()
        return new
    except BaseException:
        if switched and switch_origin(former, former_address, check=False).returncode:
            message('恢复原访问方式失败，请检查服务状态和 /etc/xd-invite/site.env。')
        if using_funnel and not was_running:
            funnel.stop()
        raise


def show_access(origin, command, *, initialize=False, replace_pending=False):
    message('\n  x-download  ·  网页版服务已启动')
    if origin == LOCAL:
        message(f'当前仅服务器本机可访问  {LOCAL}/login。输入 {command}，选 1 设置 HTTPS。')
    else:
        message(f'登录网址  {origin}/login')
        if origin.startswith('http://'):
            message('⚠ 这是未加密的测试入口，请限制在可信内网。')
        if is_direct(origin):
            direct.describe(site_name(origin))
            try:
                certificates.status(site_name(origin))
            except (certificates.CertificateError, OSError, subprocess.SubprocessError):
                message(f'暂时无法确认自动维护状态，请用 {command} cert 检查证书设置。')
    if initialize:
        if sys.stdout.isatty():
            # Let the account tool write directly to the terminal. The installer
            # never captures the secret or passes it through an argument or file.
            extra = ('--replace-pending',) if replace_pending else ()
            run(MANAGE, 'init-admin', *extra)
        else:
            message(f'输出已重定向，未生成密码。首次使用请在终端运行 {command} init-admin。')
    message(f'下次管理  {command}    退出终端后服务继续运行。')


def show_upgrade_help(command):
    message(f'访问和证书管理  {command} access  ·  {command} cert  ·  {command} test-access')
    message(f'本站直连来源平台，已移除第三方解析。运行 {command} wechat status 查看视频号说明。')
    message(f'多个平台都无法解析时，可运行 {command} diagnose 检查网络。')


def remember_route(previous, current):
    # Save only the route, independent of WeChat settings, account data and secrets.
    mode, address = previous
    previous_origin = LOCAL if mode == 'local' else ('http://' + address.split('@')[0] if mode == 'http' else 'https://' + address)
    if not CONFIG.is_file() or previous_origin == current:
        return
    try:
        certificates.atomic_write(CONFIG.with_name('access.previous'), f'{mode} {address}\n'.encode())
    except OSError:
        message('新地址已生效，但未能保存上次访问方式，请检查配置目录磁盘空间。')


def restore_route(origin):
    path = CONFIG.with_name('access.previous')
    if not path.is_file() or path.resolve() != path or path.stat().st_uid or path.stat().st_mode & 0o077:
        raise SetupError('没有可用的上一次访问配置。成功切换一次后可使用此功能。')
    mode, _, address = path.read_text().strip().partition(' ')
    if mode == 'local' and address == 'local':
        target = LOCAL
    elif mode == 'http':
        target = 'http://' + direct.http_target(address)[0]
        if prompt('恢复后会明文传输账号、密码和会话。确认请键入 HTTP  ') != 'HTTP':
            return
    elif mode == 'direct':
        address = direct.endpoint(address)
        if not direct.certificate(address).is_file():
            raise SetupError('原直连证书缺失，未切换。')
        direct.check_port(int(address.split(':')[1]), origin)
        target = 'https://' + address
    elif mode in ('proxy', 'domain', 'funnel'):
        address = access.proxy_address(address) if mode == 'proxy' else hostname(address)
        target = 'https://' + address
    else:
        raise SetupError('无法识别上一次访问配置。')
    if target == origin:
        message('当前已使用此地址。')
        return
    if not confirm(f'恢复 {target}？将重启应用并清理临时任务，账号与解析设置不变。'):
        return
    previous = route_kind(origin), site_name(origin)
    if mode == 'domain':
        if not SITE.is_file() or not SITE.read_text().startswith(f'# Managed by x-download for {address}\n'):
            raise SetupError('原 Nginx 站点配置缺失，未切换。')
        switch_origin(mode, address)
        try:
            check_https(address)
            funnel.stop()
        except BaseException:
            switch_origin(*previous)
            raise
    else:
        target = configure_route(mode, address, origin)
    remember_route(previous, target)
    show_access(target, shortcut())


def select_profile(choice, address):
    host = address.split(':')[0]
    if choice == '1':
        if host[-1].isdigit():
            raise SetupError('自动申请需要公网域名。IP 直连请导入含该 IP 的证书或选择自签。')
        hostname(host)
        try:
            if resolve_domain(host):
                message('注意，独立 HTTPS 仅监听 IPv4，请确认 A 记录和客户端访问路径。')
        except SetupError:
            message('当前未确认域名解析。DNS 验证仍可签发，访问前请核对 A 记录。')
        profile = certificates.prompt_profile(address, prompt, certificate_consent, occupied_ports())
    else:
        profile = certificates.file_profile(address, prompt)
    if not profile:
        return None
    if choice == '1' and direct.certificate(address).exists():
        message('变更验证方式、邮箱或 DNS 凭据可能重新签发证书并消耗额度。')
    if direct.certificate(address).exists() and not confirm('验证通过后替换本站正在使用的证书和维护方式？'):
        return None
    return profile


def certificate_menu(origin):
    kind = route_kind(origin)
    address = site_name(origin)
    if kind == 'domain':
        cert = LE / 'live' / address / 'fullchain.pem'
        info, days = direct.details(cert)
        message(f'{address}  ·  {info}  ·  剩余 {days} 天')
        if not (LE / 'renewal' / (address + '.conf')).is_file():
            message('使用已有证书。请通过原工具续期并重载 Nginx。')
            return
        message('标准 HTTPS 使用系统 Certbot 自动续期。以下操作仅针对本站证书。')
        run('systemctl', 'status', 'certbot.timer', '--no-pager', '-n', '0', check=False)
        action = prompt('1  测试续期   2  检查并按需续期   3  查看日志   0  返回  ')
        if action in ('1', '2') and confirm('将联系证书机构验证本站域名，继续？'):
            extra = ('--dry-run',) if action == '1' else ()
            run('certbot', 'renew', '--cert-name', address, '--non-interactive', *extra)
            check_https(address)
        elif action == '3':
            run('journalctl', '-u', 'certbot.service', '-n', '30', '--no-pager')
        return
    if kind != 'direct':
        message('当前为 HTTP。请通过 x access 选 5 启用独立 HTTPS。' if kind in ('local', 'http')
                else '当前证书由反代或 Funnel 负责。更改访问方式请运行 x access。')
        return
    message(f'\n  独立 HTTPS  ·  {address}')
    try:
        direct.describe(address)
    except (OSError, ValueError, subprocess.SubprocessError):
        message('当前证书无法读取，请重新申请或导入。')
    certificates.status(address)
    message('  1  自动申请或更改验证方式      2  导入并同步已有证书\n'
            '  3  立即检查并按需更新          4  开启或关闭自动维护\n'
            '  5  查看维护日志                6  开启或关闭本机终端告警\n'
            '  7  立即重新申请                0  返回')
    choice = prompt('请选择  ')
    if choice in ('1', '2'):
        profile = select_profile(choice, address)
        if profile:
            live = certificates.system('is-active', '--quiet', UNIT.name, check=False)
            with certificates.provision(address, profile, live=live):
                message('已启用自动维护。' + ('HTTPS 检查通过，无需重启。' if live else '服务保持停止，下次启动生效。'))
            direct.describe(address)
    elif choice in ('3', '7'):
        if choice == '7':
            current = certificates.read_profile(address)
            if not current or current['method'] == 'files':
                message('请先选择 1 设置自动申请。自备证书请通过原工具续期，再选 3 同步。')
                return
            if not confirm('重新申请会消耗签发额度，通常只需按需续期。继续？'):
                return
        certificates.maintain(address, force=choice == '7')
    elif choice == '5':
        run('journalctl', '-u', certificates.SERVICE, '-n', '40', '--no-pager')
    elif choice in ('4', '6'):
        profile = certificates.read_profile(address)
        if not profile:
            raise SetupError('请先选择 1 或 2 设置证书来源。')
        key = 'enabled' if choice == '4' else 'notify'
        name = '自动维护' if key == 'enabled' else '在本机登录终端通过 wall 提醒续期失败或即将过期'
        enable = not profile.get(key)
        if confirm(('开启' if enable else '关闭') + name + '？'):
            if enable and key == 'enabled':
                certificates.install_timer()
                profile['next'] = 0
            if enable and key == 'notify' and not shutil.which('wall'):
                raise SetupError('本机未安装 wall。续期日志仍可查看。')
            profile[key] = enable
            certificates.save_profile(address, profile)
            certificates.status(address)


def handle_management(action, origin):
    if action == 'maintain':
        if is_direct(origin):
            certificates.maintain(site_name(origin), scheduled=True)
    elif action == 'cert':
        certificate_menu(origin)
    elif action == 'guide':
        default = site_name(origin) if route_kind(origin) in ('domain', 'proxy') else ''
        address = prompt(f'反代域名，可带端口 [{default or "video.example.com"}]，0 返回  ')
        if address != '0':
            message(access.proxy_guide(address or default or 'video.example.com', LOCAL))
    elif action == 'restore':
        restore_route(origin)
    elif action == 'verify':
        run(MANAGE, 'check')
        kind = route_kind(origin)
        if kind == 'direct':
            direct.describe(site_name(origin))
            certificates.status(site_name(origin))
            message('本机 HTTPS 和登录保护通过。公网连通性还需从其他设备确认。')
        elif kind == 'http':
            message('HTTP 直连和登录保护通过。明文仅适合受信任的内网。')
        elif kind == 'local':
            message(f'当前仅回环监听 {LOCAL}，无需开放防火墙。')
        else:
            verify_route(site_name(origin), origin, final=True)
            message('域名、证书、反代目标及登录保护检查通过。')


def main():
    parser = argparse.ArgumentParser(prog='install-server.sh', allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--domain')
    modes.add_argument('--proxy')
    modes.add_argument('--direct')
    modes.add_argument('--funnel', action='store_true')
    modes.add_argument('--local', action='store_true')
    modes.add_argument('--upgrade', action='store_true')
    modes.add_argument('--access', action='store_true', help=argparse.SUPPRESS)
    modes.add_argument('--manage', choices=('guide', 'cert', 'verify', 'restore', 'maintain'))
    parser.add_argument('--local-port')
    parser.add_argument('--email')
    parser.add_argument('--agree-tos', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not (3, 11) <= sys.version_info[:2] <= (3, 13):
        raise SetupError('需要系统 Python 3.11 至 3.13。')
    args.access = bool(args.access or args.manage)
    paths = None if args.access else sources()
    current_port = configured_port()
    if args.local_port and APP.exists() and access.backend_port(args.local_port) != current_port:
        raise SetupError('已有服务的本机端口会保留，修改外部端口请使用 x access。')
    set_backend_port(args.local_port or current_port)
    domain = access.proxy_address(args.proxy) if args.proxy else hostname(args.domain) if args.domain else None
    if args.direct is not None:
        domain = direct.endpoint(args.direct)
    if args.check:
        if not os.path.lexists(APP):
            check_local_port()
        if args.direct:
            current = installed_origin() if os.access(CONFIG, os.R_OK) else None
            direct.check_port(int(domain.split(':')[1]), current)
        elif domain:
            resolve_domain(domain.split(':')[0])
        extra = ('openssl',) if args.direct else ('nginx', 'certbot') if args.domain else ()
        need = missing(BASE_PACKAGES + extra)
        message('系统、架构、Python 和安装文件检查通过。此检查不会安装或修改服务。')
        if need:
            message('安装时将自动补齐所需软件包  ' + ' '.join(need))
        if APP.exists():
            message('检测到已有安装，安装入口不会覆盖程序或账号。')
        return
    if os.geteuid() != 0:
        raise SetupError('请使用 root 或 sudo 运行。')
    origin = installed_origin()
    if not origin and (args.upgrade or args.access):
        raise SetupError('尚未安装，请先运行首次安装命令。')
    mode = next((key for key in ('proxy', 'funnel', 'domain', 'local', 'direct') if getattr(args, key)), None)
    interactive = mode is None
    if origin:
        site_name(origin)
        if args.manage:
            handle_management(args.manage, origin)
            return
        unit = paths['xd-invite.service'] if interactive and not (args.upgrade or args.access) else None
        if not ensure_service_ready(origin, unit, access=args.access):
            return
    else:
        if interactive and not args.local_port and not access.available(direct.LOCAL_PORT, '127.0.0.1'):
            suggested = access.suggest(18114, loopback=True)
            message('本机 18113 已被占用，可选其他回环端口，不影响现有网站。')
            while True:
                value = prompt(f'本机端口 [建议 {suggested or "手动输入"}]，0 取消  ')
                if value == '0':
                    return
                try:
                    set_backend_port(value or suggested)
                    check_listener()
                    break
                except (SetupError, direct.DirectError) as exc:
                    message(str(exc))
        check_local_port()
    if args.upgrade:
        legacy_accounts = upgrade_application(paths)
        command = shortcut()
        show_access(origin, command, initialize=True, replace_pending=legacy_accounts)
        show_upgrade_help(command)
        return
    upgraded = False
    legacy_accounts = False
    initialize = True
    if origin and paths and not up_to_date(paths):
        if interactive:
            version = '.'.join(map(str, application_version(APP / 'backend/__init__.py')))
            message(f'发现已有安装 v{version}，将保留账号、密码和站点配置。更新会重启应用并清理临时任务。')
            if not confirm('已取回所需文件，继续更新并设置访问方式？'):
                message('已取消，未更改安装。')
                return
            legacy_accounts = upgrade_application(paths)
            upgraded = True
            show_upgrade_help(shortcut())
        elif not (APP / 'setup_server.py').is_file() or (mode == 'direct' and not (APP / 'direct.py').is_file()):
            raise SetupError('请先运行一键命令并按提示更新旧版，再设置访问方式。')
        else:
            # Explicit routing options do not install a newer management command.
            initialize = False
    # Re-running setup on an existing HTTPS site never changes its address silently.
    if origin and origin != LOCAL and not args.access:
        if mode and (not domain or origin != 'https://' + domain):
            raise SetupError(f'已配置站点 {origin}。如需切换，请打开管理菜单，选择「设置访问方式」。')
        command = shortcut()
        try:
            if is_direct(origin) or route_kind(origin) == 'http':
                run(MANAGE, 'check')
            elif SITE.is_file() and f'server_name {site_name(origin)};' in SITE.read_text():
                check_https(site_name(origin))
            else:
                verify_route(site_name(origin), origin, final=True)
        except SetupError:
            message(f'已保留站点和账号，输入 {command} 可检查或更改访问方式。')
            raise
        show_access(origin, command, initialize=initialize, replace_pending=legacy_accounts)
        return
    if interactive:
        mode, domain = choose_access(origin)
        if mode in ('cert', 'guide', 'verify', 'restore'):
            handle_management(mode, origin)
            return
        if mode == 'exit':
            if origin:
                message(f'下次管理  {shortcut()}')
            return
    if mode == 'funnel':
        message('将按需安装独立的 Tailscale，使用你的账号授权，将登录页发布到公网。'
                '访问受该服务可用性、账号权限和带宽限制。')
        if not confirm('同意使用 Tailscale Funnel？'):
            message('已取消免域名访问。')
            if origin:
                message(f'下次管理  {shortcut()}')
            return
    same_address = (mode == 'local' and origin == LOCAL) or (mode in ('proxy', 'direct') and origin == 'https://' + domain)
    profile = None
    if mode == 'direct':
        if same_address and not is_direct(origin):
            raise SetupError('此地址已由反代管理，请选择空闲的直连端口。')
        if same_address:
            if run(MANAGE, 'check', capture=True, check=False).returncode == 0:
                show_access(origin, shortcut(), initialize=initialize, replace_pending=legacy_accounts)
                message('要在当前地址更换证书或开通续期，请运行 x cert。')
                return
            message('当前自定义 HTTPS 端口未就绪，可以重启应用重新监听。')
        port = int(domain.split(':')[1])
        if not interactive:
            direct.check_port(port, origin)
        message(f'将监听所有 IPv4 网卡的 TCP {port}，登录网址为 https://{domain}/login。')
        message('不会自动放行防火墙。自签证书会触发浏览器警告，请核对指纹。')
        if origin:
            message('切换会重启应用并清理临时任务，保留账号。')
        if interactive:
            if (LE / 'live' / domain.split(':')[0] / 'fullchain.pem').is_file():
                message('检测到同域名的现有证书，选择 2 可直接导入。')
            message('  1  自动申请免费证书并续期（需要域名）\n  2  导入已有证书，自动同步源文件\n  y  复用本站证书，没有时生成自签证书')
            answer = prompt('选择证书来源并启用此端口，直接回车取消  ').lower()
            if answer in ('1', '2'):
                profile = select_profile(answer, domain)
                if not profile:
                    return
            elif answer not in ('y', 'yes'):
                message('已取消，未启用新端口。')
                return
    elif mode == 'http':
        if not confirm('确定在指定网卡启用明文直连？公网不安全，已有服务会重启。'):
            return
    elif mode == 'proxy' and interactive:
        message(access.proxy_guide(domain, LOCAL))
        if origin and not same_address:
            message('切换地址会重启应用并清理临时任务，保留账号。')
        if not confirm('反代已配置完成，现在检查并切换？'):
            message('已取消。完成反代设置后，可用安装命令或 x access 重试。')
            return
    elif origin and interactive and not upgraded and not same_address:
        if not confirm('切换地址会重启应用并清理临时任务，保留账号。继续？'):
            message('已保留当前访问方式。')
            return
    email = None
    if mode == 'domain':
        preflight_web(domain)
        ipv6 = resolve_domain(domain)
        if certificate_mode(domain) == 'issue':
            email = certificate_consent(args.email, args.agree_tos)
    if not origin:
        dependencies(BASE_PACKAGES)
        install_application(paths)
        origin = LOCAL
    command = shortcut()
    prior = route_kind(origin), site_name(origin)
    try:
        if mode == 'direct':
            dependencies(('openssl',))
        if mode == 'domain':
            managed = email or (LE / 'renewal' / (domain + '.conf')).is_file()
            dependencies(('nginx', 'certbot') if managed else ('nginx',))
            configure_site(domain, ipv6, email, previous=origin)
            funnel.stop()
            origin = 'https://' + domain
            message('本机 HTTPS 已通过检查，请在电脑浏览器确认公网访问。')
        else:
            if mode == 'proxy' and is_direct(origin) and origin == 'https://' + domain:
                raise SetupError('此端口正由本站独立 HTTPS 使用，请先为反代选择其他端口。')
            with certificates.provision(domain, profile) if profile else nullcontext():
                origin = configure_route(mode, domain, origin)
        remember_route(prior, origin)
        show_access(origin, command, initialize=initialize, replace_pending=legacy_accounts)
    except BaseException:
        message(f'已保留应用和账号。输入 {command} 选 1 可重新设置访问方式。')
        raise


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('操作已中断，请检查上方提示。')
    except subprocess.TimeoutExpired:
        sys.exit('操作超时。请检查网络和设备授权后重试。')
    except subprocess.CalledProcessError as exc:
        sys.exit(f'执行 {Path(exc.cmd[0]).name} 失败，退出码 {exc.returncode}。请检查上方提示。')
    except (SetupError, direct.DirectError, certificates.CertificateError, funnel.FunnelError, OSError) as exc:
        sys.exit(f'操作已停止。{exc}')
