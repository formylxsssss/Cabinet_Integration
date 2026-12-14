#!/usr/bin/env bash
set -euo pipefail
if [[ "$EUID" -ne 0 ]]; then echo '使用 sudo bash deploy/linux/配置设备权限.sh "$USER"'; exit 1; fi
login_user="${1:-${SUDO_USER:-}}"
if [[ -z "$login_user" || "$login_user" == root ]] || ! id "$login_user" >/dev/null 2>&1; then
  echo "请指定实际桌面登录用户名，不要使用 root。"; exit 1
fi
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
getent group td-instruments >/dev/null || groupadd --system td-instruments
usermod -a -G td-instruments "$login_user"
install -m 0644 "$script_dir/70-td-cabinet.rules" /etc/udev/rules.d/70-td-cabinet.rules
udevadm control --reload-rules
echo "权限规则已安装。请注销并重新登录，再重新插接仪器和 USB 转串口。软件使用普通用户运行。"
