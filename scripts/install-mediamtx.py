#!/usr/bin/env python3
"""Install an official stable MediaMTX binary after verifying its release checksum.

Only dependency acquisition uses the network. No media or credentials are sent.
The official checksum manifest must name the exact selected archive.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile


# Direct execution from scripts/ must resolve the same stdlib-only path module
# as the application, including its writable directory for packaged builds.
_CODE_ROOT = Path(__file__).resolve().parent.parent
if str(_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CODE_ROOT))

from backend.paths import DATA_ROOT, ROOT


REPOSITORY = "bluenviron/mediamtx"
API = f"https://api.github.com/repos/{REPOSITORY}/releases"
RELEASES = f"https://github.com/{REPOSITORY}/releases/download"
_MAX_ARCHIVE = 128 * 1024 * 1024
_MAX_METADATA = 2 * 1024 * 1024
_VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+\Z")


def platform_target(system: str | None = None, machine: str | None = None) -> tuple[str, str]:
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    systems = {"darwin": "darwin", "macos": "darwin", "linux": "linux", "windows": "windows"}
    machines = {
        "x86_64": "amd64", "amd64": "amd64", "x64": "amd64",
        "aarch64": "arm64", "arm64": "arm64",
        "armv7l": "armv7", "armv7": "armv7", "armhf": "armv7", "armv8l": "armv7",
        "armv6l": "armv6", "armv6": "armv6",
    }
    if system not in systems or machine not in machines:
        raise ValueError(f"Unsupported MediaMTX platform: {system}/{machine}")
    return systems[system], machines[machine]


def _download(url: str, target: Path, limit: int) -> None:
    request = urllib.request.Request(url, headers={
        "User-Agent": "x-download-mediamtx-installer", "Accept": "application/octet-stream",
    })
    count = 0
    with urllib.request.urlopen(request, timeout=30) as response, target.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            count += len(chunk)
            if count > limit:
                raise ValueError("MediaMTX download exceeds the allowed dependency size")
            output.write(chunk)


def _release(version: str) -> dict:
    if version != "latest":
        version = version if version.startswith("v") else "v" + version
        if not _VERSION.fullmatch(version):
            raise ValueError("Choose a stable MediaMTX version such as v1.23.0, or latest")
    url = API + ("/latest" if version == "latest" else "/tags/" + version)
    request = urllib.request.Request(url, headers={
        "User-Agent": "x-download-mediamtx-installer", "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        content = response.read(_MAX_METADATA + 1)
    if len(content) > _MAX_METADATA:
        raise ValueError("MediaMTX release metadata exceeds the allowed size")
    release = json.loads(content)
    tag = release.get("tag_name", "")
    if (
        release.get("draft") or release.get("prerelease") or not _VERSION.fullmatch(tag)
        or (version != "latest" and tag != version)
    ):
        raise ValueError("The official MediaMTX release is not the requested stable version")
    return release


def _official_asset(release: dict, name: str) -> dict:
    assets = [a for a in release.get("assets", []) if a.get("name") == name]
    if len(assets) != 1:
        raise ValueError(f"Official MediaMTX {release['tag_name']} does not provide exactly one {name} asset")
    asset = assets[0]
    expected = f"{RELEASES}/{release['tag_name']}/{name}"
    if asset.get("browser_download_url") != expected:
        raise ValueError("Refusing an asset URL outside the official MediaMTX release")
    return asset


def _checksum(manifest: str, filename: str) -> str:
    matches = []
    for line in manifest.splitlines():
        match = re.fullmatch(r"([a-fA-F0-9]{64})[ \t]+\*?(.+?)\s*", line)
        if match and match[2] == filename:
            matches.append(match[1].lower())
    if len(matches) != 1:
        raise ValueError("The official checksum manifest must contain the exact archive exactly once")
    return matches[0]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_binary(archive: Path, binary: Path, windows: bool) -> None:
    # Extract only a regular executable with the exact expected root filename.
    # Never use extractall(), install upstream config, or follow archive links.
    expected = "mediamtx.exe" if windows else "mediamtx"
    if windows:
        with zipfile.ZipFile(archive) as source:
            members = [m for m in source.infolist() if m.filename in {expected, "./" + expected}]
            if (len(members) != 1 or members[0].is_dir() or members[0].file_size > _MAX_ARCHIVE
                    or stat.S_ISLNK(members[0].external_attr >> 16)):
                raise ValueError("Official MediaMTX archive does not contain one regular executable")
            with source.open(members[0]) as content, binary.open("wb") as output:
                shutil.copyfileobj(content, output)
    else:
        with tarfile.open(archive, "r:gz") as source:
            members = [m for m in source.getmembers() if m.name in {expected, "./" + expected}]
            if len(members) != 1 or not members[0].isfile() or members[0].size > _MAX_ARCHIVE:
                raise ValueError("Official MediaMTX archive does not contain one regular executable")
            with source.extractfile(members[0]) as content, binary.open("wb") as output:
                shutil.copyfileobj(content, output)
    if not binary.stat().st_size:
        raise ValueError("Official MediaMTX executable is empty")
    binary.chmod(0o755)


def _prepare_destination(destination: Path | None) -> Path:
    default = (DATA_ROOT / "bin").expanduser().resolve()
    destination = Path(destination).expanduser().resolve() if destination is not None else default
    destination.mkdir(parents=True, exist_ok=True)
    if destination == default and destination.is_relative_to(ROOT.resolve()):
        # Runtime files must stay untracked even when DATA_ROOT is the source
        # checkout. Keep the rule inside bin/, without editing repository policy
        # or marking an existing tracked file as ignored in the index.
        ignored = destination / ".gitignore"
        with ignored.open("a+", encoding="utf-8") as rules:
            rules.seek(0)
            previous = rules.read()
            if not previous.splitlines() or previous.splitlines()[-1] != "*":
                rules.write(("\n" if previous and not previous.endswith("\n") else "") + "*\n")
    return destination


def install(destination: Path | None = None, version: str = "latest", *, system: str | None = None, machine: str | None = None) -> dict:
    system, machine = platform_target(system, machine)
    release = _release(version)
    tag = release["tag_name"]
    windows = system == "windows"
    filename = f"mediamtx_{tag}_{system}_{machine}." + ("zip" if windows else "tar.gz")
    asset = _official_asset(release, filename)
    checksums = _official_asset(release, "checksums.sha256")
    destination = _prepare_destination(destination)
    with tempfile.TemporaryDirectory(dir=destination, prefix=".mediamtx-install-") as temporary:
        staging = Path(temporary)
        manifest = staging / "checksums.sha256"
        archive = staging / filename
        _download(checksums["browser_download_url"], manifest, _MAX_METADATA)
        manifest_digest = checksums.get("digest")
        if manifest_digest and manifest_digest != "sha256:" + _sha256(manifest):
            raise ValueError("Official MediaMTX checksum manifest digest mismatch")
        expected = _checksum(manifest.read_text(encoding="utf-8"), filename)
        _download(asset["browser_download_url"], archive, _MAX_ARCHIVE)
        actual = _sha256(archive)
        if actual != expected:
            raise ValueError("MediaMTX archive SHA-256 checksum mismatch; nothing was installed")
        if asset.get("digest") and asset["digest"] != "sha256:" + actual:
            raise ValueError("MediaMTX archive does not match the official release asset digest")
        name = "mediamtx.exe" if windows else "mediamtx"
        binary = staging / name
        _extract_binary(archive, binary, windows)
        target = destination / name
        os.replace(binary, target)
    return {"binary": str(target), "version": tag, "sha256": actual}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, help=f"Binary directory (default: writable DATA_ROOT/bin = {DATA_ROOT / 'bin'})")
    parser.add_argument("--version", default="latest", help="Official stable tag, or latest (default)")
    parser.add_argument("--platform", choices=("darwin", "linux", "windows"), help="Override target OS")
    parser.add_argument("--arch", choices=("amd64", "arm64", "armv7", "armv6"), help="Override target architecture")
    args = parser.parse_args()
    try:
        result = install(args.dest, args.version, system=args.platform, machine=args.arch)
    except (OSError, ValueError, KeyError, tarfile.TarError, zipfile.BadZipFile, urllib.error.URLError) as error:
        print(f"MediaMTX installation failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
