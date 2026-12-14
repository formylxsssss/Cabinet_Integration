#!/usr/bin/env bash
set -euo pipefail
app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_python="${app_dir}/.venv/bin/python3"
if [[ ! -x "$app_python" ]]; then app_python="${PYTHON:-python3}"; fi
export PYTHONUTF8=1
export PYTHONDONTWRITEBYTECODE=1
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/td-cabinet"
mkdir -p -- "$state_dir"
cd -- "$app_dir"
if [[ -d "$app_dir/vendor" ]]; then
  app_python="${PYTHON:-python3}"
  exec "$app_python" -I -B -X utf8 "$app_dir/启动器.py" "$@" 2>>"$state_dir/startup.log"
fi
exec "$app_python" "$app_dir/main.py" "$@" 2>>"$state_dir/startup.log"
