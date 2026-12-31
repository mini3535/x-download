#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C.UTF-8
unset BASH_ENV CDPATH PYTHONHOME PYTHONPATH
app=/opt/xd-invite
conf=/etc/xd-invite/site.env
service=xd-invite.service
fail() { printf '%s\n' "$*" >&2; exit 1; }
usage() {
  cat <<'HELP'
x-download 网页版管理
  x                         打开菜单，可查看登录网址和管理账号
  x url | status | logs     查看网址、服务状态或最近日志
  x start | stop | restart  启动、停止或重启服务
  x access | update         设置访问方式或更新网页版
  x cert | proxy            管理证书与续期、查看反代配置
  x test-access | restore   核对当前入口、恢复上次访问配置
  x wechat [ask|off|status]    视频号备用解析设置或查看当前模式
  x diagnose                检查平台 DNS 和 HTTPS 连接，不提交作品链接
  x init-admin              为没有账号的站点生成首次登录密码
  x create NAME | reset NAME    新建账号或重置现有账号的密码，随机密码仅显示一次
  x list | disable NAME | enable NAME | invite NAME [--hours 24]
  x check | smoke | nginx DOMAIN | origin DOMAIN | origin local
HELP
}
if [[ ${1:-} == help || ${1:-} == --help ]]; then usage; exit 0; fi
if (( EUID != 0 )); then
  [[ -x /usr/bin/sudo ]] || fail '请使用 root 运行。'
  exec /usr/bin/sudo -- "$app/manage.sh" "$@"
fi
cd "$app"
[[ -r $conf ]] || fail '未找到站点配置。'
origin=$(sed -n 's/^XDOWNLOAD_ORIGIN=//p' "$conf")
[[ -n $origin ]] || fail '请检查 XDOWNLOAD_ORIGIN 配置。'
local_port=$(sed -n 's/^XDOWNLOAD_LOCAL_PORT=//p' "$conf")
local_port=${local_port:-18113}
[[ $local_port =~ ^[1-9][0-9]{3,4}$ ]] && (( local_port >= 1024 && local_port <= 65535 )) || fail '请检查本机端口配置。'
export XDOWNLOAD_LOCAL_PORT="$local_port"
local_url=http://127.0.0.1:$local_port
is_direct() {
  grep -qx 'XDOWNLOAD_DIRECT_HTTPS=1' "$conf"
}
address() {
  if [[ $origin == "$local_url" ]]; then
    echo "当前仅供服务器本机测试  $local_url/login。选 1 设置 HTTPS。"
  else
    printf '登录网址  %s/login\n' "$origin"
    if [[ $origin == http://* ]]; then echo '⚠ 未加密的 HTTP 测试入口，只适合受信内网。'; fi
    if is_direct; then
      /usr/bin/python3 -I -B "$app/direct.py" info "${origin#https://}" || echo '请检查自定义端口证书。'
    fi
  fi
}
confirm() {
  local answer
  read -r -p "$1 [y/N]  " answer && [[ $answer == [yY] || $answer == yes ]]
}
accounts() {
  local choice name action
  "$app/manage.sh" list || return 1
  printf '%s\n' '  1  新建账号并生成密码' '  2  重置密码' '  3  停用账号' '  4  启用账号' '  5  生成一次性设密链接' '  0  返回'
  read -r -p '请选择  ' choice || return 0
  case $choice in
    1) action=create ;;
    2) action=reset ;;
    3) action=disable ;;
    4) action=enable ;;
    5) action=invite ;;
    *) return 0 ;;
  esac
  read -r -p '账号（3–32 位英文、数字、点、短横线或下划线）  ' name || return 0
  [[ -n $name ]] || return 0
  if [[ $action == reset ]]; then confirm '原密码将失效，所有设备都会退出。确认重置？' || return 0; fi
  if [[ $action == disable ]]; then confirm '确认停用账号并注销登录？' || return 0; fi
  "$app/manage.sh" "$action" "$name"
}
menu() {
  local choice state action
  while true; do
    state=已停止
    if systemctl is-active --quiet "$service"; then state=运行中; fi
    printf '\n  x-download  ·  %s\n' "$state"
    address
    printf '%s\n' '  1  设置访问方式      2  账号与密码' '  3  查看状态          4  最近日志' \
      '  5  启动服务          6  停止服务' '  7  重启服务          8  更新网页版' \
      '  9  视频号解析设置   10  检查平台网络' ' 11  证书与自动续期   12  检测访问状态' '  0  退出菜单'
    read -r -p '请选择  ' choice || return 0
    case $choice in
      1) action=access ;;
      2) accounts || echo '账号操作未完成，请检查上方提示。'; continue ;;
      3) action=status ;;
      4) action=logs ;;
      5) action=start ;;
      6|7|8)
        confirm '操作可能中断录制并清理临时文件，确认继续？' || continue
        case $choice in 6) action=stop ;; 7) action=restart ;; 8) action=update ;; esac ;;
      9) action=wechat ;;
      10) action=diagnose ;;
      11) action=cert ;;
      12) action=test-access ;;
      0|'') return 0 ;;
      *) echo '请输入 0 到 12。'; continue ;;
    esac
    "$app/manage.sh" "$action" || echo '操作未完成，请检查上方提示。'
    if [[ $action == access || $action == update ]]; then exec "$app/manage.sh" menu; fi
  done
}
check_local() {
  local url=$1 host
  host=${url#*://}
  systemctl is-active --quiet "$service" || return 1
  curl -q -fsS --noproxy '*' --max-time 5 "$local_url/readyz" | grep -q '"mode":"invite"' || return 1
  [[ $(curl -q -sS --noproxy '*' --max-time 5 -o /dev/null -H "Host: $host" -w '%{http_code}' "$local_url/api/me") == 401 ]] || return 1
  [[ $(curl -q -sS --noproxy '*' --max-time 5 -o /dev/null -H "Host: $host" -w '%{http_code}' "$local_url/login") == 200 ]] || return 1
}
check_direct() {
  if is_direct; then
    /usr/bin/python3 -I -B "$app/direct.py" check "${1#https://}" || return 1
  elif [[ $1 == http://* && $1 != "$local_url" ]]; then
    local bind
    bind=$(sed -n 's/^XDOWNLOAD_HTTP_BIND=//p' "$conf")
    /usr/bin/python3 -I -B "$app/direct.py" http-check "${1#http://}@$bind" || return 1
  fi
}
check() {
  check_local "$1" && check_direct "$1"
}
wait_for_service() {
  # ASGI startup opens the optional TLS socket before the loopback listener.
  # Once local checks pass, a TLS mismatch is final for this process.
  for _ in {1..25}; do
    if check_local "$1" 2>/dev/null; then check_direct "$1"; return; fi
    sleep 1
  done
  return 1
}
manual_start() {
  local detail
  if detail=$(systemctl "$1" "$service" 2>&1); then return 0; fi
  # Several deliberate mode changes can exhaust systemd's burst even if
  # every start succeeded. Retry only that case once, never a crash loop.
  if [[ $(systemctl show "$service" -p Result --value) == start-limit-hit &&
        $(systemctl show "$service" -p NRestarts --value) == 0 ]]; then
    echo '短时间内多次手动切换，正在重新启动服务。'
    systemctl reset-failed "$service" && systemctl start "$service"
    return $?
  fi
  printf '%s\n' "$detail" >&2
  return 1
}
restore_config() {
  trap - HUP INT TERM
  cp -p "$conf.previous" "$tmp"
  mv -f "$tmp" "$conf"
  if manual_start restart && wait_for_service "$origin"; then
    fail '切换未完成，已恢复原配置，原服务检查通过。'
  fi
  fail '已恢复原配置，但服务未就绪。请查看 sudo journalctl -u xd-invite -n 60 --no-pager。'
}
wechat_status() {
  local flag ask
  flag=$(sed -n 's/^XDOWNLOAD_WECHAT_PUBLIC=//p' "$conf")
  ask=$(sed -n 's/^XDOWNLOAD_WECHAT_ASK=//p' "$conf")
  case ${flag,,} in
    1|on|yes|true) current=ask; echo '视频号  逐条确认 MTO（旧版自动模式已停用）' ;;
    0|'')
      if [[ $ask == 1 ]]; then current=ask; echo '视频号  逐条确认 MTO'
      else current=off; echo '视频号  仅微信官方预览'; fi ;;
    *) current=off; echo '视频号  仅微信官方预览' ;;
  esac
}
wechat() {
  local mode=${1:-} choice flag=0 ask=0 state current
  wechat_status
  [[ $mode != status ]] || return 0
  echo '微信仅提供作品信息时，经用户逐条同意，可把去参短链发给 MTO（v.mtotech.com），由腾讯元宝处理。服务可能记录链接和服务器 IP，不发送账号或 Cookie。'
  if [[ -z $mode ]]; then
    printf '%s\n' '  1  逐条确认 MTO' '  2  仅微信官方预览' '  0  返回'
    read -r -p '请选择  ' choice || return 0
    case $choice in 1) mode=ask ;; 2) mode=off ;; *) return 0 ;; esac
    [[ $mode == "$current" ]] || confirm '切换会重启运行中的服务并清理临时任务，确认继续？' || return 0
  fi
  case $mode in
    ask) ask=1 ;;
    on) echo '已取消自动模式。兼容旧命令，改为逐条确认 MTO。'; mode=ask; ask=1 ;;
    off) ;;
    *) fail '请使用 x wechat ask、off 或 status。' ;;
  esac
  if [[ $mode == "$current" ]]; then echo '设置未变，无需重启。'; return 0; fi
  exec 9>/run/xd-invite-install.lock
  flock -n 9 || fail '另一项安装或设置正在运行，请稍后重试。'
  state=$(systemctl show "$service" -p ActiveState --value)
  [[ $state == active || $state == inactive ]] || fail '服务状态异常或正在切换，请稍后重试。'
  tmp=$(mktemp /etc/xd-invite/.env.XXXXXX)
  trap 'rm -f -- "$tmp"' EXIT
  sed -e '/^XDOWNLOAD_WECHAT_PUBLIC=/d' -e '/^XDOWNLOAD_WECHAT_ASK=/d' "$conf" > "$tmp"
  printf '%s\n' "XDOWNLOAD_WECHAT_PUBLIC=$flag" "XDOWNLOAD_WECHAT_ASK=$ask" >> "$tmp"
  cp -p "$conf" "$conf.previous"
  if [[ $state == active ]]; then trap restore_config HUP INT TERM; fi
  mv -f "$tmp" "$conf"
  if [[ $state == active ]]; then
    if ! manual_start restart || ! wait_for_service "$origin"; then restore_config; fi
    trap - HUP INT TERM
    echo '设置已生效，请刷新网页。'
  else
    echo '已保存设置，服务仍处于停止状态。'
  fi
  wechat_status
}
valid_domain() {
  [[ ${#1} -le 253 && $1 =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ ]] || fail '请输入小写域名，不含协议、路径或端口。'
}
case "${1:-menu}" in
  menu) menu ;;
  wechat)
    [[ $# -le 2 ]] || fail '请使用 x wechat 查看选项。'
    wechat "${2:-}" ;;
  diagnose)
    wechat_status
    exec runuser -u xd-invite -- env -i PATH="$PATH" PYTHONUTF8=1 "$app/.venv/bin/python" -B -m backend.diagnostics "$current" ;;
  url) address ;;
  status) systemctl status "$service" --no-pager -n 5 || [[ $? == 3 ]] ;;
  logs) journalctl -u "$service" -n 60 --no-pager ;;
  stop) systemctl stop "$service"; echo '服务已停止。' ;;
  start|restart)
    manual_start "$1"
    if wait_for_service "$origin"; then echo '服务已启动。'; address; exit 0; fi
    fail '服务未就绪，请查看日志。' ;;
  cert|proxy|test-access|restore|cert-maintain)
    case $1 in
      cert) action=cert ;;
      proxy) action=guide ;;
      test-access) action=verify ;;
      restore) action=restore ;;
      cert-maintain) action=maintain ;;
    esac
    exec 9>/run/xd-invite-install.lock
    if ! flock -n 9; then
        if [[ $action == maintain ]]; then echo '正在维护，下一轮再检查证书。'; exit 0; fi
        fail '正在安装或维护，请稍后重试。'
    fi
    exec /usr/bin/python3 -I -B "$app/setup_server.py" --manage "$action" ;;
  access)
    umask 022
    exec 9>/run/xd-invite-install.lock
    flock -n 9 || fail '另一项安装正在运行，请稍后重试。'
    exec /usr/bin/python3 -I -B "$app/setup_server.py" --access ;;
  update)
    updater=$(mktemp /var/tmp/xd-update.XXXXXXXX)
    trap 'rm -f -- "$updater"' EXIT
    curl -q -fsSL --proto '=https' --tlsv1.2 --retry 2 --connect-timeout 15 --max-time 90 \
      https://raw.githubusercontent.com/mini3535/x-download/main/get.sh -o "$updater"
    [[ -s $updater ]] || fail '未能下载更新程序。'
    bash "$updater" --upgrade ;;
  init-admin|create|invite|reset|list|enable|disable)
    http_bind=$(sed -n 's/^XDOWNLOAD_HTTP_BIND=//p' "$conf")
    exec runuser -u xd-invite -- env -i XDOWNLOAD_LOCAL_PORT="$local_port" XDOWNLOAD_HTTP_BIND="$http_bind" PATH=/usr/bin:/bin HOME=/var/cache/xd-invite PYTHONUTF8=1 XDOWNLOAD_DATA=/var/lib/xd-invite XDOWNLOAD_ORIGIN="$origin" "$app/.venv/bin/python" -B -m backend.accounts "$@" ;;
  smoke)
    exec runuser -u xd-invite -- env -i PATH="$PATH" PYTHONUTF8=1 "$app/.venv/bin/python" -B smoke.py ;;
  check-local) check_local "$origin" ;;
  check)
    check "$origin" || fail '检查未通过。请查看 sudo journalctl -u xd-invite -n 60 --no-pager'
    printf '服务已启动，登录页正常，未登录访问已拒绝。当前站点 %s\n' "$origin" ;;
  nginx)
    [[ $# == 2 ]] || fail '请指定域名。'
    valid_domain "$2"
    sed -e "s/__DOMAIN__/$2/g" -e "s/:18113;/:$local_port;/" "$app/site.conf.in" ;;
  origin|proxy-origin|http-origin)
    [[ $# == 2 ]] || fail '请指定域名、已配置的自定义 HTTPS 地址或 local。'
    if [[ $1 == http-origin ]]; then
      /usr/bin/python3 -I -B "$app/direct.py" http-validate "$2"
      new="http://${2%@*}"
      bind=${2##*@}
    elif [[ $1 == proxy-origin ]]; then
      [[ $2 == *:* ]] || fail '请指定反代的域名和 HTTPS 端口。'
      valid_domain "${2%:*}"
      number=${2##*:}
      [[ $number =~ ^[1-9][0-9]{3,4}$ ]] && (( number >= 1024 && number <= 65535 )) || fail '反代端口无效。'
      new="https://$2"
    elif [[ $2 == local ]]; then
      new=$local_url
    elif [[ $2 == *:* ]]; then
      /usr/bin/python3 -I -B "$app/direct.py" validate "$2"
      new="https://$2"
    else
      valid_domain "$2"; new="https://$2"
    fi
    if [[ $new == "$origin" ]]; then check "$origin"; exit; fi
    tmp=$(mktemp /etc/xd-invite/.env.XXXXXX)
    trap 'rm -f -- "$tmp"' EXIT
    sed -e '/^XDOWNLOAD_HTTP_BIND=/d' -e '/^XDOWNLOAD_DIRECT_HTTPS=/d' -e "s|^XDOWNLOAD_ORIGIN=.*|XDOWNLOAD_ORIGIN=$new|" "$conf" > "$tmp"
    if [[ $1 == http-origin ]]; then printf '%s\n' "XDOWNLOAD_HTTP_BIND=$bind" >> "$tmp"; fi
    if [[ $1 == origin && $new == https://*:* ]]; then printf '%s\n' 'XDOWNLOAD_DIRECT_HTTPS=1' >> "$tmp"; fi
    cp -p "$conf" "$conf.previous"
    trap restore_config HUP INT TERM
    mv -f "$tmp" "$conf"
    if manual_start restart && wait_for_service "$new"; then
      trap - HUP INT TERM
      printf '已切换至 %s。\n' "$new"
      exit 0
    fi
    restore_config ;;
  *) usage; exit 2 ;;
esac
