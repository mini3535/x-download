"""Install the service from source or a Linux release and optionally configure HTTPS."""
from __future__ import annotations

import argparse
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP = Path('/opt/xd-invite')
MANAGE = APP / 'manage.sh'
CONFIG = Path('/etc/xd-invite/site.env')
UNIT = Path('/etc/systemd/system/xd-invite.service')
LOCAL = 'http://127.0.0.1:18113'
SITE = Path('/etc/nginx/conf.d/xd-invite.conf')
ACME = Path('/var/www/xd-invite-acme')
LE = Path('/etc/letsencrypt')
HOOK = LE / 'renewal-hooks/deploy/xd-invite'
TERMS = 'https://letsencrypt.org/repository/'
PYTHON = '/usr/bin/python3'
BASE_PACKAGES = ('python3', 'python3-venv', 'ca-certificates', 'curl', 'ffmpeg')
# Only these tracked files may enter the application tree. In particular, no .git,
# local configuration, cookies, credentials, desktop entry point, or user downloads.
BACKEND = ('__init__', 'accounts', 'api_docs', 'cookies', 'douk_adapter', 'engines', 'ffmpeg',
           'invite_app', 'invited', 'live_api', 'live_rooms', 'media_api', 'paths', 'sharing', 'wechat')
PLAYERS = ('hls.min.js', 'mpegts.js', 'NOTICE.txt', 'hls.js-LICENSE.txt', 'mpegts.js-LICENSE.txt')
ASSETS = ('web/index.html', 'backend/templates/login.html', 'web/assets/x-download-logo.svg',
          'web/assets/x-download-mark.svg', *(f'web/assets/players/{name}' for name in PLAYERS))
DEPLOY = ('install.sh', 'manage.sh', 'requirements.txt', 'site.conf.in', 'smoke.py', 'xd-invite.service', 'setup_server.py')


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


def check_local_port():
    with socket.socket() as probe:
        try:
            probe.bind(('127.0.0.1', 18113))
        except OSError as exc:
            raise SetupError('本机 18113 端口已占用或不可用，请先检查现有服务。') from exc
    if shutil.disk_usage('/var').free < 4 * 1024**3:
        raise SetupError('/var 至少需要 4 GiB 可用空间，请先清理或扩容。')


def preflight_web(domain):
    if os.path.lexists(SITE):
        raise SetupError(f'{SITE} 已存在，请先核对。')
    if shutil.which('nginx'):
        check_site_available(nginx_test(dump=True), domain)
    if run('systemctl', 'is-active', '--quiet', 'nginx', check=False).returncode:
        # Apt may start Nginx during installation. Leave an existing web server alone.
        for port in (80, 443):
            with socket.socket() as probe:
                try:
                    probe.bind(('0.0.0.0', port))
                except OSError as exc:
                    raise SetupError(f'端口 {port} 不可用，请先用 --local 安装，再手动接入现有反向代理。') from exc


def missing(packages):
    return [p for p in packages if run('dpkg-query', '-W', '-f=${db:Status-Status}', p,
                                      capture=True, check=False).stdout != 'installed']


def dependencies(packages):
    need = missing(packages)
    if need:
        message('安装系统依赖  ' + ' '.join(need))
        run('apt-get', 'update')
        run('apt-get', 'install', '-y', '--no-install-recommends', *need,
            env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})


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
            'download', '--no-cache-dir', '--only-binary=:all:', '--require-hashes',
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


def upgrade_application(paths):
    # In-place upgrades are for compatible releases only. Never replace a local
    # systemd unit, migrate accounts or repurpose somebody else's environment.
    for source, installed in [('xd-invite.service', UNIT), ('requirements.txt', APP / 'requirements.txt'),
                              ('backend/accounts.py', APP / 'backend/accounts.py')]:
        if installed.resolve() != installed or paths[source].read_bytes() != installed.read_bytes():
            raise SetupError(f'{source} 存在差异，需要单独迁移，已保留原安装。')
    venv = APP / '.venv'
    if venv.resolve() != venv or not (venv / 'bin/python').is_file():
        raise SetupError('未找到原服务的独立 Python 环境。')
    old = application_version(APP / 'backend/__init__.py')
    new = application_version(paths['backend/__init__.py'])
    if new < old:
        raise SetupError('升级入口不会降级已安装的程序。')
    payload = {name: src for name, src in paths.items()
               if name.startswith(('backend/', 'web/')) or name in ('manage.sh', 'requirements.txt', 'smoke.py', 'site.conf.in')}
    if all((APP / name).is_file() and (APP / name).read_bytes() == src.read_bytes() for name, src in payload.items()):
        message('已是相同版本，无需重启服务。')
        return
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


def configure_site(domain, ipv6, email):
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
        if switched and run(MANAGE, 'origin', 'local', check=False).returncode:
            message('恢复本机访问失败，请检查 sudo /opt/xd-invite/manage.sh check。')
        raise


def main():
    parser = argparse.ArgumentParser(prog='install-server.sh', allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--domain')
    modes.add_argument('--local', action='store_true')
    modes.add_argument('--upgrade', action='store_true')
    parser.add_argument('--email')
    parser.add_argument('--agree-tos', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not (3, 11) <= sys.version_info[:2] <= (3, 13):
        raise SetupError('需要系统 Python 3.11 至 3.13。')
    paths = sources()
    domain = hostname(args.domain) if args.domain else None
    if args.check:
        if not os.path.lexists(APP):
            check_local_port()
        if domain:
            resolve_domain(domain)
        need = missing(BASE_PACKAGES + (('nginx', 'certbot') if domain else ()))
        message('系统、架构、Python 和安装文件检查通过。此检查不会安装或修改服务。')
        if need:
            message('安装时将自动补齐所需软件包  ' + ' '.join(need))
        if APP.exists():
            message('检测到已有安装，安装入口不会覆盖程序或账号。')
        return
    if os.geteuid() != 0:
        raise SetupError('请从仓库根目录执行 sudo bash install-server.sh。')
    origin = installed_origin()
    if args.upgrade:
        if not origin:
            raise SetupError('尚未安装，请先运行首次安装命令。')
        run(MANAGE, 'check')
        upgrade_application(paths)
        return
    if origin:
        run(MANAGE, 'check')
        if origin != LOCAL:
            if args.local or (domain and origin != 'https://' + domain):
                raise SetupError(f'已配置站点 {origin}。为保护现有服务，此入口不会切换或移除已启用的域名。')
            check_https(hostname(origin.removeprefix('https://')))
            message(f'站点已运行，未重复安装。登录页为 {origin}/login')
            return
    if not origin:
        check_local_port()
    if not domain and not args.local:
        value = prompt('请输入已解析到本机的域名（例如 video.example.com，回车仅本机使用）  ')
        domain = hostname(value) if value else None
    email = None
    if domain:
        ipv6 = resolve_domain(domain)
        preflight_web(domain)
        if certificate_mode(domain) == 'issue':
            email = certificate_consent(args.email, args.agree_tos)
        if origin == LOCAL:
            message('接入域名会重启已有本机服务并清理临时任务。')
            if not args.domain and prompt('已取回所需的临时文件，继续？[y/N]  ').lower() not in ('y', 'yes'):
                raise SetupError('已取消，保留本机配置。')
    if not origin:
        dependencies(BASE_PACKAGES)
        install_application(paths)
        run(MANAGE, 'check')
    if domain:
        try:
            managed = email or (LE / 'renewal' / (domain + '.conf')).is_file()
            dependencies(('nginx', 'certbot') if managed else ('nginx',))
            configure_site(domain, ipv6, email)
        except BaseException:
            message(f'未完成 HTTPS。已保留应用和账号，检查 DNS、端口及证书后可重试 sudo bash install-server.sh --domain {domain}')
            raise
        message(f'本机 HTTPS 检查通过。请从外部浏览器打开 https://{domain}/login 验证公网访问。')
    else:
        message(f'本机登录页为 {LOCAL}/login。请通过 SSH 隧道访问，勿开放 18113。')
    message('创建首个一次性邀请可运行 sudo /opt/xd-invite/manage.sh invite alice')


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('安装已中断，请检查上方提示。')
    except subprocess.CalledProcessError as exc:
        sys.exit(f'执行 {Path(exc.cmd[0]).name} 失败，退出码 {exc.returncode}。请检查上方提示。')
    except (SetupError, OSError) as exc:
        sys.exit(f'安装已停止。{exc}')
