"""Blue and white desktop theme, with fonts available on Kylin and Windows."""

import tkinter.font as tkfont
from tkinter import ttk

BACKGROUND = "#f2f5fa"
SURFACE = "#ffffff"
INK = "#162b46"
MUTED = "#64758b"
BLUE = "#2463eb"
NAVY = "#132d52"
BORDER = "#dce4ef"


def apply_theme(root):
    available = set(tkfont.families(root))
    candidates = ("Microsoft YaHei UI", "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "Noto Sans SC", "DejaVu Sans")
    family = next((name for name in candidates if name in available), "TkDefaultFont")
    root.configure(background=BACKGROUND)
    tkfont.Font(root=root, name="TkDefaultFont", exists=True).configure(family=family, size=10)
    root.option_add("*TCombobox*Listbox.font", (family, 10))
    root.option_add("*TCombobox*Listbox.background", SURFACE)
    root.option_add("*TCombobox*Listbox.selectBackground", BLUE)
    root.option_add("*TCombobox*Listbox.selectForeground", "white")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=SURFACE, foreground=INK, font=(family, 10), bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, troughcolor=BACKGROUND)
    style.configure("App.TFrame", background=BACKGROUND)
    style.configure("TFrame", background=SURFACE)
    style.configure("TLabel", background=SURFACE)
    style.configure("TButton", background="#edf3fd", foreground="#244674", borderwidth=1, relief="flat", padding=(10, 6))
    style.map("TButton", background=[("disabled", "#f1f3f6"), ("pressed", "#cfdef5"), ("active", "#e0eafb")],
              foreground=[("disabled", "#9aa7b8")], bordercolor=[("focus", BLUE)])
    style.configure("Primary.TButton", background=BLUE, foreground="white", bordercolor=BLUE)
    style.map("Primary.TButton", background=[("disabled", "#dce5f3"), ("pressed", "#1949b8"), ("active", "#1d55d1")],
              foreground=[("disabled", "#7c8fa9")], bordercolor=[("disabled", "#dce5f3"), ("!disabled", BLUE)])
    style.configure("TNotebook", background=BACKGROUND, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", background="#e7edf6", foreground="#5b6f8b", padding=(13, 9), borderwidth=0)
    style.map("TNotebook.Tab", background=[("selected", SURFACE), ("active", "#dce7f8")],
              foreground=[("selected", BLUE)], font=[("selected", (family, 10, "bold"))])
    style.configure("TLabelframe", background=SURFACE, bordercolor=BORDER, borderwidth=1, relief="solid")
    style.configure("TLabelframe.Label", background=SURFACE, foreground="#345781", font=(family, 10, "bold"))
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(name, fieldbackground="#f8faff", background="#edf3fd", bordercolor=BORDER, padding=5)
        style.map(name, fieldbackground=[("disabled", "#f0f3f7"), ("readonly", "#f8faff")],
                  foreground=[("disabled", "#96a3b5")], bordercolor=[("focus", BLUE)])
    style.configure("TCheckbutton", background=SURFACE, padding=(0, 3))
    style.configure("TRadiobutton", background=SURFACE, padding=(0, 3))
    style.configure("Title.TLabel", foreground=NAVY, font=(family, 20, "bold"))
    style.configure("Section.TLabel", foreground=NAVY, font=(family, 15, "bold"))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Readback.TLabel", foreground="#31557e", font=(family, 10))
    style.configure("State.TLabel", foreground="#294c77", font=(family, 10, "bold"))
    style.configure("OutputOn.TLabel", foreground="#a7620c", font=(family, 10, "bold"))
    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, rowheight=28, borderwidth=1)
    style.configure("Treeview.Heading", background="#edf3fd", foreground="#345781", font=(family, 10, "bold"), padding=(6, 7), relief="flat")
    style.map("Treeview", background=[("selected", "#e0eafb")], foreground=[("selected", "#174796")])
    style.configure("Vertical.TScrollbar", background="#c5d2e5", arrowcolor="#637994", borderwidth=0, arrowsize=12)
    style.map("Vertical.TScrollbar", background=[("active", "#9fb6d8")])
    return family
