"""Build and test the per-user Windows x64 installer using pinned input archives."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from backend import __version__
from deploy.macos.build_app import (VENDOR_SHA256, VENDOR_URL, copy_sources, download,
                                    install_vendor, run, sha256)

PYTHON = ('https://github.com/astral-sh/python-build-standalone/releases/download/20261215/'
          'cpython-3.12.16%2B20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz',
          '51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da')
WEBVIEW = ('https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.4402.50/'
           'microsoft.web.webview2.1.0.4402.50.nupkg',
           'ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b')
MEDIA = ('https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-12-23-12-40/'
         'ffmpeg-n9.1-56-ge31618adba-win64-lgpl-shared-9.1.zip',
         '34a0ddaa6fb0332271b75da9f5f8cc75a08155990e5be2786678d6719e08a926')


def prepare(cache: Path, stage: Path, offline: bool):
    def fetch(name, spec):
        return download(spec[0], cache / name, spec[1], offline)

    copy_sources(ROOT, stage / 'app')
    install_vendor(fetch('vendor.tar.gz', (VENDOR_URL, VENDOR_SHA256)), stage / 'app/vendor/TikTokDownloader')
    with tarfile.open(fetch('python.tar.gz', PYTHON)) as package:
        package.extractall(stage, filter='data')
    with zipfile.ZipFile(fetch('webview.nupkg', WEBVIEW)) as package:
        for name in ('lib/net462/Microsoft.Web.WebView2.Core.dll', 'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
                     'runtimes/win-x64/native/WebView2Loader.dll', 'LICENSE.txt', 'NOTICE.txt'):
            out = stage / (('WebView2-' if name.endswith('.txt') else '') + Path(name).name)
            out.write_bytes(package.read(name))
    media = stage / 'bin'
    media.mkdir()
    with zipfile.ZipFile(fetch('ffmpeg.zip', MEDIA)) as package:
        for name in package.namelist():
            if '/bin/' in name and (name.endswith('.dll') or Path(name).name in ('ffmpeg.exe', 'ffprobe.exe')):
                with package.open(name) as src, (media / Path(name).name).open('xb') as dst:
                    shutil.copyfileobj(src, dst)
            if name.endswith('/LICENSE.txt'):
                (media / 'LICENSE.txt').write_bytes(package.read(name))
    for file in ('bin/ffmpeg.exe', 'bin/ffprobe.exe', 'bin/LICENSE.txt', 'python/python.exe', 'python/LICENSE.txt'):
        if not (stage / file).is_file():
            raise RuntimeError('Missing component ' + file)
    (stage / 'THIRD_PARTY_NOTICES.txt').write_text(
        f'Python 3.12.16: python/LICENSE.txt and python/Lib/site-packages/*.dist-info/\n{PYTHON[0]}\n'
        f'DouK-Downloader (GPL-3.0): app/vendor/TikTokDownloader (modified Volume path)\n{VENDOR_URL}\n'
        f'FFmpeg, FFprobe and shared libraries (LGPL): bin/LICENSE.txt\n{MEDIA[0]}\n'
        'FFmpeg source: https://github.com/FFmpeg/FFmpeg/tree/e31618adba\n'
        'Build recipes: https://github.com/FFmpeg-Builds/FFmpeg-Builds\n'
        'WebView2 SDK: WebView2-LICENSE.txt and WebView2-NOTICE.txt\n'
        'Players: app/web/assets/players/NOTICE.txt and adjacent license files.\n', encoding='utf-8')
    shutil.copyfile(HERE / 'requirements-app.txt', stage / 'requirements-app.txt')


def build(cache: Path, destination: Path, compiler: Path, offline: bool, test_install: bool):
    destination.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        stage = Path(tmp) / 'stage'
        prepare(cache, stage, offline)
        python = stage / 'python/python.exe'
        pip = [python, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check']
        locked = ['--only-binary=:all:', '--require-hashes', '-r', stage / 'requirements-app.txt']
        wheels = cache / 'wheels'
        if not offline:
            run(*pip, 'download', '--dest', wheels, *locked)
        run(*pip, 'install', '--no-index', '--no-compile', '--find-links', wheels, *locked)
        run(*pip, 'check')
        site = stage / 'python/Lib/site-packages'
        for folder in (site / 'pip', *site.glob('pip-*.dist-info'), stage / 'python/Scripts'):
            if folder.is_dir():
                shutil.rmtree(folder)
        info = Path(tmp) / 'Version.cs'
        info.write_text('using System.Reflection;\n' + ''.join(
            f'[assembly: Assembly{kind}("{__version__}")]\n' for kind in ('Version', 'FileVersion', 'InformationalVersion')))
        framework = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319'
        icon = HERE / 'x-download.ico'
        run(framework / 'csc.exe', '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
            '/win32manifest:' + str(HERE / 'app.manifest'), '/win32icon:' + str(icon), '/out:x-download.exe',
            '/r:Microsoft.Web.WebView2.Core.dll', '/r:Microsoft.Web.WebView2.WinForms.dll',
            '/r:System.Windows.Forms.dll', '/r:System.Drawing.dll', '/r:System.Core.dll',
            HERE / 'XDownload.cs', info, cwd=stage)
        run(compiler, '/Qp', '/DAppVersion=' + __version__, '/DStage=' + str(stage),
            '/DAppIcon=' + str(icon), '/DOutDir=' + tmp, HERE / 'setup.iss')
        name = 'x-download-windows.exe'
        image = Path(tmp) / name
        if test_install:
            run(sys.executable, '-B', HERE / 'smoke.py', image, stage)
        target = destination / name
        image.replace(target)
        target.with_suffix('.exe.sha256').write_text(f'{sha256(target)}  {name}\n', encoding='ascii', newline='\n')
        print('Windows installer', target, sha256(target))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--work-dir', type=Path, default=ROOT / 'dist/windows-build')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist')
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--test-install', action='store_true', help='Run the installer on a fresh hosted runner')
    parser.add_argument('--iscc', type=Path, default=Path(os.environ.get('ProgramFiles(x86)', '')) / 'Inno Setup 6/ISCC.exe')
    args = parser.parse_args()
    if sys.platform != 'win32' or not args.iscc.is_file():
        parser.error('Requires Windows x64, .NET Framework 4.8 and Inno Setup 6 (use --iscc to set the compiler path).')
    build(args.work_dir.resolve(), args.output_dir.resolve(), args.iscc.resolve(), args.offline, args.test_install)
