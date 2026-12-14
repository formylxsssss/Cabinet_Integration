"""Shared product identity and bundled resources on Windows and Linux."""

from pathlib import Path
import sys
import tkinter as tk

APP_NAME = "机柜控制"
VERSION = "2026.12.1.4"
DISPLAY_VERSION = "1.2"
APP_ID = "td.cabinet.control"


def asset_path(name):
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / "assets" / name


def set_window_identity(root):
    root.title(APP_NAME)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass
    try:
        root._td_icon = tk.PhotoImage(master=root, file=str(asset_path("td-128.png")))
        root.iconphoto(True, root._td_icon)
        if sys.platform == "win32":
            root.iconbitmap(str(asset_path("td.ico")))
    except tk.TclError:
        pass
