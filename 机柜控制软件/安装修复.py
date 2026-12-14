#!/usr/bin/env python3
"""Kylin x86_64/Python 3.8 offline installation without pip, venv or APT.

Copy this file into the old bundle's root to repair its installation.
Only that bundle's six pinned import-library wheels are unpacked.
"""

import argparse
import ctypes.util
import os
from pathlib import Path, PurePosixPath
import platform
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile

PACKAGES = {"pyvisa": "1.14.1", "pyvisa-py": "0.7.2", "pyserial": "3.5",
            "pyusb": "1.2.1", "pillow": "10.4.0", "typing-extensions": "4.13.2"}
BOOTSTRAP = '''from pathlib import Path
import sys
root = Path(__file__).resolve().parent
sys.path[:0] = [str(root / "vendor"), str(root)]
from main import main
main()
'''
LAUNCHER = '''#!/usr/bin/env bash
set -euo pipefail
app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_python=__PYTHON__
if [[ -n "${PYTHON:-}" ]]; then app_python="$PYTHON"; fi
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/td-cabinet"
mkdir -p -- "$state_dir"
cd -- "$app_dir"
exec "$app_python" -I -B -X utf8 "$app_dir/启动器.py" "$@" 2>>"$state_dir/startup.log"
'''


def source_root():
    script = Path(__file__).resolve()
    return script.parents[2] if script.parent.name == "linux" and script.parent.parent.name == "deploy" else script.parent


def desktop_quote(value):
    value = str(value).replace("%", "%%")
    for char in ("\\", '"', "`", "$"):
        value = value.replace(char, "\\" + char)
    return '"' + value + '"'


def select_wheels(directory, native_platform="manylinux_2_28_x86_64"):
    selected = {}
    for path in sorted(directory.glob("*.whl")):
        fields = path.name[:-4].split("-")
        if len(fields) != 5:
            continue
        name, version, python_tag, abi, platforms = fields
        name = name.lower().replace("_", "-")
        if PACKAGES.get(name) != version or not set(python_tag.split(".")).intersection({"py3", "py38", "cp38"}):
            continue
        if abi not in {"none", "cp38"} or platforms not in {"any", native_platform}:
            continue
        if name in selected:
            raise ValueError(f"存在重复依赖：{name}")
        selected[name] = path
    missing = set(PACKAGES) - set(selected)
    if missing:
        raise ValueError("离线依赖不完整或架构不匹配：" + "、".join(sorted(missing)))
    return list(selected.values())


def unpack_wheels(wheels, destination):
    destination = destination.resolve()
    for path in wheels:
        print(f"准备离线依赖：{path.name}", flush=True)
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad:
                raise ValueError(f"依赖文件损坏：{path.name} / {bad}")
            for item in archive.infolist():
                name = PurePosixPath(item.filename)
                if name.is_absolute() or ".." in name.parts or "\\" in item.filename or stat.S_ISLNK(item.external_attr >> 16):
                    raise ValueError("依赖包含非法路径或链接。")
                # These pinned import-library wheels have no .data scheme or
                # executable entry points; this is not a general pip replacement.
                if any(part.endswith(".data") for part in name.parts):
                    raise ValueError("依赖布局不适用于本软件的独立库目录。")
                output = destination.joinpath(*name.parts).resolve()
                if os.path.commonpath((str(destination), str(output))) != str(destination):
                    raise ValueError("依赖路径越出软件库目录。")
                if item.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                else:
                    output.parent.mkdir(parents=True, exist_ok=True)
                    if output.exists():
                        raise ValueError(f"离线依赖发生文件冲突：{name}")
                    with archive.open(item) as incoming, output.open("wb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing)


def main():
    parser = argparse.ArgumentParser(description="机柜控制 · 免 pip/venv 离线安装与修复")
    parser.add_argument("--prefix", type=Path, default=Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "td-cabinet")
    parser.add_argument("--offline", action="store_true", help="兼容原命令；本安装器始终只使用本地依赖")
    parser.add_argument("--wheel-dir", type=Path, help="安装包内的 wheels 文件夹")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("此安装器用于麒麟/Linux。Windows 请使用机柜控制.exe。")
    if os.geteuid() == 0:
        parser.error("请用桌面登录用户运行，不要 sudo；仅配置设备权限时使用 sudo。")
    if sys.version_info[:2] != (3, 8) or platform.machine().lower() not in {"x86_64", "amd64"} or struct.calcsize("P") != 8:
        parser.error("本离线包匹配 x86_64 / 64 位 Python 3.8；请用目标机的 python3.8 运行。")
    try:
        import tkinter
    except ImportError as error:
        parser.error(f"缺少系统 Tk：{error}；需要麒麟的 python3-tk。本安装器不需要 python3-pip 或 python3-venv。")
    if not ctypes.util.find_library("usb-1.0"):
        parser.error("缺少系统 libusb-1.0，请安装麒麟的 libusb-1.0-0。")
    libc, libc_version = platform.libc_ver()
    if libc == "glibc" and tuple(int(part) for part in libc_version.split(".")[:2]) < (2, 28):
        parser.error("当前离线 Pillow 需要 glibc 2.28 或以上。")
    source = source_root()
    wheels = select_wheels((args.wheel_dir or source / "wheels").resolve())
    target = args.prefix.expanduser().resolve()
    if target in {Path.home().resolve(), Path("/")} or any(char in str(target) for char in "\r\n"):
        parser.error("请指定独立的应用安装目录。")
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".td-vendor-", dir=str(target)) as temporary:
        staged = Path(temporary) / "vendor"
        staged.mkdir()
        unpack_wheels(wheels, staged)
        # Ignore system/user site-packages during validation. Tk and its native
        # module still come from the distribution's Python standard-library tree.
        subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c",
                        "import sys; sys.path.insert(0,sys.argv[1]); import tkinter,PIL.ImageTk,pyvisa,pyvisa_py,serial,usb; print('独立依赖检查通过。')",
                        str(staged)], check=True)
        if source != target:
            for name in ("instrument_control", "assets", "deploy", "tests"):
                shutil.copytree(source / name, target / name, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for name in ("main.py", "requirements.txt", "requirements-kylin.txt", "README.md", "麒麟V10安装说明.md", "安装.sh", "环境检查.sh"):
                shutil.copy2(source / name, target / name)
            worker = source / "示波器通信进程.py"
            if worker.is_file():
                shutil.copy2(worker, target / worker.name)
            stop_tool = source / "彻底退出机柜控制.py"
            if stop_tool.is_file():
                shutil.copy2(stop_tool, target / stop_tool.name)
            guide = source / "安规测试仪使用说明.txt"
            if guide.is_file():
                shutil.copy2(guide, target / guide.name)
        vendor = target / "vendor"
        backup = target / ("vendor.backup-" + uuid.uuid4().hex[:8])
        if vendor.exists():
            vendor.rename(backup)
        try:
            staged.rename(vendor)
        except OSError:
            if backup.exists(): backup.rename(vendor)
            raise
    (target / "安装修复.py").write_bytes(Path(__file__).read_bytes())
    (target / "deploy/linux/install.py").write_text('from pathlib import Path\nimport runpy\nrunpy.run_path(str(Path(__file__).resolve().parents[2] / "安装修复.py"), run_name="__main__")\n', encoding="utf-8")
    (target / "启动器.py").write_text(BOOTSTRAP, encoding="utf-8")
    (target / "启动.sh").write_text(LAUNCHER.replace("__PYTHON__", shlex.quote(sys.executable)), encoding="utf-8")
    for script in ("启动.sh", "安装.sh", "环境检查.sh"):
        (target / script).chmod(0o755)
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    applications = data_home / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    entry = ("[Desktop Entry]\nType=Application\nVersion=1.0\nName=机柜控制\n"
             "Comment=TD 仪器集中管理与数据采集\n"
             f"Exec={desktop_quote(target / '启动.sh')}\nIcon={target / 'assets/td-256.png'}\n"
             f"Path={target}\nTerminal=false\nCategories=Science;Engineering;\nStartupNotify=true\nStartupWMClass=TdCabinet\n")
    (applications / "td-cabinet.desktop").write_text(entry, encoding="utf-8")
    command = shutil.which("xdg-user-dir")
    if command:
        result = subprocess.run([command, "DESKTOP"], capture_output=True, text=True)
        desktop = Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None
        if desktop and desktop.is_dir() and desktop.resolve() != Path.home().resolve():
            shortcut = desktop / "机柜控制.desktop"
            shortcut.write_text(entry, encoding="utf-8")
            shortcut.chmod(0o755)
    print(f"\n安装完成：{target}\n未安装/修改系统 pip、venv 或 APT 软件。\n启动命令：\nbash {shlex.quote(str(target / '启动.sh'))}")
    print("如 USB 权限不足，按说明配置设备权限并重新登录。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        raise SystemExit(f"安装未完成：{error}\n请提供此处的具体错误，无需为此先运行 APT 依赖修复。")
