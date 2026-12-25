"""Build all six release files on a Mac using one Git revision and its Windows artifact."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
WINDOWS = 'x-download-windows.exe'
MACOS = 'x-download-macos.dmg'
LINUX = 'x-download-linux.tar.gz'


def verify_package(folder: Path, name: str):
    package = folder / name
    with package.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    checksum = (folder / (name + '.sha256')).read_text(encoding='ascii')
    if not package.stat().st_size or checksum != f'{digest}  {name}\n':
        raise ValueError(f'安装包为空或校验失败，文件为 {name}')


def collect_windows(source: Path, output: Path, commit: str):
    if (source / 'windows-commit.txt').read_text(encoding='ascii').strip() != commit:
        raise ValueError('Windows 构建与当前提交不一致，请下载对应提交的构建产物。')
    for name in (WINDOWS, WINDOWS + '.sha256'):
        shutil.copyfile(source / name, output / name)
    verify_package(output, WINDOWS)


def build(windows: Path, output: Path, mac_cache: Path, linux_cache: Path, offline: bool):
    if output.exists():
        raise FileExistsError(f'请指定未使用的输出目录，已保留 {output}')
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        assets = work / 'assets'
        assets.mkdir()
        collect_windows(windows, assets, commit)
        # Both local builds use the same snapshot, even if the checkout changes.
        snapshot = work / 'source.tar'
        subprocess.run(['git', 'archive', '--format=tar', '-o', snapshot, commit], cwd=ROOT, check=True)
        source = work / 'source'
        with tarfile.open(snapshot) as archive:
            archive.extractall(source, filter='data')
        python = [sys.executable, '-I', '-B']
        options = ['--offline'] if offline else []
        subprocess.run([*python, 'deploy/linux/build_package.py', '--cache', linux_cache,
                        '--output-dir', assets, *options], cwd=source, check=True)
        subprocess.run([*python, 'deploy/macos/build_app.py', '--work-dir', mac_cache,
                        '--output', assets / MACOS, *options], cwd=source, check=True)
        for package in (LINUX, MACOS, WINDOWS):
            verify_package(assets, package)
        if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() != commit:
            raise RuntimeError('构建期间 HEAD 已变更，请在原提交重新构建。')
        assets.rename(output)
        print(f'三端安装包及校验文件已就绪，提交 {commit}，目录 {output}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--windows-dir', type=Path, default=DIST / 'windows')
    parser.add_argument('--output-dir', type=Path, default=DIST / 'release')
    parser.add_argument('--mac-cache', type=Path, default=DIST / 'macos-build')
    parser.add_argument('--linux-cache', type=Path, default=DIST / 'linux-wheels')
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    if sys.platform != 'darwin' or sys.version_info < (3, 12):
        parser.error('需要 macOS 和 Python 3.12 或更高版本。')
    build(args.windows_dir.resolve(), args.output_dir.resolve(), args.mac_cache.resolve(),
          args.linux_cache.resolve(), args.offline)
