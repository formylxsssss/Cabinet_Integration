"""Human-facing burst duration and repetition controls."""

import math
import tkinter as tk
from tkinter import ttk

from .burst_timing import calculate_burst
from .modes import TRIGGERS


class BurstTimingEditor(ttk.Frame):
    def __init__(self, parent, frequency, values):
        super().__init__(parent)
        self.frequency = frequency
        self.basis = "cycles"
        self.updating = False
        self.source = tk.StringVar(value=dict(TRIGGERS).get(values["BURS:TRIG:SOUR"], values["BURS:TRIG:SOUR"]))
        self.cycles = tk.StringVar(value=f"{float(values['BURS:NCYC']):.12g}")
        self.duration_ms = tk.StringVar()
        self.period = tk.StringVar(value=f"{float(values['BURS:INT:PER']):.12g}")
        self.preview = tk.StringVar()
        try:
            self.duration_ms.set(f"{float(self.cycles.get()) / float(frequency) * 1000:.12g}")
        except (ValueError, TypeError, ZeroDivisionError):
            self.duration_ms.set("")
        ttk.Label(self, text=f"按仪器已应用的波形频率换算：{frequency} Hz", style="Muted.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        fields = (("触发源", self.source), ("脉冲持续时长 (ms)", self.duration_ms),
                  ("重复周期 (s)", self.period), ("循环数 N（与时长联动）", self.cycles))
        for row, (text, variable) in enumerate(fields, 1):
            ttk.Label(self, text=text).grid(row=row, column=0, sticky="w", pady=5)
            widget = (ttk.Combobox(self, textvariable=variable, values=[name for _, name in TRIGGERS], state="readonly")
                      if variable is self.source else ttk.Entry(self, textvariable=variable))
            widget.grid(row=row, column=1, sticky="ew", padx=(12, 0))
            if variable is self.period:
                self.period_entry = widget
        self.columnconfigure(1, weight=1)
        self.preview_label = ttk.Label(self, textvariable=self.preview, wraplength=500)
        self.preview_label.grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 5))
        ttk.Label(self, text="持续时长指整段 N 周期信号的发射窗口，不是单个脉冲的脉宽。\n"
                  "N 取最近的完整周期，请以“实际发射时长”为准。重复周期为本次开始到下次开始。\n"
                  "外部/手动触发时，重复间隔由触发信号决定，不能设置固定周期或保证占空比。",
                  style="Muted.TLabel", wraplength=500).grid(row=6, column=0, columnspan=2, sticky="w")
        self.duration_ms.trace_add("write", lambda *_: self.changed("duration"))
        self.cycles.trace_add("write", lambda *_: self.changed("cycles"))
        self.period.trace_add("write", lambda *_: self.changed())
        self.source.trace_add("write", lambda *_: self.changed())
        self.changed()

    def trigger_source(self):
        return {name: code for code, name in TRIGGERS}.get(self.source.get())

    def timing(self):
        argument = {"duration_ms": self.duration_ms.get()} if self.basis == "duration" else {"cycles": self.cycles.get()}
        return calculate_burst(self.frequency, self.period.get(), self.trigger_source(), **argument)

    def changed(self, basis=None):
        if self.updating:
            return
        if basis:
            self.basis = basis
        self.period_entry.configure(state="normal" if self.trigger_source() == "INT" else "disabled")
        try:
            result = self.timing()
            self.updating = True
            try:
                if self.basis == "duration":
                    self.cycles.set(str(result.cycles))
                else:
                    self.duration_ms.set(f"{result.duration * 1000:.12g}")
            finally:
                self.updating = False
            text = f"实际发射时长：{result.duration * 1000:.10g} ms · {result.cycles} 个完整周期"
            rounded = not math.isclose(float(self.duration_ms.get()), result.duration * 1000, rel_tol=1e-9, abs_tol=1e-12)
            if rounded:
                text += f"\n请求 {self.duration_ms.get()} ms，已按最近整数周期换算。"
            if result.period is None:
                text += "\n每次触发发射一段；重复周期与占空比由外部/手动触发决定。"
            else:
                text += f"\n每 {result.period:.10g} s 发射一次 · 间歇 {(result.period - result.duration) * 1000:.10g} ms · 窗口占空比 {result.duty * 100:.6g}%"
            self.preview.set(text)
            self.preview_label.configure(foreground="#985000" if rounded else "#176548")
        except ValueError as error:
            self.preview.set(str(error))
            self.preview_label.configure(foreground="#a12d32")

    def command_values(self):
        result = self.timing()
        return {"BURS:TRIG:SOUR": self.trigger_source(), "BURS:NCYC": str(result.cycles),
                "BURS:INT:PER": str(result.period) if result.period is not None else self.period.get()}
