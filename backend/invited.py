"""Entry point used exclusively by the Linux service. Always require sign-in."""
import os
import sys
import ipaddress
import socket

os.environ['XDOWNLOAD_INVITE_MODE'] = '1'
os.environ.setdefault('XDOWNLOAD_WECHAT_PUBLIC', '0')


def outbound_only(event, args):
    # Defense in depth for Python clients and extractors. OS egress policy is also advised.
    if event != 'socket.connect':
        return
    sock, address = args
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return
    host, port = address[:2]
    if port not in (80,443):
        raise PermissionError('邀请版仅允许 HTTP 和 HTTPS 的标准端口。')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise PermissionError('出站地址必须先解析。') from None
    ip = getattr(ip,'ipv4_mapped',None) or ip
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise PermissionError('邀请版仅允许访问公网媒体地址。')


sys.addaudithook(outbound_only)
from backend.invite_app import create_app
app = create_app()
