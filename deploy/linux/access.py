"""Small, read-only network checks and reverse proxy examples for the installer."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import socket
import subprocess

if __package__:
    from . import direct
else:
    import direct


def backend_port(value):
    if not re.fullmatch(r'[1-9][0-9]{3,4}', value) or not 1024 <= int(value) <= 65535 or int(value) in direct.BLOCKED:
        raise direct.DirectError('请使用 1024–65535 之间浏览器允许的端口。')
    return int(value)


def available(port, host='0.0.0.0'):
    try:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


def suggest(start, *, loopback=False):
    for port in range(start, min(65536, start + 100)):
        if port in direct.BLOCKED or (not loopback and port == direct.LOCAL_PORT):
            continue
        if available(port, '127.0.0.1' if loopback else '0.0.0.0'):
            return port
    return None


def environment(busy, installed):
    programs = []
    for name in ('nginx', 'caddy', 'apache2'):
        if shutil.which(name):
            programs.append(name)
    if Path('/www/server/panel').is_dir():
        programs.append('宝塔')
    if programs:
        print('  已安装  ' + '、'.join(programs))
    active_proxy = False
    if shutil.which('ss'):
        try:
            listeners = subprocess.run(['ss', '-H', '-ltnp', 'sport = :80 or sport = :443'],
                                       capture_output=True, text=True, errors='replace', check=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            # The port probes still work without process metadata (e.g. a restricted host).
            listeners = ''
        for line in listeners.splitlines():
            owner = re.search(r'users:\(\("([A-Za-z0-9_.-]{1,40})"', line)
            fields = line.split()
            if owner and len(fields) >= 4 and fields[3].rsplit(':', 1)[-1] in ('80', '443'):
                active_proxy |= owner[1] in ('nginx', 'caddy', 'apache2', 'openresty', 'httpd')
                print(f'  TCP {fields[3].rsplit(":", 1)[-1]}  由 {owner[1]} 监听')
    ports = [f'{port} ' + ('占用' if port in busy else '空闲') for port in (80, 443)]
    ports.append(f'{direct.LOCAL_PORT} ' + ('本站回环' if installed else '本机可用'))
    for port in (8443, 18443):
        ports.append(f'{port} ' + ('空闲' if port != direct.LOCAL_PORT and available(port) else '占用'))
    print('  ' + '  ·  '.join(ports))
    if active_proxy:
        return '已有网站可选 1 复用反代。希望直连请选择 5。'
    if len(busy) == 2:
        return '选 5 自定义端口。可用 DNS 验证自动续期，也可导入证书。'
    if busy:
        return '选 5 自定义端口。可以用空闲的 ' + ('443' if 80 in busy else '80') + ' 验证域名。'
    return '有域名选 3 自动 HTTPS。只想用 IP 或自选端口可选 5。'


def proxy_address(value):
    value = value.strip().lower().removeprefix('https://').removesuffix('/')
    host, sep, number = value.partition(':')
    if not re.fullmatch(r'([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', host) or len(host) > 253:
        raise direct.DirectError('请输入反代的完整域名，可带 HTTPS 端口，不含路径。')
    if not sep or number == '443':
        return host
    return f'{host}:{backend_port(number)}'


def proxy_guide(address, local):
    address = proxy_address(address)
    host, _, port = address.partition(':')
    port = port or '443'
    nginx = (Path(__file__).resolve().parent / 'site.conf.in').read_text()
    nginx = nginx.replace('__DOMAIN__', host).replace('listen 443 ssl;', f'listen {port} ssl;')
    nginx = nginx.replace('http://127.0.0.1:18113', local).replace('Host $host;', 'Host $http_host;')
    return f'''对外访问  https://{address}/login
反代目标  {local}    对外端口  TCP {port}

宝塔  网站 → 添加独立子域名 → 设置 SSL → 反向代理
      根路径 / 转到 {local}，保留完整 Host（含非标准端口），关闭缓存。
      禁止外部访问 /readyz。证书签发和续期由现有反代负责。

Nginx  请按实际情况填写证书路径。已有站点只合并需要的 location。
{nginx}
Caddy  放到已有 Caddyfile 中，确保公网验证端口或 DNS 验证已配置。
https://{address} {{
    respond /readyz 404
    reverse_proxy {local} {{
        header_up X-Real-IP {{remote_host}}
    }}
}}

容器反代的 127.0.0.1 指向容器自身。Linux 上使用主机网络的反代可复用该目标。
此处仅生成配置示例，不写入或重载现有站点。配置后用 x access 选 1 检查并切换。'''
