"""Root-only certificate maintenance for the optional direct HTTPS listener."""
from __future__ import annotations

from contextlib import contextmanager
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import warnings

if __package__:
    from . import direct
else:
    import direct

HERE = Path(__file__).resolve().parent
STATE = Path('/etc/xd-invite/certificates')
UNITS = Path('/etc/systemd/system')
TIMER = 'xd-invite-cert.timer'
SERVICE = 'xd-invite-cert.service'
VERSION = '4.35.2'
SERVER = 'https://acme-v02.api.letsencrypt.org/directory'
# Release archive and extracted executable, in that order. The client is
# downloaded only when an administrator selects ACME on a custom port.
DIGESTS = {
    'amd64': ('ee5be4bf457de8e3efa86a51651c75c87f0ee0e4e9f3ae14f6034d68365770f3',
              'fb98f19242ceffc3b41061e10251a41c3b3dfd1bb542296604d9c9e2f42e9d15'),
    'arm64': ('e1f153179098d27ce044aaaa168c0e323d50ae71b0f1a147aa8ae49ac6b14d89',
              '63cfef9876fc013ea6af931e6d1e2197103139249d5698e4500f73a39e901acc'),
}
PROVIDERS = {
    'cloudflare': ('Cloudflare', ('CLOUDFLARE_DNS_API_TOKEN',)),
    'alidns': ('阿里云 DNS', ('ALICLOUD_ACCESS_KEY', 'ALICLOUD_SECRET_KEY')),
    'tencentcloud': ('腾讯云 DNSPod', ('TENCENTCLOUD_SECRET_ID', 'TENCENTCLOUD_SECRET_KEY')),
    'huaweicloud': ('华为云 DNS', ('HUAWEICLOUD_ACCESS_KEY_ID', 'HUAWEICLOUD_SECRET_ACCESS_KEY', 'HUAWEICLOUD_REGION')),
}
METHODS = {'http': 'HTTP-01 · TCP 80', 'tls': 'TLS-ALPN-01 · TCP 443', 'files': '自备证书 · 同步源文件',
           **{name: 'DNS-01 · ' + entry[0] for name, entry in PROVIDERS.items()}}


class CertificateError(Exception):
    pass


def secure_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    if (path.resolve() != path or path.stat().st_uid != 0 or
            stat.S_IMODE(path.stat().st_mode) != 0o700):
        raise CertificateError(f'请检查私有目录 {path}，必须为 root 所有且权限为 0700。')
    return path


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def client():
    arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}[platform.machine()]
    archive_hash, exe_hash = DIGESTS[arch]
    binary = secure_dir(STATE) / ('lego-' + VERSION)
    if not os.path.lexists(binary):
        url = f'https://github.com/go-acme/lego/releases/download/v{VERSION}/lego_v{VERSION}_linux_{arch}.tar.gz'
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            archive, candidate = Path(tmp) / 'release.tar.gz', Path(tmp) / 'lego'
            subprocess.run(['curl', '-q', '-fsSL', '--proto', '=https', '--retry', '2', '--connect-timeout', '15',
                            '--max-time', '300', '--max-filesize', '40000000', url, '-o', archive], check=True)
            if digest(archive) != archive_hash:
                raise CertificateError('ACME 客户端下载校验失败。')
            with tarfile.open(archive, 'r:gz') as tar:
                entry = tar.getmember('lego')
                if not entry.isfile() or entry.size > 128 * 1024 ** 2:
                    raise CertificateError('ACME 客户端包格式异常。')
                with tar.extractfile(entry) as source, candidate.open('xb') as output:
                    shutil.copyfileobj(source, output)
            candidate.chmod(0o700)
            os.link(candidate, binary)
    if (binary.resolve() != binary or not binary.is_file() or binary.stat().st_uid != 0
            or binary.stat().st_mode & 0o077 or digest(binary) != exe_hash):
        raise CertificateError('ACME 客户端文件或权限校验失败，未执行。')
    return binary


def profile_path(address):
    return STATE / (direct.endpoint(address).split(':')[0] + '.json')


def read_profile(address):
    path = profile_path(address)
    if not os.path.lexists(path):
        return None
    secure_dir(STATE)
    if (path.resolve() != path or not path.is_file() or path.stat().st_uid != 0 or path.stat().st_mode & 0o077):
        raise CertificateError('证书设置必须是 root 私有文件。')
    try:
        profile = json.loads(path.read_bytes())
        if not isinstance(profile, dict) or profile.get('method') not in METHODS:
            raise ValueError
        if type(profile.get('enabled')) is not bool or type(profile.get('notify', False)) is not bool:
            raise ValueError
        for field in ('failures', 'next', 'checked', 'warned', 'expired_since'):
            if type(profile.get(field, 0)) is not int or profile.get(field, 0) < 0:
                raise ValueError
        if profile['method'] == 'files':
            if not all(isinstance(profile.get(f), str) and Path(profile[f]).is_absolute() for f in ('cert', 'key')):
                raise ValueError
        else:
            keys = PROVIDERS.get(profile['method'], ('', ()))[1]
            creds = profile.get('credentials')
            if (not isinstance(profile.get('email'), str) or '@' not in profile['email'] or
                    not isinstance(creds, dict) or set(creds) != set(keys) or
                    not all(isinstance(value, str) and value and value.isprintable() for value in creds.values())):
                raise ValueError
        return profile
    except (ValueError, TypeError):
        raise CertificateError('无法识别证书设置，未执行续期。') from None


def save_profile(address, profile):
    secure_dir(STATE)
    atomic_write(profile_path(address), json.dumps(profile).encode())


def system(*args, check=True):
    return subprocess.run(['systemctl', *args], capture_output=True, check=check, timeout=45).returncode == 0


def install_timer():
    # Refuse third-party units, drop-ins and modified copies before enabling either unit.
    missing = []
    for name in (SERVICE, TIMER):
        path = UNITS / name
        if os.path.lexists(path):
            if (path.resolve() != path or not path.is_file() or path.stat().st_uid != 0
                    or path.stat().st_mode & 0o022 or path.read_bytes() != (HERE / name).read_bytes()):
                raise CertificateError(f'{path} 与本项目不同，未覆盖。')
        else:
            if system('cat', name, check=False):
                raise CertificateError(f'已有同名服务 {name}，未覆盖。')
            missing.append(path)
    for path in missing:
        with tempfile.NamedTemporaryFile(dir=UNITS) as tmp:
            tmp.write((HERE / path.name).read_bytes())
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.link(tmp.name, path)
    system('daemon-reload')
    for name in (SERVICE, TIMER):
        info = subprocess.check_output(['systemctl', 'show', '-p', 'FragmentPath,DropInPaths', name], text=True)
        fields = dict(line.split('=', 1) for line in info.splitlines() if '=' in line)
        if fields.get('FragmentPath') != str(UNITS / name) or fields.get('DropInPaths') != '':
            raise CertificateError('定时任务配置有覆盖项，请核对后再启用。')
    system('enable', '--now', TIMER)
    system('is-active', '--quiet', TIMER)


def prompt_profile(address, prompt, consent, occupied):
    host = direct.endpoint(address).split(':')[0]
    if host[-1].isdigit():
        raise CertificateError('自动申请需要公网域名。IP 直连请选择包含该 IP 的自备证书或自签证书。')
    print('请选择验证方式。网页继续使用自选端口，验证时不会停止其他网站。')
    print('  1  HTTP-01，需要公网 TCP 80 可达且空闲\n  2  TLS-ALPN-01，需要公网 TCP 443 可达且空闲')
    print('  3  DNS-01，无需占用 80 或 443，需要 DNS 服务商的 API 权限\n  0  取消')
    default = '1' if 80 not in occupied else '2' if 443 not in occupied else '3'
    while True:
        choice = prompt(f'验证方式 [推荐 {default}]  ') or default
        if choice == '0':
            return None
        port = {'1': 80, '2': 443}.get(choice)
        if choice == '3' or (port and port not in occupied):
            break
        print('此选项不可用。端口已占用时可以选择 3。')
    method = {'1': 'http', '2': 'tls'}.get(choice)
    if not method:
        names = list(PROVIDERS)
        print('  '.join(f'{n} {PROVIDERS[p][0]}' for n, p in enumerate(names, 1)))
        value = prompt('请选择 DNS 服务商，0 取消  ')
        if value == '0':
            return None
        if value not in ('1', '2', '3', '4'):
            raise CertificateError('请选择列表中的 DNS 服务商。')
        method = names[int(value) - 1]
    print(f'将用 lego 为 {host} 向 Let’s Encrypt 申请公开证书，域名会出现在公开证书日志中。')
    email = consent(None, False)
    credentials = {}
    if method in PROVIDERS:
        if not sys.stdin.isatty():
            raise CertificateError('请在交互终端输入 DNS 凭据。')
        print('请使用仅限对应域名的 DNS 权限。输入隐藏，仅存入 root 私有配置，用于续期。')
        print('Cloudflare 需要 Zone Read 和 DNS Edit。腾讯云请用 SecretId 和 SecretKey。')
        for name in PROVIDERS[method][1]:
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                try:
                    value = getpass.getpass(name + '  ').strip()
                except getpass.GetPassWarning:
                    raise CertificateError('终端无法隐藏输入，已取消。') from None
            if not value or len(value) > 4096 or not value.isprintable() or any(c.isspace() for c in value):
                raise CertificateError('DNS 配置不能为空或含空白字符。')
            credentials[name] = value
    return {'method': method, 'email': email, 'credentials': credentials, 'enabled': True}


def file_profile(address, prompt):
    host = direct.endpoint(address).split(':')[0]
    live = Path('/etc/letsencrypt/live') / host
    print('请输入证书链和无口令私钥的绝对路径。更新源文件后将自动检查并热加载。')
    print('仅使用 root 管理的文件。不要将私钥内容粘贴到终端。')
    result = {'method': 'files', 'enabled': True}
    for field, name in (('cert', 'fullchain.pem'), ('key', 'privkey.pem')):
        default = live / name
        hint = f' [回车使用 {default}]' if default.is_file() else ''
        value = prompt(f'{name} 路径{hint}，0 取消  ')
        if value == '0':
            return None
        if not value and hint:
            value = str(default)
        if not Path(value).is_absolute():
            raise CertificateError('请填写绝对路径。')
        result[field] = value
    return result


def protected_source(value):
    path = Path(value)
    resolved = path.resolve(strict=True)
    managed = (direct.TLS_ROOT, STATE.parent, Path('/opt/xd-invite'),
               Path('/var/lib/xd-invite'), Path('/var/cache/xd-invite'))
    if (not path.is_absolute() or not resolved.is_file() or
            any(p.is_relative_to(folder) for p in (path, resolved) for folder in managed)):
        raise CertificateError('请选择本项目安装、配置及数据目录以外的源文件。')
    # Accept Certbot live symlinks, but only through root-controlled parents.
    for entry in (path, *path.parents, resolved, *resolved.parents):
        attrs = entry.lstat()
        if attrs.st_uid != 0 or (not stat.S_ISLNK(attrs.st_mode) and attrs.st_mode & 0o022):
            raise CertificateError('证书源文件与目录必须由 root 管理，其他用户不可写。')
    return resolved


def obtain(address, profile, *, force=False):
    method = profile['method']
    host = direct.endpoint(address).split(':')[0]
    if method == 'files':
        if force:
            raise CertificateError('自备证书由原签发工具续期。请选 3 同步文件，或选 1 改为自动申请。')
        return protected_source(profile['cert']), protected_source(profile['key'])
    if method not in METHODS or host[-1].isdigit():
        raise CertificateError('无法用所选验证方式申请此地址。')
    binary = client()
    folder = secure_dir(STATE / host)
    cert = folder / 'certificates' / (host + '.crt')
    key = cert.with_suffix('.key')
    args = [binary, '--server', SERVER, '--path', folder, '--domains', host, '--accept-tos']
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': str(folder), 'LANG': 'C.UTF-8',
           'LEGO_EMAIL': profile['email']}
    if method in PROVIDERS:
        args.extend(['--dns', method])
        for name in PROVIDERS[method][1]:
            env[name] = profile['credentials'][name]
    else:
        args.append('--' + method)
    if cert.exists() and key.exists():
        # Our timer already adds jitter. Let the client consult ARI first and
        # base the fallback window on the actual certificate lifetime.
        args.extend(['renew', '--no-random-sleep'])
        args.extend(['--days', '9999'] if force else ['--dynamic'])
    else:
        args.append('run')
    # Provider diagnostics may include sensitive query strings. Never relay
    # stdout/stderr or put DNS credentials into argv, site.env or the journal.
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, env=env,
                            timeout=900, cwd=folder, check=False)
    if result.returncode or not cert.is_file() or not key.is_file():
        reason = '请检查域名解析和验证端口，或 DNS API 权限。'
        if b'ratelimited' in result.stderr.lower():
            reason = '已触发签发频率限制，请稍后重试。'
        elif b'address already in use' in result.stderr.lower():
            reason = '验证端口已被占用，请改用 DNS 验证或已有反代。'
        elif b'timeout' in result.stderr.lower():
            reason = '请求超时，请检查网络、域名解析和验证条件。'
        raise CertificateError(f'{METHODS[method]} 申请或续期失败。{reason}')
    return cert, key


def wait_for_tls(address):
    for _ in range(12):
        try:
            direct.check_https(address)
            return
        except (direct.DirectError, OSError, ValueError, http.client.HTTPException):
            time.sleep(0.5)
    raise CertificateError('HTTPS 证书、登录页或访问保护检查未通过。')


@contextmanager
def provision(address, profile, *, live=False, force=False):
    """Commit settings only if the new certificate and route both work."""
    prior = read_profile(address)
    # Switching a validation method or replacing DNS credentials must not
    # silently succeed by reusing an unexpired cached certificate.
    changed_settings = bool(prior and profile['method'] != 'files' and any(
        prior.get(key) != profile.get(key) for key in ('method', 'credentials', 'email')))
    cert, key = obtain(address, profile, force=force or changed_settings)
    path = profile_path(address)
    try:
        with direct.replace_pair(address, cert, key, public=profile['method'] != 'files') as changed:
            if live:
                wait_for_tls(address)
            install_timer()
            save_profile(address, {'notify': bool(prior and prior.get('notify')), **profile,
                                   'failures': 0, 'next': 0, 'checked': int(time.time())})
            yield changed
    except BaseException:
        if prior is not None:
            save_profile(address, prior)
        else:
            path.unlink(missing_ok=True)
        if live and direct.certificate(address).is_file():
            try:
                wait_for_tls(address)
            except CertificateError:
                print('旧证书文件已保留，监听未通过检查。请用 x cert 和 x check 核对状态。')
        raise


def alert(profile, reason):
    print('证书提醒  ' + reason, flush=True)
    if profile.get('notify') and shutil.which('wall'):
        try:
            subprocess.run(['wall', '-n'], input='x-download HTTPS 证书提醒  ' + reason + ' 请运行 x cert。\n',
                           text=True, capture_output=True, timeout=10, check=True)
        except (OSError, subprocess.SubprocessError):
            print('本机终端提醒发送失败，请查看维护日志。')


def maintain(address, *, scheduled=False, force=False):
    profile = read_profile(address)
    if not profile or (scheduled and not profile.get('enabled')):
        if not scheduled:
            raise CertificateError('尚未配置自动申请或源文件同步，请先选择证书来源。')
        return
    now = int(time.time())
    # The timer already runs hourly with jitter. Do not skip every second
    # file sync if the next invocation happens just under one hour later.
    interval = 0 if profile['method'] == 'files' else 12 * 3600
    # A certificate may expire during a previous retry delay or while the
    # machine was off. Retry on first detection, then honour backoff again.
    prior_days = None
    try:
        _, prior_days = direct.details(direct.certificate(address))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    expired = prior_days is not None and prior_days <= 0
    first_expiry = expired and not profile.get('expired_since')
    if scheduled and not first_expiry and now < profile.get('next', 0) <= now + 12 * 3600:
        return
    if first_expiry:
        profile['expired_since'] = now
        alert(profile, '当前证书已过期，正在尝试更新。')
    live = system('is-active', '--quiet', 'xd-invite.service', check=False)
    try:
        cert, key = obtain(address, profile, force=force)
        with direct.replace_pair(address, cert, key, public=profile['method'] != 'files') as changed:
            if live:
                wait_for_tls(address)
            _, days = direct.details(direct.certificate(address))
        profile.pop('expired_since', None)
        profile.update(checked=now, failures=0, next=now + interval)
        if days <= 14 and now - profile.get('warned', 0) >= 86400:
            alert(profile, f'证书剩余 {days} 天，请检查续期或更新源文件。')
            profile['warned'] = now
        save_profile(address, profile)
        print(('新证书已热加载。' if live else '证书已更新，下次启动生效。') if changed else '检查通过，证书未变化。')
    except (OSError, ValueError, CertificateError, direct.DirectError, subprocess.SubprocessError) as exc:
        failures = profile.get('failures', 0) + 1
        delay = min(12, 2 ** min(failures - 1, 4))
        profile.update(failures=failures, next=now + delay * 3600)
        if not expired and prior_days is not None and prior_days <= 14 and now - profile.get('warned', 0) >= 86400:
            alert(profile, f'更新失败，原证书仅剩 {prior_days} 天，请尽快检查。')
            profile['warned'] = now
        save_profile(address, profile)
        if live:
            try:
                wait_for_tls(address)
            except CertificateError:
                print('旧证书文件保留，HTTPS 检查未通过，请立即核对。')
        if failures >= 2 and not first_expiry:
            alert(profile, f'连续 {failures} 次更新失败，已保留原证书。')
        raise CertificateError(f'证书维护失败，保留原证书。{exc} 下次自动重试间隔约 {delay} 小时。') from None


def status(address):
    profile = read_profile(address)
    if not profile:
        print('证书由管理员自行维护。可在这里改为自动申请或同步已有证书。')
        return
    active = (profile.get('enabled') and system('is-enabled', '--quiet', TIMER, check=False)
              and system('is-active', '--quiet', TIMER, check=False))
    print(f"验证方式  {METHODS[profile['method']]}    自动维护  {'已开启' if active else '未开启'}")
    print('本机终端告警  ' + ('已开启' if profile.get('notify') else '未开启') + '    日志  journalctl -u ' + SERVICE)
    if profile.get('checked'):
        print('上次检查通过  ' + time.strftime('%F %T', time.localtime(profile['checked'])))
    if profile.get('failures'):
        print(f"⚠ 连续失败 {profile['failures']} 次，请查看续期日志。")
