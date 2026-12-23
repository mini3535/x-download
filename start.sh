#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
for interpreter in .venv/bin/python python3 python3.12 python3.13 python3.14 python; do
  if command -v "$interpreter" >/dev/null && "$interpreter" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
    exec "$interpreter" scripts/bootstrap.py "$@"
  fi
done
echo '未找到 Python 3.12 或更高版本，请先安装后再启动。' >&2
exit 1
