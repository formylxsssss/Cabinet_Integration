#!/usr/bin/env bash
set -euo pipefail
app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
wheel_dir="${1:-$app_dir/wheels}"
mkdir -p -- "$wheel_dir"
echo "请在与目标相同 CPU 架构、Python 版本和兼容系统环境中运行。"
"${PYTHON:-python3}" -m pip download --only-binary=:all: --dest "$wheel_dir" 'pip<25.1' -r "$app_dir/requirements-kylin.txt"
echo "完成后复制 wheels 文件夹到目标机，用 bash 安装.sh --offline --wheel-dir 路径 安装。系统 Tk/libusb 等依赖仍需系统离线软件源。"
