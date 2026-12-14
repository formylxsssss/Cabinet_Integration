#!/usr/bin/env bash
set -euo pipefail
if [[ "$(uname -s)" != Linux ]]; then echo "仅用于麒麟/Linux。"; exit 1; fi
if command -v apt-get >/dev/null; then
  missing=()
  for package in python3 python3-tk libusb-1.0-0 fonts-noto-cjk; do
    package_status="$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)"
    if [[ "$package_status" != 'install ok installed' ]]; then missing+=("$package"); fi
  done
  if [[ ${#missing[@]} -eq 0 ]]; then
    echo "所需系统组件已安装，无需执行 APT，也不需要 pip/venv。"
    exit 0
  fi
  sudo apt-get update
  sudo apt-get install -y "${missing[@]}"
elif command -v dnf >/dev/null; then
  sudo dnf install -y python3 python3-tkinter libusb1 google-noto-sans-cjk-fonts
elif command -v yum >/dev/null; then
  sudo yum install -y python3 python3-tkinter libusb1 google-noto-sans-cjk-fonts
else
  echo "未识别包管理器，请安装 Python 3.8、Tk、libusb-1.0 及中文字体。无需 pip/venv。"
  exit 1
fi
