#!/usr/bin/python3
"""Standalone cleanup for the fixed systemd layout. Never import code from the target."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import errno
import fcntl
import grp
import hashlib
import ipaddress
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile


NAME = 'xd-invite'
APP = Path('/opt/xd-invite')
CONF = Path('/etc/xd-invite')
DATA = Path('/var/lib/xd-invite')
CACHE = Path('/var/cache/xd-invite')
TLS = Path('/etc/xd-invite-tls')
UNIT = Path('/etc/systemd/system/xd-invite.service')
MAINTENANCE = {
    'xd-invite-cert.timer': 'b38cfd7340f50f2ce925433892fb9c08d8cedcd7788337f064c3a581c5ccffb2',
    'xd-invite-cert.service': '3734b3c051acd77e3473e9ce2a4fd84f2b4e43be69ab31e305058a86698da6ea',
}
LOCK = Path('/run/xd-invite-install.lock')
BIN = Path('/usr/local/bin')
SITE = Path('/etc/nginx/conf.d/xd-invite.conf')
HOOK = Path('/etc/letsencrypt/renewal-hooks/deploy/xd-invite')
ACME = Path('/var/www/xd-invite-acme')
FUNNEL = UNIT.with_name('xd-funnel.service')
FUNNEL_BIN = Path('/opt/xd-funnel/1.106.6')
FUNNEL_STATE = Path('/var/lib/xd-funnel')
PRIVATE_STATE = Path('/var/lib/private/xd-funnel')
FUNNEL_RUN = Path('/run/xd-funnel')

# Only recognize release artifacts. A matching name alone is never sufficient.
# Retain the exact previous distributions as well as this live-workspace build.
UNIT_HASH = {'11c00649fa99aa21b12a7d2e0850f1c77dd3f50a42a6a51a21a4d442c96e668c',
             '6ce494959812f92661485a22e90816236c5d231505067b6fb739e72a29ca97d0'}
ENTRY_HASH = {'7d0385facf530dfe76218891de1f62332727c8046aafd85efc36b77f8a2b0329',
              '88b1e5e3db2762bb217f2fda09f693abf36e204834b094e1d1a7982eaec65d91'}
FUNNEL_HASH = 'e61626695483fba5261a50c41725b927da17c0545fd1b1fe98def33218b91232'
# Normalize only the validated domain. Both IPv4 and dual-stack sites are supported.
SITE_HASHES = {
    # 4 MiB live-file upload chunks, IPv4 and dual-stack.
    '4f8281850508cf918c7bcb269f4fdc7ccec34e0ee5a589e5dbe8cc70a4874e91',
    '54ae46c1d26d544ca6b72ee0fb76c39e29bdc0fe3c4208bf15b18e37a1d24cb9',
    # v0.8.8 adds 2 MiB upload chunks, with request buffering off. Keep both older hashes below.
    '66c1f9eeaf801295efa726645379905289a8b07012d66c5d94cb0b32bce6fcd8',
    '2c81bf0c57bf499359ba1293cee3dc46cc245131f04eb5952487133ca18f260c',
    '025ce104c8cfcf3133326ce0a74d4c15d3118740b1188401a62014b80b6d419f',
    '31a24ff05d9677bbdbdc70f9688ce6f4372e101c7f60539af77d5bf5faebafd3',
}
HOOK_HASH = 'd47f629c847eb8f79ec7fa3fae3e9398b11d90e27a57081d627c6dedac79de06'
BACKUP = re.compile(r'xd-invite\.backup-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}')
exists = os.path.lexists  # Also detect dangling symlinks.


class CleanupError(Exception):
    pass


def run(*args):
    return subprocess.run(args, check=True, text=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, timeout=90).stdout.strip()


def prop(unit, key):
    return run('systemctl', 'show', unit.name, '-p', key, '--value')


def regular(path, *, directory=False, owner=0):
    if not exists(path) or path.resolve() != path:
        raise CleanupError(f'路径缺失或使用了符号链接，请核对 {path}')
    info = path.lstat()
    valid = stat.S_ISDIR if directory else stat.S_ISREG
    if not valid(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
        raise CleanupError(f'请核对 {path} 的类型、属主和写入权限。')
    return info.st_dev, info.st_ino


def contents(path):
    regular(path)
    if path.stat().st_size > 65536:
        raise CleanupError(f'文件与发布包不符，请核对 {path}')
    return path.read_bytes()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verify_unit(unit, expected):
    data = contents(unit)
    if unit == UNIT:
        number = f'--port {backend_port()} '.encode()
        if data.count(number) != 1:
            raise CleanupError('服务中的回环端口与配置不符，未清理。')
        data = data.replace(number, b'--port 18113 ')
    if (digest(data) not in (expected if isinstance(expected, set) else {expected}) or prop(unit, 'FragmentPath') != str(unit)
            or prop(unit, 'DropInPaths') or prop(unit, 'NeedDaemonReload') != 'no'):
        raise CleanupError(f'{unit} 与发布包或已加载的服务不一致，请先核对服务配置。')


def verify_account():
    try:
        user, group = pwd.getpwnam(NAME), grp.getgrnam(NAME)
    except KeyError:
        raise CleanupError('专用系统账号或组缺失，请检查原安装。') from None
    if (user.pw_uid == 0 or group.gr_gid == 0 or user.pw_gid != group.gr_gid
            or user.pw_dir != str(DATA) or user.pw_shell != '/usr/sbin/nologin' or group.gr_mem
            or any(p.pw_name != NAME and (p.pw_uid == user.pw_uid or p.pw_gid == user.pw_gid)
                   for p in pwd.getpwall())
            or any(g.gr_name != NAME and g.gr_gid == group.gr_gid for g in grp.getgrall())):
        raise CleanupError('xd-invite 的系统账号或组与安装记录不符，或正在与其他用户共用。')
    for kind in ('passwd', 'group'):
        if not any(line.startswith(NAME + ':') for line in Path('/etc', kind).read_text().splitlines()):
            raise CleanupError('xd-invite 不是本机创建的专用账号或组。')
    return user.pw_uid, user.pw_gid


def verify_app(folder):
    regular(folder, directory=True)
    regular(folder / 'manage.sh')
    if digest(contents(folder / 'backend/invited.py')) not in ENTRY_HASH:
        raise CleanupError(f'无法识别 {folder} 中的程序，请核对文件。')


def shortcuts():
    return tuple(p for p in (BIN / 'x', BIN / 'xd', BIN / 'xdl')
                 if p.is_symlink() and p.readlink() == APP / 'manage.sh')


def backups():
    for path in sorted(APP.parent.glob('xd-invite.backup-*')):
        if BACKUP.fullmatch(path.name) and not path.is_symlink() and (path / 'manage.sh').is_file():
            verify_app(path)
            yield path


def reject_mounts(paths):
    # mountinfo also lists bind mounts within one filesystem. The fixed roots
    # contain no characters that require decoding its escaped path fields.
    for line in Path('/proc/self/mountinfo').read_text(errors='surrogateescape').splitlines():
        target = Path(line.split()[4])
        for path in paths:
            if target.is_relative_to(path):
                raise CleanupError(f'{path} 内有挂载点，请先核对并移出挂载。')


def generated_web_file(path):
    raw = contents(path)
    if path == SITE:
        pattern = rb'^# Managed by x-download for ([a-z0-9.-]+)\n'
        target = f'proxy_pass http://127.0.0.1:{backend_port()};'.encode()
        if raw.count(target) != 1:
            raise CleanupError('自动站点的目标与本机端口不一致，请先核对反代配置。')
        raw = raw.replace(target, b'proxy_pass http://127.0.0.1:18113;')
        allowed = SITE_HASHES
    else:
        pattern = rb'"/etc/letsencrypt/live/([a-z0-9.-]+)"'
        allowed = {HOOK_HASH}
    found = re.search(pattern, raw)
    if not found or digest(raw.replace(found[1], b'__DOMAIN__')) not in allowed:
        raise CleanupError(f'{path} 与自动生成的配置不同。请先核对并单独处理该文件。')
    return found[1].decode('ascii')


def backend_port():
    ports = re.findall(rb'^XDOWNLOAD_LOCAL_PORT=(.*)$', contents(CONF / 'site.env'), re.M)
    if not ports:
        return 18113
    if len(ports) != 1 or not re.fullmatch(rb'[1-9][0-9]{3,4}', ports[0]) or not 1024 <= int(ports[0]) <= 65535:
        raise CleanupError('请核对本机回环端口配置。')
    return int(ports[0])


def origin():
    values = re.findall(rb'^XDOWNLOAD_ORIGIN=(.*)$', contents(CONF / 'site.env'), re.M)
    if len(values) != 1:
        raise CleanupError('站点地址配置异常。')
    if values[0].startswith(b'http://') and values[0] != f'http://127.0.0.1:{backend_port()}'.encode():
        binds = re.findall(rb'^XDOWNLOAD_HTTP_BIND=(.*)$', contents(CONF / 'site.env'), re.M)
        if len(binds) != 1 or not re.fullmatch(rb'http://[a-z0-9.-]+:[1-9][0-9]{3,4}', values[0]):
            raise CleanupError('请核对测试站点 HTTP 地址和监听网卡。')
        try:
            ipaddress.IPv4Address(binds[0].decode('ascii'))
        except ValueError:
            raise CleanupError('请核对测试站点的监听网卡。') from None
    elif values[0] != f'http://127.0.0.1:{backend_port()}'.encode() and not re.fullmatch(
            rb'https://[a-z0-9.-]+(:[0-9]{4,5})?', values[0]):
        raise CleanupError('请核对原站点 /etc/xd-invite/site.env 的 XDOWNLOAD_ORIGIN。')
    return values[0].decode('ascii')


def check_funnel():
    verify_unit(FUNNEL, FUNNEL_HASH)
    regular(FUNNEL_BIN, directory=True)
    if {p.name for p in FUNNEL_BIN.iterdir()} != {'tailscale', 'tailscaled'}:
        raise CleanupError(f'请核对 {FUNNEL_BIN} 的文件。')
    for path in FUNNEL_BIN.iterdir():
        regular(path)
    # DynamicUser creates a symlink to the private state directory. Let
    # systemd clean this directory using the verified unit, never follow it.
    if exists(FUNNEL_STATE) and not (FUNNEL_STATE.is_symlink() and FUNNEL_STATE.resolve() == PRIVATE_STATE):
        raise CleanupError(f'请检查独立 Funnel 的状态目录 {FUNNEL_STATE}')
    for path in (PRIVATE_STATE, FUNNEL_RUN):
        if path.resolve() != path:
            raise CleanupError(f'请检查独立 Funnel 的目录 {path}')


@dataclass(frozen=True)
class Plan:
    address: str
    account: tuple[int, int]
    folders: tuple[Path, ...]
    links: tuple[Path, ...]
    web: tuple[tuple[Path, str], ...]
    funnel: bool
    identities: tuple[tuple[int, int], ...]
    maintenance: tuple[Path, ...] = ()

    @property
    def units(self):
        return self.maintenance + ((FUNNEL, UNIT) if self.funnel else (UNIT,))

    @property
    def paths(self):
        paths = self.folders + self.links + self.units + tuple(p for p, _ in self.web)
        if self.funnel:
            paths += (FUNNEL_BIN, FUNNEL_STATE, PRIVATE_STATE, FUNNEL_RUN)
        return paths


def remaining():
    paths = [p for p in (UNIT, APP, CONF, TLS, DATA, CACHE, SITE, HOOK, FUNNEL, FUNNEL_BIN,
                         FUNNEL_STATE, PRIVATE_STATE, FUNNEL_RUN) if exists(p)]
    for name in MAINTENANCE:
        unit = UNIT.with_name(name)
        for path in (unit, UNIT.parent / 'timers.target.wants' / name):
            if exists(path):
                paths.append(path)
    paths.extend(shortcuts())
    paths.extend(backups())
    for unit in (UNIT, FUNNEL):
        link = UNIT.parent / 'multi-user.target.wants' / unit.name
        if exists(link):
            paths.append(link)
    for lookup, kind in ((pwd.getpwnam, '账号'), (grp.getgrnam, '组')):
        try:
            lookup(NAME)
            paths.append(f'系统{kind} {NAME}')
        except KeyError:
            pass
    return paths


def inspect_install():
    verify_unit(UNIT, UNIT_HASH)
    verify_app(APP)
    account = verify_account()
    if exists(TLS) and TLS.lstat().st_gid != account[1]:
        raise CleanupError(f'{TLS} 未归属本站专用组，请先核对。')
    folders = (APP, CONF, *(p for p in (TLS, DATA, CACHE) if exists(p)), *backups())
    identities = tuple(regular(p, directory=True, owner=account[0] if p in (DATA, CACHE) else 0)
                       for p in folders)
    links = shortcuts()
    if links:
        regular(BIN, directory=True)
    web = tuple((p, generated_web_file(p)) for p in (SITE, HOOK) if exists(p))
    if len({domain for _, domain in web}) > 1:
        raise CleanupError('自动站点和续期钩子的域名不一致，请先核对。')
    funnel = exists(FUNNEL)
    if funnel:
        check_funnel()
    elif any(exists(p) for p in (FUNNEL_BIN, FUNNEL_STATE, PRIVATE_STATE, FUNNEL_RUN)):
        raise CleanupError('发现独立 Funnel 文件但缺少相应服务，请先核对 /opt/xd-funnel 和 /var/lib/xd-funnel。')
    maintenance = []
    for name, expected in MAINTENANCE.items():
        unit = UNIT.with_name(name)
        if exists(unit):
            verify_unit(unit, expected)
            maintenance.append(unit)
    plan = Plan(origin(), account, folders, links, web, funnel, identities, tuple(maintenance))
    reject_mounts(plan.paths)
    return plan


def preview(plan):
    print(f'\nx-download  ·  卸载与清理\n服务器    {socket.gethostname()}\n当前站点  {plan.address}')
    print(f'安装目录  {APP}\n将停用并删除专用服务、系统账号和组 {NAME}，清理以下路径')
    for path in plan.paths:
        print('  ', path)
    if SITE in dict(plan.web):
        print('将撤下自动生成的站点，检查 Nginx 配置并在运行时重载。保留公共证书。')
    if plan.maintenance:
        print('将停用本站证书维护任务并删除本站的 DNS 凭据与 ACME 账户文件。外部证书源文件保留。')
    print('所有网站账号、临时下载与录制、配置、直连证书和升级备份都将永久删除。')
    print('请先把需要的文件备份到上述目录以外。保留手动反代、系统依赖、DNS 和防火墙规则。')


def confirm():
    if not sys.stdout.isatty():
        raise CleanupError('请在交互式 SSH 终端中运行。仅需预览时可加 --check。')
    # The download pipe and standard input must never supply confirmation.
    with open('/dev/tty', 'r', encoding='utf-8') as tty:
        print('输入大写 DELETE 确认卸载，直接回车取消  ', end='', flush=True)
        return tty.readline() == 'DELETE\n'


def remove_site():
    # Move just the matching site out of the *.conf include. Restore it if
    # another site cannot be validated or the running web server cannot reload.
    running = prop(Path('nginx.service'), 'ActiveState') == 'active'
    run('nginx', '-t')
    with tempfile.TemporaryDirectory(prefix='.xd-', dir=SITE.parent) as tmp:
        saved = Path(tmp) / 'site'
        SITE.rename(saved)
        try:
            run('nginx', '-t')
            if running:
                run('systemctl', 'reload', 'nginx')
        except BaseException:
            saved.rename(SITE)
            raise
    for path in (ACME / '.well-known/acme-challenge', ACME / '.well-known', ACME):
        remove_empty(path)


def remove_empty(path):
    if exists(path) and path.resolve() == path and path.is_dir():
        try:
            path.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EBUSY):
                raise


def require_unchanged(plan):
    if inspect_install() != plan:
        raise CleanupError('安装内容在确认期间发生变化，请重新检查。')


def purge(plan):
    require_unchanged(plan)
    if SITE in dict(plan.web):
        remove_site()
    for unit in plan.units:
        if unit.name == 'xd-invite-cert.service':
            run('systemctl', 'stop', unit.name)
        else:
            run('systemctl', 'disable', '--now', unit.name)
        if prop(unit, 'ActiveState') == 'failed':
            run('systemctl', 'reset-failed', unit.name)
        if prop(unit, 'ActiveState') != 'inactive':
            raise CleanupError(f'{unit.name} 尚未停止，保留数据。')
    # Do not remove a directory replaced while stopping the service. The
    # service user's cache may contain links, so use fd-based rmtree on Linux.
    reject_mounts(plan.paths)
    for path, identity in zip(plan.folders, plan.identities, strict=True):
        if regular(path, directory=True, owner=plan.account[0] if path in (DATA, CACHE) else 0) != identity:
            raise CleanupError(f'目录发生变化，已停止清理。请核对 {path}')
    if plan.funnel:
        check_funnel()
        run('systemctl', 'clean', '--what=state,runtime', FUNNEL.name)
        shutil.rmtree(FUNNEL_BIN)
        remove_empty(FUNNEL_BIN.parent)
        FUNNEL.unlink()
    for unit in plan.maintenance:
        verify_unit(unit, MAINTENANCE[unit.name])
        if unit.suffix == '.timer':
            run('systemctl', 'clean', '--what=state', unit.name)
        unit.unlink()
    if HOOK in dict(plan.web):
        if generated_web_file(HOOK) != dict(plan.web)[HOOK]:
            raise CleanupError(f'续期钩子已更改，请核对 {HOOK}')
        HOOK.unlink()
    for link in plan.links:
        if link in shortcuts():
            link.unlink()
    # Keep the original service and application identifiable if a backup
    # or cache cannot be removed. Do not use userdel -r on an inferred home.
    for path in reversed(plan.folders):
        shutil.rmtree(path)
    UNIT.unlink()
    run('systemctl', 'daemon-reload')
    run('userdel', NAME)
    try:
        grp.getgrnam(NAME)
    except KeyError:
        pass  # userdel commonly removes the private group as well.
    else:
        run('groupdel', NAME)


def verify_removed(plan):
    leftovers = set(map(str, remaining()))
    leftovers.update(str(p) for p in plan.paths if exists(p))
    for unit in plan.units:
        if prop(unit, 'LoadState') != 'not-found':
            leftovers.add(unit.name)
    if leftovers:
        raise CleanupError('以下项目仍需人工核对，未自动删除其他内容。\n  ' + '\n  '.join(sorted(leftovers)))
    print('卸载完成，已检查专用服务、系统账号、目录、升级备份和快捷命令。')
    if plan.funnel:
        print('独立 Funnel 已删除，可在 Tailscale 后台移除对应设备。')
    port = re.fullmatch(r'https?://(?!127\.0\.0\.1:)[^:]+:([0-9]+)', plan.address)
    if port:
        print(f'若 TCP {port[1]} 只用于本站，请撤销云安全组和防火墙中的放行规则。')
    if plan.web:
        print('已保留 /etc/letsencrypt 下的证书和续期配置，请核对后续证书用途。')
    print('请按需移除手动配置的反代和 DNS 记录。')


def main():
    parser = argparse.ArgumentParser(description='卸载 x-download Linux 网页版。操作前必须在终端输入 DELETE。',
                                     allow_abbrev=False)
    parser.add_argument('--check', action='store_true', help='仅列出清理范围，不停服、不删除')
    args = parser.parse_args()
    if (sys.platform != 'linux' or os.geteuid() != 0 or not Path('/run/systemd/system').is_dir()
            or not shutil.rmtree.avoids_symlink_attacks):
        raise CleanupError('请在使用 systemd 的 Linux 服务器上以 root 或 sudo 运行。')
    os.environ.clear()
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C.UTF-8', SYSTEMD_PAGER='cat')
    os.chdir('/')
    if not exists(UNIT):
        items = remaining()
        if items:
            raise CleanupError('缺少原服务文件，以下路径或账号已保留，请人工核对。\n  ' + '\n  '.join(map(str, items)))
        print('未检测到 x-download 服务器安装，无需重复卸载。')
        return
    plan = inspect_install()
    preview(plan)
    if args.check:
        print('只读检查完成，未修改服务和文件。')
        return
    if not confirm():
        print('已取消，服务和数据均已保留。')
        return
    # Serialize the destructive phase with setup, upgrades and access changes.
    with os.fdopen(os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'r+b') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_size != 0 or info.st_nlink != 1:
            raise CleanupError(f'安装锁文件异常，请先核对 {LOCK}')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CleanupError('安装、更新或清理正在进行，请稍后重试。') from None
        purge(plan)
        verify_removed(plan)
        if exists(LOCK) and os.path.samestat(info, LOCK.lstat()):
            LOCK.unlink()


if __name__ == '__main__':
    try:
        main()
    except (CleanupError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f'未完成卸载。{exc}')
    except KeyboardInterrupt:
        sys.exit('已中断，请重新运行 --check 核对状态。')
