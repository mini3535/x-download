"""Opt-in Linux network check. Only contact fixed public hosts, without HTTP requests."""
from __future__ import annotations

import ipaddress
import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor

from backend import __version__


HOSTS = (
    ("微信预览", "channels.weixin.qq.com"),
    ("微信视频", "finder.video.qq.com"),
    ("哔哩哔哩", "api.bilibili.com"),
    ("抖音", "www.douyin.com"),
    ("快手", "www.kuaishou.com"),
    ("YouTube", "www.youtube.com"),
)
FAKE_IP = ipaddress.ip_network("198.18.0.0/15")


def check_host(host: str, context: ssl.SSLContext) -> str:
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(ipaddress.ip_address(row[4][0]) for row in answers))
    except (OSError, ValueError):
        return "DNS 查询失败，请检查服务器域名解析。"
    if not addresses:
        return "DNS 没有返回地址。"
    for address in addresses:
        ip = getattr(address, "ipv4_mapped", None) or address
        if ip in FAKE_IP:
            return "DNS 返回了 198.18.0.0/15 保留地址，请检查代理的 Fake-IP 设置。"
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            return "DNS 返回了非公网地址，站点不会连接。"

    # Use the exact checked address, retaining the host for SNI and certificate checks.
    # Try both families if the server lacks working IPv6 or IPv4 connectivity.
    targets = {}
    for address in addresses:
        targets.setdefault(address.version, address)
    for address in targets.values():
        try:
            with socket.create_connection((str(address), 443), timeout=5) as sock:
                with context.wrap_socket(sock, server_hostname=host):
                    return ""
        except ssl.SSLCertVerificationError:
            return "证书校验失败，请检查系统时间和系统 CA 证书。"
        except OSError:
            continue
    return "HTTPS 连接失败，请检查服务器的出站网络。"


def diagnose(mode: str) -> int:
    print(f"x-download v{__version__}  仅检查 DNS 和 HTTPS 握手，不提交作品链接或登录信息。")
    rows = list(HOSTS)
    if mode in {"on", "ask"}:
        rows.insert(2, ("视频号备用 MTO", "v.mtotech.com"))
    context = ssl.create_default_context()
    failed = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [(name, host, pool.submit(check_host, host, context)) for name, host in rows]
        for name, host, job in jobs:
            error = job.result()
            if error:
                failed += 1
            print(f"{name}（{host}）  {error or '连接正常'}", flush=True)
    print(f"共检查 {len(rows)} 个域名，{failed} 个异常。连接正常时，平台仍可能要求登录或限制访问。")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(diagnose(sys.argv[1] if len(sys.argv) == 2 else "off"))
