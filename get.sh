#!/usr/bin/env bash
# Standalone bootstrap. Keep this outside the archive so the release hash is pinned here.
# A complete function must be received before a piped download can start the installer.
xd_bootstrap() (
    set -Eeuo pipefail
    umask 077
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    unset CDPATH BASH_ENV PYTHONHOME PYTHONPATH TAR_OPTIONS
    version=v0.8.5
    digest=eaf3570f7f775715f4b3835f29d36adee41cd260e60cf9b1286502ffecda1192
    package=x-download-linux.tar.gz
    base=https://github.com/mini3535/x-download/releases/download/$version
    case ${1:-} in
        -h|--help) echo 'bash get.sh [--upgrade | --local | --proxy 域名[:端口] | --domain 域名 | --direct 地址:端口 | --funnel] [--local-port 端口] [--check]'; exit 0 ;;
    esac
    fail() { printf '安装已停止。%s\n' "$*" >&2; exit 1; }
    [[ $(uname -s) == Linux && -d /run/systemd/system ]] || fail '请在运行 systemd 的 Linux 服务器上执行。'
    for tool in curl sha256sum mktemp tar; do
        command -v "$tool" >/dev/null || fail "缺少 $tool，请先安装。"
    done
    elevate=()
    if (( EUID != 0 )) && [[ ${1:-} != --check ]]; then
        command -v sudo >/dev/null || fail '请使用 root 登录或安装 sudo。'
        elevate=(sudo)
    fi
    work=$(mktemp -d /var/tmp/xd-release.XXXXXXXX)
    trap 'rm -rf -- "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    cd "$work"
    printf 'x-download %s · 正在下载 Linux 网页版…\n' "$version"
    progress=(-sS)
    if [[ -t 2 ]]; then progress=(--progress-bar); fi
    curl -q -fL "${progress[@]}" --proto '=https' --tlsv1.2 --connect-timeout 15 --max-time 600 --retry 2 \
        "$base/$package" -o "$package" || fail '无法下载 GitHub 发布包，请检查网络或使用离线包。'
    printf '%s  %s\n' "$digest" "$package" | sha256sum --quiet -c - || fail '安装包 SHA-256 不匹配，没有执行安装。'
    tar --no-same-owner -xzf "$package"
    cd x-download-linux
    "${elevate[@]}" bash ./install-server.sh "$@"
)

# Keep terminal input separate from the pipe carrying this script.
if [[ $# == 0 && ! -t 0 ]]; then
    if ! ( : </dev/tty ) 2>/dev/null; then
        echo '请在交互式 SSH 终端中粘贴安装命令，或下载 get.sh 后指定参数运行。' >&2
        exit 1
    fi
    xd_bootstrap </dev/tty
else
    xd_bootstrap "$@"
fi
