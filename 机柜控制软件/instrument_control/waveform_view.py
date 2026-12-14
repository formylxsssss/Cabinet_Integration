"""Draw idealized single-channel waveforms from the editor settings."""

import math
import random
import tkinter as tk


NOISE = [random.Random(i).uniform(-1, 1) for i in range(241)]


class WaveformView(tk.Canvas):
    def __init__(self, parent, channel, settings):
        super().__init__(parent, height=132, background="#10253a", highlightthickness=0)
        self.settings = settings
        self.trace_color = "#55dfd0" if channel == 1 else "#ffcb72"
        self.redraw_job = None
        self.bind("<Configure>", self.schedule)

    def schedule(self, *_):
        if self.redraw_job is None:
            self.redraw_job = self.after_idle(self.draw)

    def draw(self):
        self.redraw_job = None
        self.delete("all")
        width, height = self.winfo_width(), self.winfo_height()
        if width < 100 or height < 80:
            return
        self.create_text(9, 10, text="波形示意", fill="#c7d8e7", anchor="w")
        try:
            wave, frequency, offset, phase, percent, samples, amplitude, unit = self.settings()
        except (ValueError, KeyError, ZeroDivisionError):
            self.create_text(width / 2, height / 2, text="请输入有效的波形参数", fill="#c7d8e7")
            return

        left, right, top, bottom = 14, width - 14, 25, height - 24
        center = (top + bottom) / 2
        peak = (bottom - top) * .39
        for index in range(9):
            x = left + (right - left) * index / 8
            self.create_line(x, top, x, bottom, fill="#294458")
        for y in (center - peak, center, center + peak):
            self.create_line(left, y, right, y, fill="#38586b", dash=(3, 3) if y == center else ())
        self.create_text(right, 10, text=f"{amplitude:g} {unit}  ·  偏置 {offset:g} V", fill="#c7d8e7", anchor="e")
        if wave == "CUSTOM" and not samples:
            self.create_text(width / 2, center, text="导入信号文件后预览", fill="#c7d8e7")
            return

        shift = -phase * frequency if wave == "PULS" else phase / 360
        duty = min(1, max(0, percent / 100))
        cycles = 2.12
        points = []
        for index in range(241):
            x = left + (right - left) * index / 240
            position = (cycles * index / 240 + shift) % 1
            if wave == "SIN":
                value = math.sin(2 * math.pi * position)
            elif wave in {"SQU", "PULS"}:
                value = 1 if position < duty else -1
            elif wave == "RAMP":
                value = (-1 + 2 * position / duty if position < duty else
                         1 - 2 * (position - duty) / (1 - duty))
            elif wave == "NOIS":
                value = NOISE[index]
            else:
                sample_pos = position * len(samples)
                before = int(sample_pos) % len(samples)
                weight = sample_pos - int(sample_pos)
                value = samples[before] * (1 - weight) + samples[(before + 1) % len(samples)] * weight
            points.extend((x, center - peak * value))
        self.create_line(points, fill=self.trace_color, width=2)
        if wave == "NOIS":
            return

        def time_x(periods):
            return left + (right - left) * periods / cycles

        first = (-shift) % 1
        if wave in {"SQU", "PULS"}:
            if duty > 0:
                self.create_line(time_x(first), top, time_x(first + duty), top, fill=self.trace_color, arrow="both")
            detail = f"高电平 {duty * 100:g}%"
        elif wave == "RAMP":
            detail = f"上升时间 {duty * 100:g}%"
        else:
            detail = f"相位 {phase:g}°"
        self.create_line(time_x(first), bottom + 3, time_x(first + 1), bottom + 3,
                         fill="#a8c2d8", arrow="both")
        period = 1 / frequency
        period_text = f"{period * 1e6:.4g} µs" if period < .001 else f"{period * 1000:.4g} ms" if period < 1 else f"{period:.4g} s"
        self.create_text(width / 2, height - 9, text=f"周期 {period_text}    ·    {detail}", fill="#dbe9f5")
