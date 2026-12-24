#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
app=/opt/xd-invite
conf=/etc/xd-invite/site.env
service=xd-invite.service
fail() { printf '%s\n' "$*" >&2; exit 1; }
usage() { printf '%s\n' 'sudo /opt/xd-invite/manage.sh {check|smoke|list|invite NAME [--hours 24]|disable NAME|enable NAME|reset NAME|nginx DOMAIN|origin DOMAIN|origin local}'; }
if [[ $# == 0 || $1 == help || $1 == --help ]]; then usage; exit 0; fi
[[ $EUID == 0 ]] || fail '请使用 sudo 运行。'
cd "$app"
[[ -r $conf ]] || fail '未找到站点配置。'
origin=$(sed -n 's/^XDOWNLOAD_ORIGIN=//p' "$conf")
[[ -n $origin ]] || fail '请检查 XDOWNLOAD_ORIGIN 配置。'
check() {
  local url=$1 host
  host=${url#*://}
  systemctl is-active --quiet "$service" || return 1
  curl -fsS --noproxy '*' --max-time 5 http://127.0.0.1:18113/readyz | grep -q '"mode":"invite"' || return 1
  [[ $(curl -sS --noproxy '*' --max-time 5 -o /dev/null -H "Host: $host" -w '%{http_code}' http://127.0.0.1:18113/api/me) == 401 ]] || return 1
  [[ $(curl -sS --noproxy '*' --max-time 5 -o /dev/null -H "Host: $host" -w '%{http_code}' http://127.0.0.1:18113/login) == 200 ]] || return 1
}
valid_domain() {
  [[ ${#1} -le 253 && $1 =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ ]] || fail '请输入小写域名，不含协议、路径或端口。'
}
case "$1" in
  invite|reset|list|enable|disable)
    exec runuser -u xd-invite -- env -i PATH=/usr/bin:/bin HOME=/var/cache/xd-invite PYTHONUTF8=1 XDOWNLOAD_DATA=/var/lib/xd-invite XDOWNLOAD_ORIGIN="$origin" "$app/.venv/bin/python" -B -m backend.accounts "$@" ;;
  smoke)
    exec runuser -u xd-invite -- env -i PATH="$PATH" PYTHONUTF8=1 "$app/.venv/bin/python" -B smoke.py ;;
  check)
    check "$origin" || fail '检查未通过。请查看 sudo journalctl -u xd-invite -n 60 --no-pager'
    printf '服务已启动，登录页正常，未登录访问已拒绝。当前站点 %s\n' "$origin" ;;
  nginx)
    [[ $# == 2 ]] || fail '请指定域名。'
    valid_domain "$2"
    sed "s/__DOMAIN__/$2/g" "$app/site.conf.in" ;;
  origin)
    [[ $# == 2 ]] || fail '请指定域名或 local。'
    if [[ $2 == local ]]; then new=http://127.0.0.1:18113; else valid_domain "$2"; new="https://$2"; fi
    if [[ $new == "$origin" ]]; then check "$origin"; exit; fi
    tmp=$(mktemp /etc/xd-invite/.env.XXXXXX)
    trap 'rm -f -- "$tmp"' EXIT
    sed "s|^XDOWNLOAD_ORIGIN=.*|XDOWNLOAD_ORIGIN=$new|" "$conf" > "$tmp"
    cp -p "$conf" "$conf.previous"
    mv -f "$tmp" "$conf"
    if systemctl restart "$service"; then
      for _ in {1..20}; do if check "$new" 2>/dev/null; then printf '已切换至 %s，请使用新站点签发邀请。\n' "$new"; exit 0; fi; sleep 1; done
    fi
    cp -p "$conf.previous" "$conf"; systemctl restart "$service"; fail '新站点检查未通过，已恢复原配置。' ;;
  *) usage; exit 2 ;;
esac
