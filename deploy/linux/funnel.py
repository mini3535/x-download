"""Optional, isolated Tailscale Funnel for the Linux installer. Never use the host's tailnet."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

VERSION = '1.106.6'
DIGESTS = {
    'amd64': 'c5913f5e0ffe507759df6bdc318c6668b808dd798dd48ccdb085403c3b702eb7',
    'arm64': '76acc25127c51ea02241030e996e986144d8b9e1097140bba84bd37853ed0c28',
}
HOME = Path('/opt/xd-funnel')
BIN = HOME / VERSION
UNIT = Path('/etc/systemd/system/xd-funnel.service')
SOCKET = '/run/xd-funnel/tailscaled.sock'
TARGET = 'http://127.0.0.1:18113'
SERVICE = f'''[Unit]
Description=x-download HTTPS via Tailscale Funnel
After=network-online.target
Wants=network-online.target

[Service]
DynamicUser=yes
User=xd-funnel
StateDirectory=xd-funnel
StateDirectoryMode=0700
RuntimeDirectory=xd-funnel
RuntimeDirectoryMode=0700
ExecStart={BIN}/tailscaled --tun=userspace-networking --socket={SOCKET} --statedir=/var/lib/xd-funnel --state=/var/lib/xd-funnel/tailscaled.state --port=0
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
'''


class FunnelError(Exception):
    pass


def command(*args, capture=False, check=True, timeout=60):
    return subprocess.run([str(a) for a in args], check=check, text=True, capture_output=capture, timeout=timeout)


def owned():
    return (UNIT.is_file() and UNIT.resolve() == UNIT and UNIT.stat().st_uid == 0
            and not UNIT.stat().st_mode & 0o022 and UNIT.read_text() == SERVICE)


def running():
    return owned() and command('systemctl', 'is-active', '--quiet', UNIT.name, check=False).returncode == 0


def extract(archive, destination, arch):
    with archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != DIGESTS[arch]:
            raise FunnelError('Tailscale 下载校验失败，未运行下载文件。')
    with tarfile.open(archive, 'r:gz') as tar:
        for name in ('tailscaled', 'tailscale'):
            entry = tar.getmember(f'tailscale_{VERSION}_{arch}/{name}')
            if not entry.isfile():
                raise FunnelError('Tailscale 安装包格式异常。')
            with tar.extractfile(entry) as src, (destination / name).open('xb') as dst:
                shutil.copyfileobj(src, dst)
            (destination / name).chmod(0o755)


def install():
    # A separate socket and userspace network prevent changes to an existing
    # tailscaled, its DNS, its routes or its Serve/Funnel configuration.
    if os.path.lexists(UNIT) and not owned():
        raise FunnelError(f'{UNIT} 已存在且内容不同，未覆盖。')
    if not owned():
        if (command('systemctl', 'cat', UNIT.name, capture=True, check=False).returncode == 0
                or command('getent', 'passwd', 'xd-funnel', capture=True, check=False).returncode == 0
                or os.path.lexists('/var/lib/xd-funnel')):
            raise FunnelError('已有同名服务、用户或状态目录，未修改。')
    if not os.path.lexists(HOME):
        HOME.mkdir(mode=0o755)
    for path in (HOME, BIN):
        if os.path.lexists(path) and (not path.is_dir() or path.resolve() != path or
                                      path.stat().st_uid != 0 or path.stat().st_mode & 0o022):
            raise FunnelError(f'请检查目录 {path} 的属主和权限。')
    if not BIN.exists():
        arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}[platform.machine()]
        print('正在下载并校验独立的 Tailscale 组件…', flush=True)
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            archive = Path(tmp) / 'tailscale.tgz'
            command('curl', '-q', '-fsSL', '--proto', '=https', '--retry', '2', '--connect-timeout', '15',
                    '--max-time', '180', f'https://pkgs.tailscale.com/stable/tailscale_{VERSION}_{arch}.tgz',
                    '-o', archive, timeout=560)
            stage = Path(tmp) / 'bin'
            stage.mkdir(mode=0o755)
            extract(archive, stage, arch)
            stage.rename(BIN)
    for path in (BIN / 'tailscale', BIN / 'tailscaled'):
        if (not path.is_file() or path.resolve() != path or path.stat().st_uid != 0
                or path.stat().st_mode & 0o022 or not os.access(path, os.X_OK)):
            raise FunnelError(f'请检查 {path} 的属主和权限。')
    if not owned():
        with tempfile.NamedTemporaryFile(dir=UNIT.parent, mode='w') as f:
            f.write(SERVICE)
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.link(f.name, UNIT)
    command('systemctl', 'daemon-reload')


def cli(*args, **kwargs):
    return command(BIN / 'tailscale', '--socket=' + SOCKET, *args, **kwargs)


def status(*args):
    result = cli(*args, 'status', '--json', capture=True, check=False, timeout=10)
    try:
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def active_domain():
    info = status()
    domain = (info.get('Self') or {}).get('DNSName', '').lower().rstrip('.')
    if info.get('BackendState') != 'Running' or not re.fullmatch(r'[a-z0-9.-]+\.ts\.net', domain):
        raise FunnelError('未取得 Tailscale 设备域名。请完成设备授权并启用 MagicDNS 和 HTTPS。')
    return domain


def start():
    install()
    command('systemctl', 'start', UNIT.name)
    for _ in range(40):
        if status().get('BackendState') not in (None, 'Starting', 'NoState'):
            break
        time.sleep(0.5)
    else:
        raise FunnelError('独立的 Tailscale 服务未就绪。请检查 journalctl -u xd-funnel。')
    print('若提示登录，请在电脑浏览器打开授权链接，使用自己的 Tailscale 账号批准设备。', flush=True)
    cli('up', '--hostname=x-download', '--accept-dns=false', '--accept-routes=false', '--timeout=5m', timeout=320)
    domain = active_domain()
    print('如提示开启 HTTPS 或 Funnel，请按链接完成授权。正在等待公网入口…', flush=True)
    cli('funnel', '--bg', '--yes', '--https=443', TARGET, timeout=320)
    if (status('funnel').get('AllowFunnel') or {}).get(domain + ':443') is not True:
        raise FunnelError('未确认 Funnel 公网授权，请检查账号权限和设备策略。')
    return domain


def persist():
    if not owned():
        raise FunnelError('独立的 Tailscale 服务配置已变更，未设置开机启动。')
    command('systemctl', 'enable', UNIT.name)


def stop():
    if owned():
        # Only this app's userspace daemon. Keep its private state for the next login.
        command('systemctl', 'disable', '--now', UNIT.name)
