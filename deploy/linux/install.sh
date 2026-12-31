#!/usr/bin/env bash
# Only --upgrade may replace the application of an existing compatible service.
set -Eeuo pipefail
umask 022
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd "$base"
app=/opt/xd-invite
unit=/etc/systemd/system/xd-invite.service
conf=/etc/xd-invite
user=xd-invite
fail() { printf '安装已停止。%s\n' "$*" >&2; exit 1; }
mode=${1:---check}
local_port=${2:-18113}
[[ $local_port =~ ^[1-9][0-9]{3,4}$ ]] && (( local_port >= 1024 && local_port <= 65535 )) || fail '本机端口范围为 1024–65535。'
[[ $# -le 1 || ( $# == 2 && $mode == --install ) ]] || fail '只接受一个参数。'
case "$mode" in
  --help|-h) echo 'bash install.sh --check   或   sudo bash install.sh --install   或   sudo bash install.sh --upgrade'; exit 0 ;;
  --check|--install|--upgrade) ;;
  *) fail '请使用 --check 检查、--install 安装或 --upgrade 升级。' ;;
esac
[[ $(uname -s) == Linux ]] || fail '本安装包仅用于 Linux。'
[[ -d /run/systemd/system ]] || fail '需要运行中的 systemd。'
if [[ "$mode" != --check && $EUID != 0 ]]; then fail '安装或升级需使用 sudo。'; fi
for tool in sha256sum systemctl runuser useradd userdel getent curl ffmpeg install mktemp python3 id; do
  command -v "$tool" >/dev/null || fail "未找到 $tool。请先安装说明中的系统依赖。"
done
sha256sum --quiet -c SHA256SUMS || fail '文件校验未通过，请重新解压原始安装包。'
if [[ "$mode" == --upgrade ]]; then
  exec 9>/run/xd-invite-install.lock
  flock -n 9 || fail '另一项安装正在运行，请稍后重试。'
  exec /usr/bin/python3 -I -B "$base/setup_server.py" --upgrade
fi
python3 -I -B - "$local_port" <<'PY'
import sys, pathlib, socket, platform, shutil, sqlite3, ssl, venv, ensurepip
if platform.machine() not in ("x86_64", "aarch64") or platform.python_implementation() != "CPython":raise SystemExit("需要 x86_64 或 aarch64 的 CPython。")
if not (3,11) <= sys.version_info[:2] <= (3,13):
    raise SystemExit('使用 Python 3.11 至 3.13，推荐 Ubuntu 24.04 自带的 Python 3.12。')
if shutil.disk_usage('/var').free<4*1024**3:raise SystemExit('/var 至少需要 4 GiB 可用空间，建议使用独立的数据盘。')
with socket.socket() as sock:
    try:
        # Match the wizard and the service. Closed connections may still be in TIME_WAIT.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('127.0.0.1',int(sys.argv[1])))
    except OSError:raise SystemExit(f'本地端口 {sys.argv[1]} 已占用。请先确认是否已经安装。')
for root in ('backend','web','wheels'):
    if pathlib.Path(root).is_symlink() or any(p.is_symlink() for p in pathlib.Path(root).rglob('*')):raise SystemExit('安装包中不允许符号链接。')
print('Python',sys.version.split()[0],'，系统依赖、端口和文件校验已通过。')
PY
for path in "$app" "$unit" "$conf" /var/lib/xd-invite /var/cache/xd-invite; do
  [[ ! -e "$path" && ! -L "$path" ]] || fail "已存在 $path。首次安装程序不会覆盖它。"
done
if getent passwd "$user" >/dev/null || getent group "$user" >/dev/null || systemctl cat xd-invite.service >/dev/null 2>&1; then fail '已有同名用户、组或服务，请先核对原安装。'; fi
[[ -d /opt && -d /etc/systemd/system ]] || fail '未找到 /opt 或 /etc/systemd/system。'
[[ -d wheels ]] || fail '未找到依赖目录，请使用完整的安装包。'
[[ $mode == --install ]] || { echo '检查完成，未创建账号、服务或目录。'; exit 0; }
# The app tree is fresh and root-owned. Only the empty virtual environment is writable during setup.
# Dependencies install from local hash-checked wheels. Registration is delayed until imports pass.
created_app=0
created_user=0
registered=0
# shellcheck disable=SC2329
cleanup() {
  local rc=$?
  if (( rc != 0 )); then
    if (( registered == 0 )); then
      if (( created_app )); then rm -rf -- /opt/xd-invite; fi
      if (( created_user )); then userdel "$user" || true; fi
      echo '已停止安装。请检查上述提示后重试。' >&2
    else
      echo '已保留配置和数据。请检查 sudo journalctl -u xd-invite -n 60 --no-pager。' >&2
    fi
  fi
}
trap cleanup EXIT
mkdir -m 0755 "$app"
created_app=1
useradd --system --user-group --home-dir /var/lib/xd-invite --no-create-home --shell /usr/sbin/nologin "$user"
created_user=1
cp -R backend web wheels "$app/"
install -m 0755 manage.sh "$app/manage.sh"
install -m 0644 site.conf.in requirements.txt smoke.py setup_server.py funnel.py direct.py access.py certificates.py xd-invite-cert.timer xd-invite-cert.service "$app/"
chown -R root:root "$app"
chmod -R u=rwX,go=rX "$app"
install -d -m 0700 -o "$user" -g "$user" "$app/.venv"
cd "$app"
runuser -u "$user" -- env -i HOME="$app/.venv" PATH="$PATH" PYTHONUTF8=1 bash -eu -c '
  python3 -I -m venv .venv
  .venv/bin/python -I -m pip --disable-pip-version-check install --quiet --no-cache-dir --no-index --find-links=./wheels --only-binary=:all: --require-hashes -r requirements.txt
  .venv/bin/python -I -m pip check
  .venv/bin/python -B -c "import fastapi, uvicorn, argon2, httpx, yaml, sniffio, sqlite3, h11; from backend.invite_app import create_app; from backend.ffmpeg import ffmpeg_path; assert ffmpeg_path()"
'
chown -Rh root:root "$app/.venv"
chmod -R u=rwX,go=rX "$app/.venv"
rm -rf -- "$app/wheels"
runuser -u "$user" -- env -i PATH="$PATH" PYTHONUTF8=1 "$app/.venv/bin/python" -B smoke.py
registered=1
install -d -m 0750 -o root -g root "$conf"
install -d -m 0700 -o "$user" -g "$user" /var/lib/xd-invite /var/cache/xd-invite
printf '%s\n' "XDOWNLOAD_ORIGIN=http://127.0.0.1:$local_port" "XDOWNLOAD_LOCAL_PORT=$local_port" 'XDOWNLOAD_WECHAT_PUBLIC=0' 'XDOWNLOAD_WECHAT_ASK=1' > "$conf/site.env"
chmod 0600 "$conf/site.env"
sed "s/--port 18113 /--port $local_port /" "$base/xd-invite.service" > "$unit"
chmod 0644 "$unit"
systemctl daemon-reload
systemctl enable --now xd-invite.service
for _ in {1..35}; do
  if "$app/manage.sh" check >/dev/null 2>&1; then
    printf '%s\n' '应用服务已启动，登录检查通过。'
    exit 0
  fi
  sleep 1
done
fail '服务未通过就绪检查。'
