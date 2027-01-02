#!/usr/bin/env python3
"""Build one Universal 2 disk image for Apple silicon and Intel Macs."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
from backend import __version__

MACOS = "13.0"
PYTHON_RELEASE = "20261215"
PYTHON_VERSION = "3.12.16"
PYTHON_BUILDS = {
    "arm64": ("aarch64", "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255"),
    "x86_64": ("x86_64", "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995"),
}
VENDOR_COMMIT = "c2028c7fb9d0ba01b047198b5cb01770ad980ab9"
VENDOR_URL = f"https://codeload.github.com/JoeanAmier/TikTokDownloader/tar.gz/{VENDOR_COMMIT}"
VENDOR_SHA256 = "a5430d5ce6149b014505a7c85bd520d042c79ed46760a155d58740206c7bee5f"
FFMPEG_URL = "https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz"
FFMPEG_SHA256 = "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
# Explicit allowlist. Never copy a working config, venv, downloads or a local vendor tree.
APP_FILES = (
    "backend/__init__.py", "backend/api_docs.py", "backend/cookies.py", "backend/douk_adapter.py",
    "backend/download_names.py", "backend/engines.py", "backend/ffmpeg.py", "backend/live_api.py", "backend/live_rooms.py",
    "backend/live_workspace.py", "backend/live_store.py", "backend/live_media.py", "backend/live_ingest.py", "backend/live_obs.py",
    "backend/media_api.py", "backend/paths.py", "backend/server.py", "backend/sharing.py",
    "backend/wechat.py", "backend/member_downloads.py", "backend/site_youtube.py",
    "backend/materials/__init__.py", "backend/materials/catalog.py", "backend/materials/errors.py", "backend/materials/LICENSE",
    "scripts/bootstrap.py", "scripts/desktop_runner.py", "web/index.html",
    "web/assets/x-download-logo.svg", "web/assets/x-download-mark.svg",
    "web/assets/theme.css", "web/assets/workbench.css", "web/assets/platforms.js",
    "web/assets/studio.js", "web/assets/studio.css",
    "web/assets/live-workspace.js", "web/assets/live-workspace.css", "scripts/install-mediamtx.py",
    "web/assets/workbench.js", "web/assets/coast.svg", "web/assets/conductor.svg", "web/assets/harbor.svg",
    "web/assets/players/hls.min.js", "web/assets/players/mpegts.js", "web/assets/players/NOTICE.txt",
    "web/assets/players/hls.js-LICENSE.txt", "web/assets/players/mpegts.js-LICENSE.txt",
)


def run(*args, cwd=None):
    subprocess.run([str(x) for x in args], cwd=cwd, check=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, target: Path, expected: str, offline: bool) -> Path:
    if target.is_file() and sha256(target) == expected:
        return target
    if offline:
        raise SystemExit(f"缓存缺失或校验失败，请联网重试：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        part = Path(folder) / "download"
        print(f"下载 {url}", flush=True)
        run("curl.exe" if os.name == "nt" else "/usr/bin/curl", "-fsSL", "--proto", "=https", "--retry", "3", "--retry-all-errors", "--max-time", "600",
            "-o", part, url)
        if sha256(part) != expected:
            raise SystemExit(f"SHA-256 校验失败：{target.name}")
        part.replace(target)
    return target


def copy_sources(source: Path, app: Path):
    for name in APP_FILES:
        path = source / name
        if path.resolve() != path or not path.is_file():
            raise SystemExit(f"缺少文件或不允许符号链接：{path}")
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, app / name)


def install_vendor(archive: Path, destination: Path):
    destination.mkdir(parents=True)
    prefix = f"TikTokDownloader-{VENDOR_COMMIT}"
    run("tar.exe" if os.name == "nt" else "/usr/bin/tar", "-xf", archive, "-C", destination, "--strip-components=1",
        f"{prefix}/src", f"{prefix}/locale", f"{prefix}/license")
    internal = destination / "src/custom/internal.py"
    text = internal.read_text(encoding="utf-8")
    original = 'VOLUME = ROOT.joinpath("Volume")'
    if text.count(original) != 1:
        raise SystemExit("DouK 目录初始化方式已变化，请检查上游版本。")
    replacement = ('# Modified by x-download on 2026-12-24 for desktop apps.\n'
                   'from backend.paths import DATA_ROOT\nVOLUME = DATA_ROOT / "vendor-volume"')
    internal.write_text(text.replace(original, replacement), encoding="utf-8")


def install_dependencies(python: Path, wheels: Path, offline: bool):
    pip = [python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check"]
    locked = ["--only-binary=:all:", "--require-hashes", "-r", HERE / "requirements-app.txt"]
    if not offline:
        wheels.mkdir(parents=True, exist_ok=True)
        run(*pip, "download", "--dest", wheels, *locked)
    run(*pip, "install", "--no-index", "--find-links", wheels, "--no-compile", *locked)
    run(*pip, "check")
    # The app has no installer or update command. Remove build-only tools and
    # generated entry points whose shebangs refer to the build machine.
    for path in python.parent.iterdir():
        if path.name not in {"python", "python3", "python3.12"}:
            path.unlink()
    site = python.parents[1] / "lib/python3.12/site-packages"
    for path in [site / "pip", *site.glob("pip-*.dist-info")]:
        shutil.rmtree(path)


def build_ffmpeg(archive: Path, temp: Path, arch: str) -> Path:
    # Keep configure and make on relative paths even when the work path contains spaces.
    run("/usr/bin/tar", "-xf", archive, "-C", temp)
    build = temp / "ffbuild"
    build.mkdir()
    run("/bin/bash", HERE / "build_ffmpeg.sh", arch, cwd=build)
    return build


def install_ffmpeg_licenses(archive: Path, temp: Path, resources: Path):
    licenses = resources / "licenses/FFmpeg"
    licenses.mkdir(parents=True)
    for name in ("COPYING.LGPLv2.1", "LICENSE.md"):
        shutil.copyfile(temp / "ffmpeg-9.1" / name, licenses / name)
    for path in (archive, HERE / "build_ffmpeg.sh"):
        shutil.copyfile(path, licenses / path.name)


def build_icon(temp: Path, resources: Path):
    # Render the repository's existing brand mark at Retina resolution.
    iconset = temp / "x-download.iconset"
    iconset.mkdir()
    svg = (REPO / "web/assets/x-download-mark.svg").read_text(encoding="utf-8")
    source = temp / "icon.svg"
    source.write_text(svg.replace('width="112" height="112"', 'width="1024" height="1024"'), encoding="utf-8")
    run("sips", "-s", "format", "png", source, "--out", temp / "icon.png")
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            run("sips", "-z", size * scale, size * scale, temp / "icon.png", "--out",
                iconset / f"icon_{size}x{size}{suffix}.png")
    run("iconutil", "-c", "icns", iconset, "-o", resources / "x-download.icns")


def build_launcher(launcher: Path, arch: str):
    sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    run("xcrun", "swiftc", "-swift-version", "5", "-O", "-sdk", sdk,
        "-target", f"{arch}-apple-macosx{MACOS}", "-framework", "AppKit", "-framework", "WebKit",
        "-o", launcher, HERE / "XDownloadLauncher.swift")


def write_plist(contents: Path, version: str):
    info = {
        "CFBundleDevelopmentRegion": "zh_CN", "CFBundleDisplayName": "x-download",
        "CFBundleExecutable": "x-download", "CFBundleIdentifier": "com.mini3535.xdownload",
        "CFBundleIconFile": "x-download.icns", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "x-download", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version, "CFBundleVersion": version,
        "LSMinimumSystemVersion": MACOS, "LSUIElement": False, "NSHighResolutionCapable": True,
    }
    with (contents / "Info.plist").open("wb") as fp:
        plistlib.dump(info, fp)
    run("plutil", "-lint", contents / "Info.plist")


def universal_binary(slices: list[Path], output: Path):
    output.parent.mkdir(parents=True, exist_ok=True)
    run("lipo", "-create", *slices, "-output", output)
    # Apple and LLVM lipo both accept a single architecture per check.
    for arch in PYTHON_BUILDS:
        run("lipo", "-verify_arch", arch, output)
    output.chmod(0o755)


def sign_bundle(bundle: Path):
    resources = bundle / "Contents/Resources"
    helpers = [resources / "bin/ffmpeg", resources / "bin/ffprobe"]
    for arch in PYTHON_BUILDS:
        python = resources / "runtime" / arch / "python/bin/python3.12"
        run("lipo", "-verify_arch", arch, python)
        helpers.append(python)
    libraries = [p for p in (resources / "runtime").rglob("*")
                 if p.suffix in {".so", ".dylib"} and p.is_file() and not p.is_symlink()]
    for path in [*helpers, *libraries, bundle]:
        run("codesign", "--force", "--timestamp=none", "--sign", "-", path)
    run("codesign", "--verify", "--deep", "--strict", bundle)


def install_runtime(arch: str, work: Path, resources: Path, offline: bool):
    # Native extensions and Python build metadata differ across architectures.
    # Keep them in separate prefixes so neither interpreter can load the other ABI.
    name, digest = PYTHON_BUILDS[arch]
    archive = f"cpython-{PYTHON_VERSION}+{PYTHON_RELEASE}-{name}-apple-darwin-install_only_stripped.tar.gz"
    url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{archive}"
    py_archive = download(url, work / "downloads" / f"python-{arch}.tar.gz", digest, offline)
    runtime = resources / "runtime" / arch
    runtime.mkdir(parents=True)
    run("/usr/bin/tar", "-xf", py_archive, "-C", runtime)
    python = runtime / "python/bin/python3.12"
    machine = subprocess.check_output([python, "-I", "-B", "-c", "import platform; print(platform.machine())"], text=True)
    if machine.strip() != arch:
        raise SystemExit(f"Python 架构不匹配：{arch}")
    install_dependencies(python, work / "wheels", offline)


def build(version: str, work: Path, output: Path, offline: bool):
    cache = work / "downloads"
    vendor = download(VENDOR_URL, cache / "vendor.tar.gz", VENDOR_SHA256, offline)
    ffmpeg = download(FFMPEG_URL, cache / "ffmpeg-9.1.tar.xz", FFMPEG_SHA256, offline)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=work, prefix="build-") as folder:
        temp = Path(folder)
        staging = temp / "image"
        bundle = staging / "x-download.app"
        contents = bundle / "Contents"
        resources = contents / "Resources"
        resources.mkdir(parents=True)
        write_plist(contents, version)
        build_icon(temp, resources)
        copy_sources(REPO, resources / "app")
        install_vendor(vendor, resources / "app/vendor/TikTokDownloader")
        launchers, media = [], []
        for arch in PYTHON_BUILDS:
            build_dir = temp / arch
            build_dir.mkdir()
            install_runtime(arch, work / arch, resources, offline)
            launcher = build_dir / "x-download"
            build_launcher(launcher, arch)
            launchers.append(launcher)
            media.append(build_ffmpeg(ffmpeg, build_dir, arch))
        universal_binary(launchers, contents / "MacOS/x-download")
        for name in ("ffmpeg", "ffprobe"):
            universal_binary([path / name for path in media], resources / "bin" / name)
        install_ffmpeg_licenses(ffmpeg, media[0].parent, resources)
        (resources / "THIRD_PARTY_NOTICES.txt").write_text(
            f"Python {PYTHON_VERSION}: runtime/*/python/lib/python3.12/LICENSE.txt\n"
            "Python packages: runtime/*/python/lib/python3.12/site-packages/*.dist-info/\n"
            f"DouK-Downloader (GPL-3.0) {VENDOR_COMMIT}: {VENDOR_URL}\n"
            "Bundled source and license: app/vendor/TikTokDownloader (modified Volume path).\n"
            "FFmpeg and FFprobe 9.1 (LGPL-2.1+): licenses/FFmpeg includes source and build script.\n"
            "hls.js and mpegts.js: app/web/assets/players/NOTICE.txt and adjacent licenses.\n",
            encoding="utf-8",
        )
        shutil.copyfile(HERE / "requirements-app.txt", resources / "requirements-app.txt")
        sign_bundle(bundle)
        for arch in PYTHON_BUILDS:
            run(sys.executable, "-I", "-B", HERE / "smoke.py", bundle, "--arch", arch)
        (staging / "Applications").symlink_to("/Applications")
        (staging / "安装说明.txt").write_text(
            f"x-download {version} · macOS {MACOS}+ · Apple 芯片与 Intel 通用\n\n"
            "请将 x-download.app 拖入 Applications，先推出磁盘映像，再从「应用程序」打开。\n"
            "使用独立窗口操作并选择保存位置。关闭窗口后，可通过程序坞或菜单栏 X 重新打开。\n"
            "本包使用本地临时签名，未经 Apple 公证。请核实来源和 SHA-256。\n"
            "若系统阻止打开，确认可信后可在系统设置的「隐私与安全性」中选择「仍要打开」。\n"
            "配置、日志和直播录制保存在 ~/Library/Application Support/x-download/。\n"
            "请仅下载你有权保存的内容。\n", encoding="utf-8",
        )
        # Preserve a previous image if creation or verification fails.
        with TemporaryDirectory(dir=output.parent) as target:
            image = Path(target) / output.name
            run("hdiutil", "create", "-volname", f"x-download {version}", "-srcfolder", staging,
                "-format", "UDZO", "-fs", "HFS+", image)
            run("hdiutil", "verify", image)
            checksum = Path(target) / (output.name + ".sha256")
            checksum.write_text(f"{sha256(image)}  {output.name}\n", encoding="utf-8")
            image.replace(output)
            checksum.replace(output.with_suffix(".dmg.sha256"))
    print(f"已验证并生成 {output}")


def main():
    parser = argparse.ArgumentParser(description="构建 x-download macOS 安装包")
    parser.add_argument("--version", default=__version__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--offline", action="store_true", help="使用上次构建的缓存，禁止下载依赖")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("请在 macOS 上构建。")
    if args.version != __version__:
        parser.error("请先在 backend/__init__.py 统一修改版本。")
    output = args.output or REPO / "dist" / "x-download-macos.dmg"
    if output.suffix != ".dmg":
        parser.error("输出文件名应以 .dmg 结尾。")
    work = (args.work_dir or REPO / "dist" / "macos-build").resolve()
    work.mkdir(parents=True, exist_ok=True)
    build(args.version, work, output.resolve(), args.offline)


if __name__ == "__main__":
    main()
