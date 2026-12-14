"""Create a backed-up updater for existing r3-r10 Kylin installs."""

import base64
import hashlib
import json
from pathlib import Path
import tarfile
import zlib

root = Path(__file__).resolve().parents[1]
names = ("main.py", "示波器通信进程.py", "instrument_control/scope_ui.py", "instrument_control/scope_process.py",
         "instrument_control/scope_usb.py", "instrument_control/session_log.py", "instrument_control/ui.py",
         "instrument_control/branding.py", "instrument_control/connections_ui.py",
         "instrument_control/resources.py", "instrument_control/shutdown.py", "instrument_control/visa_usb.py",
         "instrument_control/serial_scpi.py", "instrument_control/ata_l2b.py", "instrument_control/th9110_transport.py",
         "instrument_control/amplifier_ui.py", "instrument_control/amplifier_source_ui.py", "instrument_control/power_ui.py",
         "instrument_control/safety_ui.py", "instrument_control/signal_import_ui.py", "instrument_control/scope_recording.py",
         "彻底退出机柜控制.py", "安装修复.py", "安规测试仪使用说明.txt",
         "instrument_control/safety_workbench.py", "instrument_control/th9110_program.py",
         "instrument_control/th9110.py", "instrument_control/safety_simulator.py", "assets/tiandun-logo.png")
baseline = {name: [] for name in names}
for release in ("20261127-r3", "20261130-r4", "20261130-r5", "20261130-r6", "20261130-r7", "20261201-r8", "20261201-r9", "20261201-r10"):
    with tarfile.open(root / f"发布包/机柜控制-麒麟V10-x86_64-py38-{release}.tar.gz") as archive:
        for item in archive.getmembers():
            name = item.name.split("/", 1)[1]
            if name in names:
                data = archive.extractfile(item).read()
                if not name.endswith(".png"): data = data.replace(b"\r\n", b"\n")
                digest = hashlib.sha256(data).hexdigest()
                if digest not in baseline[name]: baseline[name].append(digest)
payload = {name: {"data": base64.b64encode(((root / name).read_bytes() if name.endswith(".png") else (root / name).read_bytes().replace(b"\r\n", b"\n"))).decode(),
                  "previous": baseline.get(name)} for name in names}
encoded = base64.b64encode(zlib.compress(json.dumps(payload).encode("utf-8"), 9)).decode()
template = '''#!/usr/bin/env python3
"""Update instrument communication code; no pip, APT, USB commands or permission changes."""
import argparse, base64, hashlib, json, os, shutil, sys, zlib
from datetime import datetime
from pathlib import Path

PAYLOAD = "__PAYLOAD__"

def apply_update(target):
    target = target.expanduser().resolve()
    if not (target / "main.py").is_file() or not (target / "instrument_control/theme.py").is_file():
        raise ValueError("未找到已安装的机柜控制；默认目录为 ~/.local/share/td-cabinet。")
    if sys.platform.startswith("linux"):
        if os.geteuid() == 0:
            raise RuntimeError("请以桌面登录用户运行补丁，不要加 sudo。")
        watched = {str(target / name) for name in ("启动器.py", "main.py", "示波器通信进程.py")}
        for process in Path("/proc").glob("[0-9]*"):
            if process.name == str(os.getpid()): continue
            try:
                args = set(process.joinpath("cmdline").read_bytes().decode("utf-8", "replace").split("\\0"))
                if args & watched:
                    raise RuntimeError(f"旧程序仍在运行（PID {process.name}）。请先退出；卡住时在系统监视器结束该进程，再运行补丁。")
            except OSError: pass
    payload = json.loads(zlib.decompress(base64.b64decode(PAYLOAD)))
    ready = {}
    for name, item in payload.items():
        data = base64.b64decode(item["data"])
        if name.endswith(".py"): compile(data, name, "exec")
        path = target / name
        if path.exists():
            current = path.read_bytes()
            if not name.endswith(".png"): current = current.replace(b"\\r\\n", b"\\n")
            digest = hashlib.sha256(current).hexdigest()
            if digest not in item["previous"] and current != data:
                raise ValueError(f"文件版本与补丁不匹配，未覆盖：{name}。请改用完整 r11 安装包。")
        ready[name] = data
    backup = target / ("scope-backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    backup.mkdir()
    installed = []
    try:
        for name, data in ready.items():
            destination = target / name
            if destination.exists():
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, saved)
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(destination.name + ".scope-update")
            temporary.write_bytes(data)
            os.replace(str(temporary), str(destination))
            installed.append(name)
    except Exception:
        for name in installed:
            destination = target / name
            saved = backup / name
            if saved.exists(): shutil.copy2(saved, destination)
            else: destination.unlink()
        raise
    print(f"机柜控制已更新：透明品牌图片适配的浅色顶栏和版本 1.2 显示，原文件备份：{backup}")
    print('启动：bash "$HOME/.local/share/td-cabinet/启动.sh"')
    print('通信日志：~/.local/state/td-cabinet/communication.log')

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="机柜控制 · 品牌图片与版本显示更新")
    parser.add_argument("--prefix", type=Path, default=Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "td-cabinet")
    args = parser.parse_args()
    try: apply_update(args.prefix)
    except Exception as error: raise SystemExit(f"补丁未完成：{error}")
'''
destination = root / "发布包/机柜控制更新补丁-20261201-r11.py"
destination.write_text(template.replace("__PAYLOAD__", encoded), encoding="utf-8")
print(f"{destination.name}: {destination.stat().st_size} bytes")
stop_tool = root / "发布包/彻底退出机柜控制.py"
stop_tool.write_bytes((root / stop_tool.name).read_bytes().replace(b"\r\n", b"\n"))
for path in (destination, stop_tool):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
