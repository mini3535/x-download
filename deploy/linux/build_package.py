"""Build a reproducible, hash-checked offline server package for all supported targets."""
from __future__ import annotations

import argparse
import gzip
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from backend import __version__
from deploy.linux import setup_server

NAME = 'x-download-linux'


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def resolve_wheels(cache, destination, offline):
    lock = HERE / 'requirements.txt'
    wanted = set(re.findall(r'--hash=sha256:([0-9a-f]{64})\b', lock.read_text()))
    if not wanted:
        raise ValueError('缺少依赖校验值')
    pip = [sys.executable, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check']
    targets = []
    for arch in ('x86_64', 'aarch64'):
        for version in ('3.11', '3.12', '3.13'):
            args = ['--implementation', 'cp', '--python-version', version, '--abi', 'cp' + version.replace('.', '')]
            for minor in range(36, 16, -1):
                args.extend(['--platform', f'manylinux_2_{minor}_{arch}'])
            args.extend(['--platform', f'manylinux2014_{arch}', '--only-binary=:all:', '--require-hashes', '-r', lock])
            if not offline:
                subprocess.run([*pip, 'download', '--dest', cache, *args], check=True)
            targets.append(args)
    destination.mkdir()
    for wheel in sorted(cache.glob('*.whl')):
        if wheel.is_symlink() or not wheel.is_file() or not re.fullmatch(r'[a-zA-Z0-9._+-]+\.whl', wheel.name):
            continue
        digest = sha(wheel)
        if digest in wanted:
            shutil.copyfile(wheel, destination / wheel.name)
            wanted.remove(digest)
    if wanted:
        raise ValueError(f'依赖缓存不完整或校验失败，还缺 {len(wanted)} 个文件。请联网重新构建。')
    # Even dry runs can be rejected when pip targets a managed system Python.
    # Resolve against a disposable directory outside the package instead.
    with tempfile.TemporaryDirectory() as target:
        for args in targets:
            subprocess.run([*pip, 'install', '--dry-run', '--target', target, '--ignore-installed',
                            '--no-index', '--find-links', destination, *args], check=True)


def write_archive(stage, archive):
    files = sorted(p for p in stage.rglob('*') if p.is_file())
    sums = stage / 'SHA256SUMS'
    sums.write_text(''.join(f'{sha(p)}  {p.relative_to(stage).as_posix()}\n' for p in files),
                    encoding='utf-8', newline='\n')
    with (archive.open('wb') as output, gzip.GzipFile(filename='', mode='wb', fileobj=output,
                                                     compresslevel=3, mtime=0) as gz,
          tarfile.open(mode='w', fileobj=gz, format=tarfile.GNU_FORMAT) as tar):
        for path in sorted([*files, sums]):
            info = tar.gettarinfo(str(path), arcname=f'{NAME}/{path.relative_to(stage).as_posix()}')
            info.mtime = info.uid = info.gid = 0
            info.uname = info.gname = 'root'
            info.mode = 0o755 if path.suffix == '.sh' else 0o644
            with path.open('rb') as src:
                tar.addfile(info, src)


def build(cache, output, offline):
    output.mkdir(exist_ok=True, parents=True)
    cache.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        stage = Path(folder) / NAME
        setup_server.prepare_files(stage, setup_server.sources())
        shutil.copyfile(ROOT / 'install-server.sh', stage / 'install-server.sh')
        resolve_wheels(cache, stage / 'wheels', offline)
        guide = (HERE / 'README.md').read_text(encoding='utf-8')
        marker = '<a id="access"></a>'
        if guide.count(marker) != 1:
            raise ValueError('未找到离线安装说明')
        guide_url = f'https://github.com/mini3535/x-download/blob/v{__version__}/deploy/linux/README.md'
        (stage / 'README.md').write_text(
            f'# x-download {__version__} · Linux 安装包\n\n请先检查环境，已上传到服务器可从[第 3 步](#offline-install)继续。'
            f'[完整说明]({guide_url})\n\n'
            + guide[guide.index(marker):].replace('(#online)', f'({guide_url}#online)'),
            encoding='utf-8', newline='\n')
        archive = Path(folder) / (NAME + '.tar.gz')
        write_archive(stage, archive)
        checksum = Path(str(archive) + '.sha256')
        checksum.write_text(f'{sha(archive)}  {archive.name}\n', encoding='ascii', newline='\n')
        archive.replace(output / archive.name)
        checksum.replace(output / checksum.name)
        print('已验证双架构、三种 Python 环境并生成', output / archive.name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=ROOT / 'dist/linux-wheels')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist')
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    build(args.cache.resolve(), args.output_dir.resolve(), args.offline)
