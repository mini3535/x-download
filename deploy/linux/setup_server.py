"""Install the service from source or a Linux release and optionally configure HTTPS."""
from __future__ import annotations

import argparse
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
    from . import direct, funnel
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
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
# Only these tracked files may enter the application tree. In particular, no .git,
# local configuration, cookies, credentials, desktop entry point, or user downloads.
BACKEND = ('__init__', 'accounts', 'api_docs', 'cookies', 'diagnostics', 'direct_https', 'douk_adapter', 'download_names', 'engines', 'ffmpeg',
           'invite_app', 'invited', 'live_api', 'live_rooms', 'media_api', 'member_downloads', 'paths', 'sharing', 'site_youtube', 'wechat')
PLAYERS = ('hls.min.js', 'mpegts.js', 'NOTICE.txt', 'hls.js-LICENSE.txt', 'mpegts.js-LICENSE.txt')
ASSETS = ('web/index.html', 'web/admin.html', 'web/assets/membership.js', 'web/assets/membership.css', 'backend/templates/login.html', 'web/assets/x-download-logo.svg',
          'web/assets/x-download-mark.svg',
          'web/assets/theme.css', 'web/assets/workbench.css', 'web/assets/platforms.js',
          'web/assets/workbench.js', 'web/assets/coast.svg', 'web/assets/conductor.svg', 'web/assets/harbor.svg',
          *(f'web/assets/players/{name}' for name in PLAYERS))
DEPLOY = ('install.sh', 'manage.sh', 'requirements.txt', 'site.conf.in', 'smoke.py', 'xd-invite.service',
          'setup_server.py', 'funnel.py', 'direct.py')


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
    if len(values) != 1 or (values[0] != LOCAL and not values[0].startswith('https://')):
        raise SetupError(f'请检查 {CONFIG} 中的 XDOWNLOAD_ORIGIN。')
    return values[0]


def check_listener():
    with socket.socket() as probe:
        try:
            # A recently stopped worker can have connections in TIME_WAIT.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', 18113))
        except OSError as exc:
            raise SetupError('本机 18113 端口已占用或不可用，请先检查现有服务。') from exc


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
    # Both layouts use the non-root venv, smoke test and systemd checks in install.sh.
    if (HERE / 'SHA256SUMS').is_file():
        if not (HERE / 'wheels').is_dir() or (HERE / 'wheels').is_symlink():
            raise SetupError('离线包缺少依赖目录，请重新解压完整安装包。')
        message('正在使用安装包内已校验的 Python 依赖。')
        run('bash', 'install.sh', '--install', cwd=HERE)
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
        run('bash', 'install.sh', '--install', cwd=stage)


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
    runtime = ('manage.sh', 'requirements.txt', 'smoke.py', 'site.conf.in', 'setup_server.py', 'funnel.py', 'direct.py')
    return {name: src for name, src in paths.items() if name.startswith(('backend/', 'web/')) or name in runtime}


def up_to_date(paths):
    return all((APP / name).is_file() and not (APP / name).is_symlink()
               and (APP / name).read_bytes() == src.read_bytes() for name, src in payload_files(paths).items())


def upgrade_application(paths):
    # In-place upgrades are for compatible releases only. Never replace a local
    # systemd unit, accept unknown schema changes or repurpose somebody else's environment.
    legacy_accounts = False
    for source, installed in [('xd-invite.service', UNIT), ('requirements.txt', APP / 'requirements.txt'),
                              ('backend/accounts.py', APP / 'backend/accounts.py')]:
        if installed.resolve() != installed or not installed.is_file():
            raise SetupError(f'{source} 路径异常，已保留原安装。')
        content = installed.read_bytes()
        if content == paths[source].read_bytes():
            continue
        if source == 'backend/accounts.py':
            digest = hashlib.sha256(content).hexdigest()
            if digest == LEGACY_ACCOUNTS_SHA256:
                legacy_accounts = True
                continue
            if digest == PRE_MEMBERSHIP_ACCOUNTS_SHA256:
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
        shutil.copytree(venv, stage / '.venv', symlinks=True)
        stage.chmod(0o755)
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
        if switched and run(MANAGE, 'origin', site_name(previous), check=False).returncode:
            message('恢复原访问方式失败，请检查 sudo /opt/xd-invite/manage.sh check。')
        raise


def site_name(origin):
    if origin == LOCAL:
        return 'local'
    address = origin.removeprefix('https://')
    return direct.endpoint(address) if ':' in address else hostname(address)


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
        action = 'check-local' if access and ':' in site_name(origin) else 'check'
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
                or state.get('DropInPaths') or UNIT.read_bytes() != installer_unit.read_bytes()):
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
        if (not access and ':' in site_name(origin) and
                run(MANAGE, 'check-local', capture=True, check=False).returncode == 0):
            raise SetupError(f'本机服务正常，但自定义 HTTPS 端口未就绪。请用 sudo {MANAGE} access 选 5 更改端口或重试。')
        if time.monotonic() >= deadline:
            raise SetupError('原服务尚未通过本机检查，未升级。' + SERVICE_LOG)
        time.sleep(1)
    message('原服务已通过本机检查。')
    return True


def choose_direct(origin):
    message('使用服务器自己的 IPv4 或域名，直接通过 HTTPS 访问。无需反代，不修改 80、443。')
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
    while True:
        value = prompt(f'HTTPS 端口（1024–65535，回车使用 {direct.DEFAULT_PORT}，输入 0 返回）  ')
        if value == '0':
            return None
        try:
            port = direct.port_number(value or str(direct.DEFAULT_PORT))
            direct.check_port(port, origin)
            return f'{host}:{port}'
        except direct.DirectError as exc:
            message(str(exc))


def choose_access(origin):
    busy = occupied_ports()
    message('\n  x-download  ·  选择访问方式')
    if busy:
        message('  检测到 ' + '、'.join(map(str, busy)) + ' 已占用。选 5 可自定义端口，也可以选 1 或 2。')
    menu = ('  1  使用已有 HTTPS 反代（宝塔、Nginx 等）\n'
            '  2  免自有域名 HTTPS（Tailscale Funnel，需浏览器授权）\n'
            '  3  自有域名自动配置 HTTPS（需要 80 和 443 空闲）\n'
            '  4  仅服务器本机测试（不能直接从其他电脑打开）\n'
            '  5  自定义 HTTPS 端口（IPv4 或域名，80、443 已占用也可用）\n'
            '  0  退出')
    message(menu)
    if origin and origin != LOCAL:
        message(f'  当前网址  {origin}/login')
    while True:
        choice = prompt('请选择  ')
        if choice == '0':
            return 'exit', None
        if choice == '4':
            return 'local', None
        if choice == '2':
            return 'funnel', None
        if choice == '5':
            address = choose_direct(origin)
            if address:
                return 'direct', address
            message(menu)
            continue
        if choice == '3' and busy:
            message('端口已被占用，请选 5 自定义端口，或选 1、2。')
            continue
        if choice in ('1', '3'):
            if choice == '1':
                message('请在现有面板为独立子域名启用 HTTPS，将 / 反代到 ' + LOCAL +
                        '，保留原域名 Host。无需开放 18113。')
            value = prompt('请输入子域名（例如 video.example.com）  ').lower()
            try:
                domain = hostname(value.removeprefix('https://').removesuffix('/'))
            except SetupError as exc:
                message(str(exc) + ' 请重新选择访问方式。')
                continue
            return ('proxy' if choice == '1' else 'domain'), domain
        message('请输入 1、2、3、4、5 或 0，不会自动开放端口。')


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
                             '请核对 DNS、证书、Host 和上游 http://127.0.0.1:18113，关闭网页缓存。')
        time.sleep(3)


def configure_route(mode, domain, previous):
    """Check the route before switching. Restore the prior origin on any failure."""
    using_funnel = mode == 'funnel'
    was_running = funnel.running() if using_funnel else False
    switched = False
    try:
        if using_funnel:
            domain = hostname(funnel.start())
        if mode == 'local':
            new = LOCAL
        elif mode == 'direct':
            direct.prepare_certificate(domain)
            new = 'https://' + domain
        else:
            new = 'https://' + domain
            message('正在检查 HTTPS 证书、反代目标和登录保护…')
            if previous != new:
                verify_route(domain, previous, wait=using_funnel)
        if previous != new:
            run(MANAGE, 'origin', site_name(new))
            switched = True  # The manager handles rollback if the initial restart fails.
        if mode == 'direct':
            # The manager verifies TLS on loopback, not via public DNS/hairpin NAT.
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
        if switched and run(MANAGE, 'origin', site_name(previous), check=False).returncode:
            message('恢复原访问方式失败，请检查服务状态和 /etc/xd-invite/site.env。')
        if using_funnel and not was_running:
            funnel.stop()
        raise


def show_access(origin, command, *, initialize=False, replace_pending=False):
    message('\n  x-download  ·  网页版服务已启动')
    if origin == LOCAL:
        message(f'当前仅服务器本机可访问。输入 {command}，选 1 设置 HTTPS。')
    else:
        message(f'登录网址  {origin}/login')
        if ':' in site_name(origin):
            direct.describe(site_name(origin))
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
    message(f'视频号设置保持不变。运行 {command} wechat status 查看当前模式。')
    message(f'若仅有微信预览和封面，可运行 {command} wechat ask，再刷新网页点「同意并解析」。')
    message(f'多个平台都无法解析时，可运行 {command} diagnose 检查网络。')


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
    parser.add_argument('--email')
    parser.add_argument('--agree-tos', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not (3, 11) <= sys.version_info[:2] <= (3, 13):
        raise SetupError('需要系统 Python 3.11 至 3.13。')
    paths = None if args.access else sources()
    domain = hostname(args.domain or args.proxy) if (args.domain or args.proxy) else None
    if args.direct is not None:
        domain = direct.endpoint(args.direct)
    if args.check:
        if not os.path.lexists(APP):
            check_local_port()
        if args.direct:
            current = installed_origin() if os.access(CONFIG, os.R_OK) else None
            direct.check_port(int(domain.split(':')[1]), current)
        elif domain:
            resolve_domain(domain)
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
        unit = paths['xd-invite.service'] if interactive and not (args.upgrade or args.access) else None
        if not ensure_service_ready(origin, unit, access=args.access):
            return
    else:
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
            if ':' in site_name(origin):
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
    if mode == 'direct':
        if same_address:
            if run(MANAGE, 'check', capture=True, check=False).returncode == 0:
                show_access(origin, shortcut(), initialize=initialize, replace_pending=legacy_accounts)
                return
            message('当前自定义 HTTPS 端口未就绪，可以重启应用重新监听。')
        port = int(domain.split(':')[1])
        if not interactive:
            direct.check_port(port, origin)
        message(f'将监听所有 IPv4 网卡的 TCP {port}，登录网址为 https://{domain}/login。')
        message('没有专用证书时将生成自签证书，浏览器会提示不受信任。不会自动放行防火墙。')
        if origin:
            message('切换会重启应用并清理临时任务，保留账号。')
        if interactive and not confirm('启用此 HTTPS 端口？'):
            message('已取消，未启用新端口。')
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
            origin = configure_route(mode, domain, origin)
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
    except (SetupError, direct.DirectError, funnel.FunnelError, OSError) as exc:
        sys.exit(f'操作已停止。{exc}')
