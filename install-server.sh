#!/usr/bin/env bash
# Install the authenticated site from a checkout or a verified Linux release.
set -Eeuo pipefail
umask 022
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C.UTF-8
unset CDPATH BASH_ENV PYTHONPATH PYTHONHOME
root=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
linux=$root/deploy/linux
fail() { printf '安装已停止。%s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
x-download · Linux 服务器安装（Ubuntu 24.04 / Debian 12、13）
  sudo bash install-server.sh                 选择访问方式，可按提示启动并更新已停止的旧版
  sudo bash install-server.sh --proxy 域名[:端口]  使用已有 HTTPS 反代，不改现有网站
  sudo bash install-server.sh --local-port 端口  首次安装时设置本机端口，默认 18113
  sudo bash install-server.sh --direct 地址:端口  直接用 IPv4 或域名访问自选 HTTPS 端口
  sudo bash install-server.sh --funnel        免自有域名 HTTPS，需本人授权 Tailscale
  sudo bash install-server.sh --local         仅安装本机服务，无需 Nginx
  sudo bash install-server.sh --domain 域名   接入 HTTPS，也可用于首次安装后重试
  sudo bash install-server.sh --upgrade       升级已安装服务，保留账号和网站配置
  bash install-server.sh --check              只读检查，可与 --direct 地址:端口 或 --domain 域名合用
  bash install-server.sh --help               查看说明
交互选择 5 可自动申请、导入或自签证书。--direct 复用本站证书，缺少时生成自签证书。
自动申请公开证书时需提供联系邮箱并确认 Let's Encrypt 服务条款。
非交互签发可在 --domain 后加 --email 邮箱 --agree-tos（表示已阅读并同意条款）。
--domain 需要可用的 TCP 80、443。两个端口都被占用时选 5 → 1 → 3 使用 DNS 验证。不要开放回环端口。
升级或变更访问地址会重启服务，请先取回临时文件。
HELP
}
check=0
mode=''
domain=''
cert_args=()
local_port=''
while (( $# )); do
    case $1 in
        -h|--help) usage; exit 0 ;;
        --check) check=1 ;;
        --local) [[ -z $mode ]] || fail '请只选择一种访问方式。'; mode=local ;;
        --upgrade) [[ -z $mode ]] || fail '请单独使用 --upgrade。'; mode=upgrade ;;
        --funnel) [[ -z $mode ]] || fail '请只选择一种访问方式。'; mode=funnel ;;
        --proxy|--domain|--direct)
            [[ -z $mode && $# -ge 2 && -n ${2:-} ]] || fail '请提供访问地址，只能选择一种访问方式。'
            mode=${1#--}; domain=$2; shift ;;
        --local-port)
            [[ -z $local_port && $# -ge 2 && $2 =~ ^[1-9][0-9]{3,4}$ ]] || fail '请提供一个本机端口。'
            local_port=$2; shift ;;
        --email)
            [[ $# -ge 2 && -n ${2:-} ]] || fail '请在 --email 后提供联系邮箱。'
            cert_args+=(--email "$2"); shift ;;
        --agree-tos) cert_args+=(--agree-tos) ;;
        *) fail '未知参数。运行 bash install-server.sh --help 查看说明。' ;;
    esac
    shift
done
if (( ${#cert_args[@]} )) && [[ $mode != domain ]]; then fail '证书参数须与 --domain 一起使用。'; fi
if [[ $mode == funnel && $check == 1 ]]; then fail '--funnel 需要交互授权，请单独使用。'; fi
if [[ $mode == upgrade && $check == 1 ]]; then fail '请单独使用 --upgrade。'; fi
if [[ $mode == direct ]]; then
    [[ ${#domain} -le 259 && $domain =~ ^[A-Za-z0-9.-]+:[0-9]{4,5}$ ]] || fail '请提供地址和端口，例如 video.example.com:8443。'
elif [[ $mode == proxy ]]; then
    [[ ${#domain} -le 259 && $domain =~ ^[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || fail '请输入反代域名，可带端口。'
elif [[ -n $domain ]]; then
    [[ ${#domain} -le 253 && $domain =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]] || fail '域名不带协议、斜杠、路径或端口。'
fi
[[ $(uname -s) == Linux && -d /run/systemd/system && -r /etc/os-release ]] || fail '请在运行 systemd 的 Linux 服务器执行。'
# shellcheck source=/dev/null
. /etc/os-release
case "${ID:-}/${VERSION_ID:-}" in
    ubuntu/24.04|debian/12|debian/13) ;;
    *) fail '当前一键安装支持 Ubuntu 24.04、Debian 12 和 13。' ;;
esac
case $(uname -m) in x86_64|aarch64) ;; *) fail '需要 x86_64 或 ARM64 服务器。' ;; esac
for tool in apt-get dpkg-query systemctl flock; do command -v "$tool" >/dev/null || fail "缺少 $tool。"; done
if [[ -f $root/setup_server.py && ! -d $linux ]]; then
    linux=$root
    [[ -f $root/SHA256SUMS && ! -L $root/SHA256SUMS && -d $root/wheels && ! -L $root/wheels ]] || fail '离线安装包不完整，请重新解压。'
    (cd "$root" && sha256sum --quiet -c SHA256SUMS) || fail '离线安装包校验失败，未执行安装。'
fi
[[ -f $linux/setup_server.py && ! -L $linux/setup_server.py ]] || fail '缺少部署文件，请重新获取完整仓库或安装包。'
if (( !check )); then
    (( EUID == 0 )) || fail '请用 sudo bash install-server.sh 运行。'
    exec 9>/run/xd-invite-install.lock
    flock -n 9 || fail '另一项安装正在运行，请稍后重试。'
fi
if [[ ! -x /usr/bin/python3 ]]; then
    (( !check )) || fail '缺少系统 Python 3。正式安装时会自动安装。'
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends install python3
fi
args=()
if [[ -n $local_port ]]; then args+=(--local-port "$local_port"); fi
if (( check )); then args+=(--check); fi
if [[ $mode == local ]]; then args+=(--local); fi
if [[ $mode == upgrade ]]; then args+=(--upgrade); fi
if [[ $mode == funnel ]]; then args+=(--funnel); fi
if [[ -n $domain ]]; then args+=("--$mode" "$domain"); fi
exec /usr/bin/python3 -I -B "$linux/setup_server.py" "${args[@]}" "${cert_args[@]}"
