#!/usr/bin/env bash
# Complete function first, so a partial download cannot start a cleanup.
xd_uninstall() (
    set -euo pipefail
    umask 077
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
    unset BASH_ENV CDPATH PYTHONHOME PYTHONPATH
    fail() { printf '%s\n' "$*" >&2; exit 1; }
    if (( $# > 1 )); then fail '仅支持 --check 或 --help。'; fi
    case "$*" in
        -h|--help) echo 'bash uninstall.sh [--check]    预览加 --check。卸载时必须在 SSH 终端输入 DELETE。'; exit 0 ;;
        --check) ;;
        '') [[ -t 1 ]] && ( : </dev/tty ) 2>/dev/null || fail '请在交互式 SSH 终端中运行。只读预览可加 --check。' ;;
        *) fail '不支持该选项。预览请使用 --check。' ;;
    esac
    [[ $(uname -s) == Linux && -d /run/systemd/system && -x /usr/bin/python3 ]] || fail '请在安装了 x-download 的 Linux 服务器上运行。'
    elevate=()
    if (( EUID != 0 )); then
        command -v sudo >/dev/null || fail '请使用 root 登录或安装 sudo。'
        elevate=(sudo --)
    fi
    # Pin the small, standalone Python source to an immutable commit. Check
    # exactly the bytes passed to Python, including the final newline.
    revision=f06fbb99213f14cbf519d641156dc44cd6642c0d
    digest=eb7797744a28410b7b88eb4321cfc6ad9007df1a94373150c8339047858172b6
    src=$(curl -q -fsSL --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 90 \
        "https://raw.githubusercontent.com/mini3535/x-download/$revision/deploy/linux/uninstall.py") || fail '卸载器下载失败，未执行清理。'
    actual=$(sha256sum <<<"$src")
    [[ $actual == "$digest  -" ]] || fail '卸载器 SHA-256 校验失败，未执行清理。'
    "${elevate[@]}" /usr/bin/python3 -I -B - "$@" <<<"$src"
)

xd_uninstall "$@"
