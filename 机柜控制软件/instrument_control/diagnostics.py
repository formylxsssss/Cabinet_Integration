"""Read-only environment report; never sends instrument commands."""

from ctypes.util import find_library
import importlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import sys


def collect_environment(scan=False):
    report = {"应用": "机柜控制", "系统": platform.system(), "架构": platform.machine(),
              "Python": platform.python_version(), "Python路径": sys.executable,
              "图形会话": "Windows 桌面" if sys.platform == "win32" else bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
              "USB后端": "NI-VISA（@ivi）" if sys.platform == "win32" else "PyVISA-py（@py）",
              "依赖": {}, "USB串口": [], "USB VISA": "未扫描（可用 --scan 只枚举，不发送控制指令）"}
    os_release = Path("/etc/os-release")
    if sys.platform.startswith("linux") and os_release.is_file():
        report["发行版"] = os_release.read_text(encoding="utf-8", errors="replace").strip()
    for distribution, module in (("PyVISA", "pyvisa"), ("PyVISA-py", "pyvisa_py"), ("pyserial", "serial"), ("PyUSB", "usb"), ("Pillow", "PIL.ImageTk")):
        try:
            importlib.import_module(module)
            report["依赖"][distribution] = metadata.version(distribution)
        except (ImportError, OSError, metadata.PackageNotFoundError) as error:
            report["依赖"][distribution] = ("Windows NI-VISA 路径无需安装" if sys.platform == "win32" and distribution in {"PyVISA-py", "PyUSB"} else "不可用：" + str(error))
    try:
        import tkinter
        report["Tk"] = str(tkinter.TkVersion)
    except (ImportError, OSError) as error:
        report["Tk"] = "不可用：" + str(error)
    report["libusb"] = find_library("usb-1.0") or "未找到系统 libusb-1.0（Windows NI-VISA 路径无需此库）"
    try:
        from serial.tools import list_ports
        report["USB串口"] = [{"端口": item.device, "说明": item.description,
                            "可读写": os.access(item.device, os.R_OK | os.W_OK) if sys.platform.startswith("linux") else "连接时确认"}
                           for item in list_ports.comports() if item.vid is not None or "USB" in item.hwid.upper()]
    except (ImportError, OSError) as error:
        report["USB串口"] = "枚举失败：" + str(error)
    if scan:
        try:
            from .visa_usb import list_usb
            report["USB VISA"] = list_usb()
        except Exception as error:
            report["USB VISA"] = "扫描失败：" + str(error)
    return report


def environment_text(scan=False):
    return json.dumps(collect_environment(scan), ensure_ascii=False, indent=2)
