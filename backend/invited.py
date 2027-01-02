"""Entry point used exclusively by the Linux service. Always require sign-in."""
import os
import sys
import ipaddress
import socket

os.environ['XDOWNLOAD_INVITE_MODE'] = '1'
os.environ.setdefault('XDOWNLOAD_WECHAT_PUBLIC', '0')

# Only operator-configured self-hosted components may use non-public sockets.
# This does not relax public platform/media URL validation in the API.
_component_addresses = set()
for _component_host in filter(None, (h.strip() for h in os.getenv('XDOWNLOAD_OBS_HOSTS', '').split(','))):
    try:
        _component_addresses.update(r[4][0] for r in socket.getaddrinfo(_component_host, None, type=socket.SOCK_STREAM))
    except OSError:
        pass
_hls_address = os.getenv('XDOWNLOAD_HLS_ADDRESS', '127.0.0.1:18888')
try:
    _hls_host, _hls_port_text = _hls_address.rsplit(':', 1)
    _hls_port = int(_hls_port_text)
except ValueError:
    _hls_host, _hls_port = '127.0.0.1', 18888


def outbound_only(event, args):
    # Defense in depth for Python clients and extractors. OS egress policy is also advised.
    if event != 'socket.connect':
        return
    sock, address = args
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return
    host, port = address[:2]
    if (host == _hls_host and port == _hls_port and host in ('127.0.0.1', '::1')) or host in _component_addresses:
        return
    if port not in (80,443):
        raise PermissionError('站点仅允许 HTTP 和 HTTPS 的标准端口。')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise PermissionError('出站地址必须先解析。') from None
    ip = getattr(ip,'ipv4_mapped',None) or ip
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise PermissionError('站点仅允许访问公网媒体地址。')


sys.addaudithook(outbound_only)
from backend.invite_app import create_app
app = create_app()
