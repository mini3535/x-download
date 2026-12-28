"""Validate and provision the optional HTTPS port. Never modify the host web server."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile


TLS_ROOT = Path('/etc/xd-invite-tls')
DEFAULT_PORT = 8443
# Browsers block these TCP ports for HTTP(S), even when no program is listening.
BLOCKED = {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
           6665, 6666, 6667, 6668, 6669, 6697, 10080}


class DirectError(Exception):
    pass


def host_name(value):
    host = value.strip().lower()
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        if (len(host) <= 253 and not host.endswith('.localhost') and
                re.fullmatch(r'([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', host)):
            return host
    else:
        if not (address.is_loopback or address.is_multicast or address.is_reserved
                or address.is_link_local or host.startswith('0.')):
            return str(address)
    raise DirectError('请输入服务器 IPv4 或完整域名，不含协议、端口和路径。')


def port_number(value):
    if not re.fullmatch(r'[1-9][0-9]{3,4}', value) or not 1024 <= int(value) <= 65535:
        raise DirectError('请输入 1024 到 65535 之间的整数端口。')
    port = int(value)
    if port == 18113:
        raise DirectError('18113 是本机服务端口，请另选端口。')
    if port in BLOCKED:
        raise DirectError(f'浏览器可能禁止访问 {port}，请另选端口。')
    return port


def endpoint(value):
    host, sep, port = value.partition(':')
    if not sep:
        raise DirectError('请提供 IPv4 或域名和端口，例如 video.example.com:8443。')
    return f'{host_name(host)}:{port_number(port)}'


def check_port(port, origin=None):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('0.0.0.0', port))
        except OSError as exc:
            # Reuse our own listener when changing hostnames. A stale setting
            # alone isn't sufficient if another service took the port at boot.
            if origin and origin.startswith('https://') and origin.endswith(f':{port}'):
                try:
                    check_https(origin.removeprefix('https://'))
                    return
                except (DirectError, OSError, ValueError, http.client.HTTPException):
                    pass
            raise DirectError(f'TCP {port} 已被占用或不可用，请另选端口。') from exc


def certificate(address):
    return TLS_ROOT / endpoint(address).split(':')[0] / 'fullchain.pem'


def generate_pair(directory, host):
    kind = 'IP' if host[-1].isdigit() else 'DNS'
    result = subprocess.run([
        'openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
        '-nodes', '-days', '365', '-subj', '/CN=x-download', '-addext', f'subjectAltName={kind}:{host}',
        '-addext', 'basicConstraints=critical,CA:FALSE', '-addext', 'extendedKeyUsage=serverAuth',
        '-keyout', 'privkey.pem', '-out', 'fullchain.pem',
    ], cwd=directory, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if result.returncode:
        raise DirectError('生成自签证书失败，请检查 OpenSSL 和磁盘空间。')


def prepare_certificate(address):
    import grp
    cert = certificate(address)
    folder = cert.parent
    group = grp.getgrnam('xd-invite').gr_gid

    def trusted(path, mode):
        attrs = path.lstat()
        return (path.resolve() == path and attrs.st_uid == 0 and attrs.st_gid == group
                and stat.S_IMODE(attrs.st_mode) == mode)

    if not os.path.lexists(TLS_ROOT):
        TLS_ROOT.mkdir(mode=0o700)
        os.chown(TLS_ROOT, 0, group)
        TLS_ROOT.chmod(0o750)
    if not TLS_ROOT.is_dir() or not trusted(TLS_ROOT, 0o750):
        raise DirectError(f'请核对 {TLS_ROOT} 的属主、组和权限，应为 root:xd-invite 0750。')
    if not os.path.lexists(folder):
        # Generate in a private directory. Never replace an existing certificate or key.
        with tempfile.TemporaryDirectory(dir=TLS_ROOT) as tmp:
            stage = Path(tmp) / 'pair'
            stage.mkdir(mode=0o700)
            generate_pair(stage, folder.name)
            for path in (stage / 'privkey.pem', stage / 'fullchain.pem'):
                os.chown(path, 0, group)
                path.chmod(0o640)
            os.chown(stage, 0, group)
            stage.chmod(0o750)
            stage.rename(folder)
    key = folder / 'privkey.pem'
    if (not folder.is_dir() or not trusted(folder, 0o750) or
            not all(p.is_file() and trusted(p, 0o640) for p in (cert, key))):
        raise DirectError(f'请检查 {folder}，目录应为 root:xd-invite 0750，证书和私钥应为 root:xd-invite 0640。')
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key, password='')
    except (OSError, ValueError) as exc:
        raise DirectError(f'无法加载 {folder} 中的证书和私钥，请检查文件是否完整且匹配。') from exc
    # Check the leaf as a local trust anchor, including expiry and SAN, before
    # restarting a working site. The external browser still decides its trust.
    flag = '-verify_ip' if folder.name[-1].isdigit() else '-verify_hostname'
    result = subprocess.run(['openssl', 'verify', '-partial_chain', '-trusted', cert,
                             '-purpose', 'sslserver', flag, folder.name, cert],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    if result.returncode:
        raise DirectError(f'请检查 {cert} 的域名或 IP、有效期和服务器时间。未替换证书。')


def leaf(address):
    pem = certificate(address).read_text(encoding='ascii')
    end = '-----END CERTIFICATE-----'
    return ssl.PEM_cert_to_DER_cert(pem.split(end, 1)[0] + end)


def describe(address):
    digest = hashlib.sha256(leaf(address)).digest().hex(':').upper()
    print(f'HTTPS 证书 SHA-256 指纹  {digest}', flush=True)
    print('使用自签证书时，请先打开普通登录页核对指纹。无法核对或不一致时请勿使用设密链接或输入密码。', flush=True)
    print(f'请在云安全组和防火墙允许所需来源访问 TCP {address.split(":")[1]}，无需开放 18113。', flush=True)


def check_https(address):
    """Check locally with the configured hostname, even behind NAT or before DNS changes."""
    host, port = endpoint(address).split(':')
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.load_verify_locations(cafile=str(certificate(address)))
    with socket.create_connection(('127.0.0.1', int(port)), timeout=3) as raw, \
            ctx.wrap_socket(raw, server_hostname=host) as tls:
        if tls.getpeercert(binary_form=True) != leaf(address):
            raise DirectError('自定义端口返回的证书与本站不一致。')
        client = http.client.HTTPSConnection(host, int(port), context=ctx, timeout=3)
        client.sock = tls
        for path, code in (('/login', 200), ('/api/me', 401), ('/readyz', 404)):
            if client.sock is not tls:
                raise DirectError('自定义端口检查连接已关闭。')
            client.request('GET', path, headers={'Host': address})
            with client.getresponse() as response:
                if response.status != code or len(response.read(65537)) > 65536:
                    raise DirectError(f'自定义端口未通过 {path} 检查。')
                if path == '/login':
                    marker = response.getheader('X-XD-Instance', '')
        local = http.client.HTTPConnection('127.0.0.1', 18113, timeout=3)
        try:
            local.request('GET', '/login', headers={'Host': address})
            with local.getresponse() as response:
                if (response.status != 200 or not re.fullmatch('[0-9a-f]{32}', marker)
                        or response.getheader('X-XD-Instance') != marker):
                    raise DirectError('自定义端口未连接到本机 x-download。')
        finally:
            local.close()


if __name__ == '__main__':
    try:
        action, value = sys.argv[1:]
        if endpoint(value) != value:
            raise DirectError('请检查域名和端口格式。')
        if action == 'check':
            check_https(value)
        elif action == 'info':
            describe(value)
        elif action != 'validate':
            sys.exit(2)
    except (DirectError, OSError, ValueError, http.client.HTTPException) as exc:
        sys.exit(f'自定义 HTTPS 检查未通过。{exc}')
