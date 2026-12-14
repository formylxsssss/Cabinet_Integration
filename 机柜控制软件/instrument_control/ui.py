"""Desktop UI for the cabinet instruments."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
from pathlib import Path
from queue import Empty, SimpleQueue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageTk

from .dg4202 import (COUPLED_PARAMETERS, DG4202, SHAPE_PARAMETERS, USB_PRODUCT_ID, Settings,
                      SyncSettings, WAVES, val)
from .signal_import_ui import SignalImportDialog
from .modes import MODES
from .burst_timing_ui import BurstTimingEditor
from .scope_ui import ScopePane
from .connections_ui import ConnectionsPane
from .amplifier_ui import AmplifierPane
from .power_ui import PowerPane
from .safety_workbench import SafetyPane
from .simulator import Simulator
from .visa_usb import UsbVisa, list_usb
from .waveform_view import WaveformView
from .file_playback import time_text, validate_playback
from .branding import APP_NAME, DISPLAY_VERSION, asset_path, set_window_identity
from .theme import apply_theme, BACKGROUND, NAVY
from .session_log import communication_log
from .shutdown import Shutdown, queue_cleanup, arm_exit_fallback


LOAD_NAMES = {"INF": "高阻", "50": "50 Ω"}
WAVE_NAMES = {code: spec[0] for code, spec in WAVES.items()}
WAVE_CODES = {name: code for code, name in WAVE_NAMES.items()}
LOAD_CODES = {name: code for code, name in LOAD_NAMES.items()}
FREQUENCY_UNITS = {"Hz": 1, "kHz": 1e3, "MHz": 1e6}
AMPLITUDE_UNITS = {"VPP": "Vpp", "VRMS": "Vrms", "DBM": "dBm"}
AMPLITUDE_CODES = {value: key for key, value in AMPLITUDE_UNITS.items()}


def display_frequency(text):
    try:
        hz = float(text)
    except ValueError:
        return "—"
    for unit, scale in reversed(FREQUENCY_UNITS.items()):
        if hz >= scale or unit == "Hz":
            return f"{hz / scale:.10g} {unit}"


def display_value(text):
    try:
        return f"{float(text):.8g}"
    except ValueError:
        return "—"


def summary(state):
    wave = "任意波形" if state.wave == "USER" else WAVE_NAMES.get(state.wave, state.wave)
    load = LOAD_NAMES.get(state.load, f"{state.load} Ω")
    last_value = display_value(state.phase)
    phase = "" if state.phase == "DEF" else (
        f"  ·  延时 {last_value} s" if state.wave == "PULS" else f"  ·  相位 {last_value}°"
    )
    unit = AMPLITUDE_UNITS.get(state.unit, state.unit)
    extra = ""
    if state.shape_percent is not None:
        extra = f"\n{SHAPE_PARAMETERS[state.wave][0]} {display_value(state.shape_percent)}%"
        if state.pulse_width is not None:
            extra += f"  ·  脉宽 {float(state.pulse_width) * 1e6:.6g} µs"
    if state.mode != "CW":
        extra += f"\n模式 {MODES.get(state.mode, (state.mode,))[0]}"
        if state.mode == "BURS" and state.burst_source == "INT":
            extra += f" · 每 {display_value(state.burst_period)} s 触发 · {display_value(state.burst_cycles)} 周期/次"
    return (f"{wave}  ·  {display_frequency(state.frequency)}  ·  {display_value(state.amplitude)} {unit}"
            f"\n偏置 {display_value(state.offset)} V  ·  负载 {load}{phase}{extra}")


class ChannelPanel(ttk.LabelFrame):
    def __init__(self, parent, channel, application):
        super().__init__(parent, text=f"CH{channel}", padding=(14, 10))
        self.channel = channel
        self.app = application
        self.state = None
        self.sample_file = None
        self.sample_points = None
        self.imported_signal = None
        self.playback_period = None
        self.sample_use_rate = True
        self.dirty = False
        self.loading = False
        self.last_read = ""
        self.wave = tk.StringVar(value="正弦波")
        self.frequency = tk.StringVar(value="1")
        self.frequency_unit = tk.StringVar(value="kHz")
        self.amplitude = tk.StringVar(value="0.1")
        self.amplitude_unit = tk.StringVar(value="Vpp")
        self.offset = tk.StringVar(value="0")
        self.phase = tk.StringVar(value="0")
        self.load = tk.StringVar(value="高阻")
        self.custom_load = tk.StringVar(value="10000")
        self.shape_percent = tk.StringVar(value="50")
        self.shape_label = tk.StringVar()
        self.phase_label = tk.StringVar(value="起始相位")
        self.phase_unit = tk.StringVar(value="°")
        self.sample_name = tk.StringVar(value="RAW · RAF · WAV · CSV · TXT")
        self.readback = tk.StringVar(value="等待仪器回读")
        self.output_label = tk.StringVar(value="输出 · 未知")

        self.columnconfigure(1, weight=1)
        self.badge = ttk.Label(self, textvariable=self.output_label, style="State.TLabel")
        self.badge.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.choice("波形", self.wave, list(WAVE_CODES), 1, span=2)
        self.frequency_field = self.entry("频率", self.frequency, 2)
        self.frequency_choice = ttk.Combobox(self, textvariable=self.frequency_unit,
                                             values=list(FREQUENCY_UNITS), state="readonly", width=5)
        self.frequency_choice.grid(row=2, column=2, sticky="ew", padx=(6, 0))
        self.entry("幅度", self.amplitude, 3)
        ttk.Combobox(self, textvariable=self.amplitude_unit, values=list(AMPLITUDE_CODES), state="readonly", width=5
                     ).grid(row=3, column=2, sticky="ew", padx=(6, 0))
        self.entry("直流偏置", self.offset, 4, "V")
        self.phase_field = self.entry(self.phase_label, self.phase, 5)
        ttk.Label(self, textvariable=self.phase_unit).grid(row=5, column=2, sticky="w", padx=8)
        ttk.Label(self, text="负载 (Ω)").grid(row=6, column=0, sticky="w", pady=4)
        load_area = ttk.Frame(self)
        load_area.grid(row=6, column=1, columnspan=2, sticky="ew")
        load_area.columnconfigure(0, weight=1)
        ttk.Combobox(load_area, textvariable=self.load, values=[*LOAD_CODES, "自定义"],
                     state="readonly", width=9).grid(row=0, column=0, sticky="ew")
        self.custom_load_area = ttk.Frame(load_area)
        self.custom_load_area.grid(row=0, column=1, padx=(6, 0))
        self.custom_load_entry = ttk.Entry(self.custom_load_area, textvariable=self.custom_load, width=8)
        self.custom_load_entry.pack(side="left")
        ttk.Label(self.custom_load_area, text="Ω").pack(side="left", padx=(4, 0))
        self.load.trace_add("write", self.update_load_fields)
        self.update_load_fields()
        self.shape_widgets = (
            ttk.Label(self, textvariable=self.shape_label),
            ttk.Entry(self, textvariable=self.shape_percent, width=11),
            ttk.Label(self, text="%"),
        )
        self.rowconfigure(7, minsize=29)
        for column, widget in enumerate(self.shape_widgets):
            widget.grid(row=7, column=column, sticky="ew" if column == 1 else "w", pady=3)
        self.samples = ttk.Frame(self)
        self.samples.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(3, 0))
        self.import_button = ttk.Button(self.samples, text="导入信号文件…", command=self.choose_file)
        self.import_button.pack(side="left")
        self.playback_button = ttk.Button(self.samples, text="播放设置", command=self.edit_playback)
        self.playback_button.pack(side="left", padx=(5, 0))
        ttk.Label(self.samples, textvariable=self.sample_name, wraplength=230).pack(side="left", padx=8)
        self.actions = ttk.Frame(self)
        self.chart = WaveformView(self, channel, self.preview_settings)
        self.chart.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(7, 0))
        self.actions.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(8, 5))
        self.apply_button = ttk.Button(self.actions, text="应用参数", command=self.apply, style="Primary.TButton")
        self.enable_button = ttk.Button(self.actions, text="启用输出", command=self.enable)
        self.disable_button = ttk.Button(self.actions, text="关闭输出", command=self.disable)
        for button in (self.apply_button, self.enable_button, self.disable_button):
            button.pack(side="left", fill="x", expand=True, padx=(0, 5))
        read_header = ttk.Frame(self)
        read_header.grid(row=11, column=0, columnspan=3, sticky="ew")
        self.read_time = tk.StringVar(value="最近回读")
        ttk.Label(read_header, textvariable=self.read_time, style="Muted.TLabel").pack(side="left")
        self.load_button = ttk.Button(read_header, text="载入回读", command=self.load_readback)
        self.load_button.pack(side="right")
        self.mode_button = ttk.Button(read_header, text="工作模式", command=self.open_modes)
        self.mode_button.pack(side="right", padx=(0, 5))
        ttk.Label(self, textvariable=self.readback, wraplength=410, style="Readback.TLabel").grid(
            row=12, column=0, columnspan=3, sticky="w", pady=(3, 0))
        self.wave.trace_add("write", self.update_fields)
        for variable in (self.wave, self.frequency, self.frequency_unit, self.amplitude, self.amplitude_unit,
                         self.offset, self.phase, self.load, self.custom_load, self.shape_percent):
            variable.trace_add("write", self.changed)
        self.update_fields()
        self.update_buttons(False, False)

    def choice(self, label, variable, values, row, span=1):
        ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", padx=(0, 13), pady=2)
        ttk.Combobox(self, textvariable=variable, values=values, state="readonly", width=11).grid(
            row=row, column=1, columnspan=span, sticky="ew")

    def update_load_fields(self, *_):
        if self.load.get() == "自定义":
            self.custom_load_area.grid()
        else:
            self.custom_load_area.grid_remove()

    def entry(self, label, variable, row, unit=None):
        options = {"textvariable": label} if isinstance(label, tk.StringVar) else {"text": label}
        ttk.Label(self, **options).grid(row=row, column=0, sticky="w", padx=(0, 13), pady=2)
        field = ttk.Entry(self, textvariable=variable, width=11)
        field.grid(row=row, column=1, sticky="ew")
        if unit:
            ttk.Label(self, text=unit, style="Muted.TLabel").grid(row=row, column=2, sticky="w", padx=8)
        return field

    def update_fields(self, *_):
        wave = WAVE_CODES[self.wave.get()]
        self.frequency_field.configure(state="disabled" if wave == "NOIS" else "normal")
        self.frequency_choice.configure(state="disabled" if wave == "NOIS" else "readonly")
        self.phase_field.configure(state="disabled" if wave == "NOIS" else "normal")
        self.phase_label.set("脉冲延时" if wave == "PULS" else "起始相位")
        self.phase_unit.set("s" if wave == "PULS" else "°")
        if wave in SHAPE_PARAMETERS:
            self.shape_label.set(SHAPE_PARAMETERS[wave][0])
            for widget in self.shape_widgets:
                widget.grid()
        else:
            for widget in self.shape_widgets:
                widget.grid_remove()
        self.update_sample_name()

    def choose_file(self):
        selected = filedialog.askopenfilename(parent=self.app.root, title=f"CH{self.channel} · 导入信号文件",
                                             filetypes=[("信号文件", "*.raw *.raf *.wav *.csv *.txt"),
                                                        ("RAW", "*.raw"), ("RIGOL RAF", "*.raf"),
                                                        ("WAV 音频", "*.wav"), ("CSV / TXT", "*.csv *.txt")])
        if not selected:
            return
        self.open_import(selected)

    def edit_playback(self):
        if self.sample_file:
            self.open_import(self.sample_file)

    def open_import(self, path):
        try:
            frequency = val(self.frequency.get(), "频率") * FREQUENCY_UNITS[self.frequency_unit.get()]
            validate_playback(frequency, None)
        except ValueError as exc:
            messagebox.showerror("检查播放频率", str(exc), parent=self.app.root)
            return
        editing = path == self.sample_file
        use_rate = (self.sample_use_rate and (self.imported_signal.frequency is None or
                    math.isclose(frequency, self.imported_signal.frequency, rel_tol=1e-9))) if editing else True
        SignalImportDialog(self.app, self.channel, path, self.import_signal, frequency,
                           self.playback_period if editing else None,
                           use_rate, self.imported_signal if editing else None)

    def import_signal(self, signal, use_rate, playback_period=None):
        self.sample_file = signal.path
        self.sample_points = signal.points
        self.imported_signal = signal
        self.playback_period = playback_period
        self.sample_use_rate = use_rate
        self.wave.set(WAVE_NAMES["CUSTOM"])
        if use_rate and signal.frequency is not None:
            frequency, unit = display_frequency(str(signal.frequency)).split()
            self.frequency.set(frequency)
            self.frequency_unit.set(unit)
        self.changed()
        self.update_buttons(bool(self.app.driver), self.app.busy)

    def update_sample_name(self):
        if not self.sample_file:
            return
        name = Path(self.sample_file).name
        try:
            frequency = val(self.frequency.get(), "频率") * FREQUENCY_UNITS[self.frequency_unit.get()]
            duration = validate_playback(frequency, self.playback_period)
            timing = (f"连续循环 · 单次 {time_text(duration)}" if self.playback_period is None else
                      f"每 {time_text(self.playback_period)} 播一次 · 单次 {time_text(duration)}")
        except ValueError:
            timing = "播放时间待检查，请打开播放设置。"
        self.sample_name.set(f"{name[:22]} · {len(self.sample_points):,} 点\n{timing}")

    def changed(self, *_):
        if not self.loading:
            self.dirty = True
            self.timing_label()
        self.chart.schedule()
        self.update_sample_name()
        if hasattr(self, "playback_button"):
            self.update_buttons(self.app.driver is not None, self.app.busy)

    def timing_label(self):
        prefix = "输入待写入" if self.dirty else "仪器状态" if not self.app.simulation else "模拟状态"
        self.read_time.set(f"{prefix} · 回读 {self.last_read}" if self.state else "最近回读")

    def preview_settings(self):
        wave = WAVE_CODES[self.wave.get()]
        frequency = 1 if wave == "NOIS" else val(self.frequency.get(), "频率") * FREQUENCY_UNITS[self.frequency_unit.get()]
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("频率须大于 0")
        phase = 0 if wave == "NOIS" else val(self.phase.get(), self.phase_label.get())
        percent = val(self.shape_percent.get(), "形状") if wave in SHAPE_PARAMETERS else 50
        return (wave, frequency, val(self.offset.get(), "偏置"), phase, percent, self.sample_points,
                val(self.amplitude.get(), "幅度"), self.amplitude_unit.get())

    def load_readback(self):
        state = self.state
        if state is None:
            return
        if state.wave not in WAVES:
            messagebox.showinfo("载入回读", f"当前波形 {state.wave} 的设置可在下方回读中查看。", parent=self.app.root)
            return
        self.fill_form(state)

    def fill_form(self, state):
        self.loading = True
        try:
            self.wave.set(WAVE_NAMES[state.wave])
            if state.frequency != "DEF":
                number, unit = display_frequency(state.frequency).split()
                self.frequency.set(number)
                self.frequency_unit.set(unit)
            self.amplitude.set(display_value(state.amplitude))
            self.amplitude_unit.set(AMPLITUDE_UNITS.get(state.unit, "Vpp"))
            self.offset.set(display_value(state.offset))
            self.phase.set(display_value(state.phase) if state.phase != "DEF" else "0")
            if state.load in LOAD_NAMES:
                self.load.set(LOAD_NAMES[state.load])
            else:
                self.custom_load.set(state.load)
                self.load.set("自定义")
            if state.wave in {"CUSTOM", "USER"}:
                if state.mode == "CW":
                    self.playback_period = None
                elif state.mode == "BURS" and state.burst_source == "INT" and float(state.burst_cycles) == 1:
                    self.playback_period = float(state.burst_period)
            self.shape_percent.set(display_value(state.shape_percent) if state.shape_percent is not None else "50")
        finally:
            self.loading = False
        self.dirty = False
        self.timing_label()
        self.update_sample_name()

        if hasattr(self, "playback_button"):
            self.update_buttons(self.app.driver is not None, self.app.busy)

    def show_state(self, state):
        previous = self.state
        self.state = state
        if state:
            self.last_read = f"{datetime.now():%H:%M:%S}"
        self.readback.set(summary(state) if state else "等待仪器回读")
        if state is None:
            self.output_label.set("输出 · 未知")
        else:
            self.output_label.set("输出 · 已开启" if state.enabled else "输出 · 已关闭")
        self.badge.configure(style="OutputOn.TLabel" if state and state.enabled else "State.TLabel")
        if state and state != previous and not self.dirty and state.wave in WAVES:
            self.fill_form(state)
        self.timing_label()

    def update_buttons(self, connected, busy):
        available = connected and not busy
        self.apply_button.configure(state="normal" if available else "disabled")
        self.disable_button.configure(state="normal" if available else "disabled")
        can_enable = available and self.state is not None and not self.state.enabled and not self.dirty
        self.enable_button.configure(state="normal" if can_enable else "disabled")
        self.load_button.configure(state="normal" if available and self.state is not None else "disabled")
        self.mode_button.configure(state="normal" if available else "disabled")
        self.playback_button.configure(state="normal" if self.sample_file and not busy else "disabled")

    def open_modes(self):
        self.app.auto_read.set(False)
        driver = self.app.driver

        def operation():
            mode = driver.work_mode(self.channel)
            selected = mode if mode in MODES else "CW"
            return mode, selected, driver.read_mode_values(self.channel, selected), driver.read(self.channel)

        self.app.run(f"读取 CH{self.channel} 工作模式", operation,
                     lambda result: ModeDialog(self.app, self.channel, *result))

    def apply(self):
        if not self.app.generator_change_allowed():
            return
        wave = WAVE_CODES[self.wave.get()]
        try:
            frequency = 0 if wave == "NOIS" else val(self.frequency.get(), "频率") * FREQUENCY_UNITS[self.frequency_unit.get()]
            phase = 0 if wave == "NOIS" else val(self.phase.get(), self.phase_label.get())
            percent = val(self.shape_percent.get(), self.shape_label.get()) if wave in SHAPE_PARAMETERS else None
            load_text = self.load.get().strip()
            load = LOAD_CODES[load_text] if load_text in LOAD_CODES else f"{val(self.custom_load.get(), '自定义负载'):g}"
            settings = Settings(wave, frequency, val(self.amplitude.get(), "幅度"),
                                val(self.offset.get(), "直流偏置"), phase, load, percent,
                                AMPLITUDE_CODES[self.amplitude_unit.get()])
            settings.validate()
            samples = None
            if wave == "CUSTOM":
                if self.sample_file is None:
                    raise ValueError("请先点击「导入信号文件」载入波形。")
                samples = self.sample_points
                validate_playback(frequency, self.playback_period)
        except (ValueError, OSError) as exc:
            messagebox.showerror("检查输入", str(exc), parent=self.app.root)
            return

        if wave == "CUSTOM":
            proceed = messagebox.askokcancel(
                f"向 CH{self.channel} 写入自定义波形",
                f"请关闭两个通道的输出，并在 DG4202 前面板按 CH{self.channel} 选中目标通道。"
                "\n上传会覆盖当前通道的易失波形。",
                parent=self.app.root,
            )
            if not proceed:
                return
        elif self.state and self.state.enabled:
            if not messagebox.askokcancel("写入参数", f"写入前将关闭 CH{self.channel} 输出。", parent=self.app.root):
                return

        playback_period = self.playback_period if samples is not None else None

        def operation():
            if samples is not None and isinstance(self.app.driver.connection, Simulator):
                self.app.driver.connection.active_channel = self.channel
            self.app.driver.apply(self.channel, settings, samples, playback_period)
            return self.app.driver.read_both()

        def complete(states):
            self.dirty = False
            self.app.show_states(states)
            if states[self.channel].wave in WAVES:
                self.fill_form(states[self.channel])

        self.app.run(f"写入 CH{self.channel} 参数", operation, complete, invalidate=True)

    def enable(self):
        state = self.state
        if state is None or self.dirty or self.app.busy:
            self.app.status.set(f"CH{self.channel} 参数未确认或有未应用修改，请先应用参数或载入回读。")
            return
        proceed = messagebox.askokcancel(
            f"启用 CH{self.channel} 输出",
            f"将按仪器回读的参数开启 CH{self.channel}。请确认负载和接线。\n\n{summary(state)}",
            parent=self.app.root,
        )
        if proceed:
            self.app.run(f"启用 CH{self.channel} 输出", lambda: self.app.driver.enable(self.channel, state),
                         self.app.show_states, invalidate=True)

    def disable(self):
        def operation():
            self.app.driver.set_output(self.channel, False)
            return self.app.driver.read_both()

        self.app.run(f"关闭 CH{self.channel} 输出", operation, self.app.show_states, invalidate=True)


class SyncDialog(tk.Toplevel):
    def __init__(self, app, settings):
        super().__init__(app.root)
        self.app = app
        self.title("DG4202 · 双通道同步")
        self.transient(app.root)
        self.resizable(False, False)
        pane = ttk.Frame(self, padding=16)
        pane.pack(fill="both", expand=True)

        phase = ttk.Frame(pane)
        phase.pack(fill="x", pady=(0, 10))
        ttk.Button(phase, text="执行同相位", style="Primary.TButton", command=self.align).pack(side="left")
        ttk.Label(phase, text="按已设相位对齐两路信号，适用于同频或整数倍频。").pack(side="left", padx=10)

        coupling = ttk.LabelFrame(pane, text="通道耦合", padding=10)
        coupling.pack(fill="x", pady=(0, 10))
        self.base = tk.StringVar()
        ttk.Label(coupling, text="基准通道").grid(row=0, column=0, sticky="w")
        ttk.Combobox(coupling, textvariable=self.base, values=("CH1", "CH2"), width=9,
                     state="readonly").grid(row=0, column=1, sticky="ew")
        self.coupling = {}
        for row, (key, (label, unit, _)) in enumerate(COUPLED_PARAMETERS.items(), 1):
            enabled = tk.BooleanVar()
            difference = tk.StringVar()
            self.coupling[key] = enabled, difference
            ttk.Checkbutton(coupling, text=f"{label[:-1]}耦合", variable=enabled).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(coupling, textvariable=difference, width=12).grid(row=row, column=1, sticky="ew", padx=(0, 8))
            ttk.Label(coupling, text=unit).grid(row=row, column=2, sticky="w")
        ttk.Label(coupling, text="变更耦合前请关闭两路波形输出，之后从基准通道改参。",
                  style="Muted.TLabel").grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))

        connectors = ttk.LabelFrame(pane, text="Sync 接口", padding=10)
        connectors.pack(fill="x", pady=(0, 10))
        self.polarities = {"正极性": "POS", "负极性": "NEG"}
        self.connectors = []
        for row in range(2):
            enabled = tk.BooleanVar()
            polarity = tk.StringVar()
            self.connectors.append((enabled, polarity))
            ttk.Checkbutton(connectors, text=f"启用 Sync{row + 1}", variable=enabled).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Combobox(connectors, textvariable=polarity, values=list(self.polarities), width=10,
                         state="readonly").grid(row=row, column=1, sticky="w", padx=12)

        actions = ttk.Frame(pane)
        actions.pack(fill="x")
        ttk.Button(actions, text="重新读取", command=self.refresh).pack(side="left")
        ttk.Button(actions, text="写入同步设置", command=self.apply, style="Primary.TButton").pack(side="left", padx=6)
        ttk.Button(actions, text="关闭", command=self.destroy).pack(side="right")
        self.feedback = tk.StringVar(value="已读取仪器设置")
        ttk.Label(pane, textvariable=self.feedback, style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        self.populate(settings)
        self.grab_set()

    def populate(self, state):
        if not self.winfo_exists():
            return
        self.base.set(state.base)
        for key, enabled, value in state.coupling:
            self.coupling[key][0].set(enabled)
            self.coupling[key][1].set(f"{value:g}")
        polarity_names = {key: name for name, key in self.polarities.items()}
        for (enabled, polarity), (actual_enabled, actual_polarity) in zip(self.connectors, state.connectors):
            enabled.set(actual_enabled)
            polarity.set(polarity_names[actual_polarity])
        self.feedback.set(f"已回读 · {datetime.now():%H:%M:%S}")

    def refresh(self):
        self.app.run("读取双通道同步设置", self.app.driver.read_sync, self.populate)

    def apply(self):
        if self.app.busy:
            return
        if not self.app.generator_change_allowed():
            return
        coupling = []
        try:
            for key, (active, entry) in self.coupling.items():
                label, unit, limit = COUPLED_PARAMETERS[key]
                value = val(entry.get(), label)
                if not 0 <= value <= limit:
                    raise ValueError(f"{label}范围为 0 至 {limit:g} {unit}。")
                coupling.append((key, active.get(), value))
        except ValueError as exc:
            messagebox.showerror("检查同步设置", str(exc), parent=self)
            return
        connectors = tuple((enabled.get(), self.polarities[polarity.get()]) for enabled, polarity in self.connectors)
        settings = SyncSettings(self.base.get(), tuple(coupling), connectors)

        def operation():
            actual = self.app.driver.apply_sync(settings)
            return actual, self.app.driver.read_both()

        def complete(result):
            actual, channels = result
            self.app.show_states(channels)
            if self.winfo_exists():
                self.populate(actual)

        self.app.run("写入双通道同步设置", operation, complete, invalidate=True)

    def align(self):
        if not self.app.generator_change_allowed():
            return
        def complete(states):
            self.app.show_states(states)
            if self.winfo_exists():
                self.feedback.set("同相位操作已完成")

        self.app.run("执行同相位", self.app.driver.align_phase, complete, invalidate=True)


class ModeDialog(tk.Toplevel):
    def __init__(self, app, channel, active, selected, values, state):
        super().__init__(app.root)
        self.app = app
        self.channel = channel
        self.channel_state = state
        self.title(f"DG4202 · CH{channel} 工作模式")
        self.transient(app.root)
        self.resizable(False, False)
        self.mode_names = {mode: name for mode, (name, _) in MODES.items()}
        self.mode_codes = {name: mode for mode, name in self.mode_names.items()}
        self.choice = tk.StringVar(value=self.mode_names[selected])
        self.active = tk.StringVar(value=f"仪器当前模式 · {self.mode_names.get(active, active)}")
        pane = ttk.Frame(self, padding=16)
        pane.pack(fill="both", expand=True)
        ttk.Label(pane, textvariable=self.active, style="State.TLabel").pack(anchor="w")
        chooser = ttk.Combobox(pane, state="readonly", textvariable=self.choice, values=list(self.mode_codes))
        chooser.pack(fill="x", pady=9)
        chooser.bind("<<ComboboxSelected>>", self.refresh)
        self.fields = ttk.Frame(pane)
        self.fields.pack(fill="x")
        actions = ttk.Frame(pane)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="重新读取", command=self.refresh).pack(side="left")
        self.apply_button = ttk.Button(actions, text="写入模式", command=self.apply, style="Primary.TButton")
        self.apply_button.pack(side="left", padx=5)
        ttk.Button(actions, text="手动触发", command=self.trigger).pack(side="left")
        ttk.Button(actions, text="关闭", command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Label(pane, text="切换工作模式前请先关闭该路输出。", style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        self.populate(selected, values)
        self.grab_set()

    def populate(self, mode, values):
        if not self.winfo_exists() or self.mode_codes[self.choice.get()] != mode:
            return
        for widget in self.fields.winfo_children():
            widget.destroy()
        self.inputs = {}
        self.burst_editor = None
        if mode == "BURS":
            self.burst_editor = BurstTimingEditor(self.fields, self.channel_state.frequency, values)
            self.burst_editor.pack(fill="x")
            self.loaded = mode
            self.apply_button.configure(state="normal")
            return
        for row, field in enumerate(MODES[mode][1]):
            ttk.Label(self.fields, text=field.label).grid(row=row, column=0, sticky="w", pady=5)
            value = values[field.command]
            if field.choices:
                names = dict(field.choices)
                variable = tk.StringVar(value=names.get(value, value))
                widget = ttk.Combobox(self.fields, state="readonly", textvariable=variable, values=list(names.values()))
            else:
                variable = tk.StringVar(value=display_value(value))
                widget = ttk.Entry(self.fields, textvariable=variable)
            self.inputs[field.command] = variable
            widget.grid(row=row, column=1, sticky="ew", padx=(12, 0))
        self.loaded = mode
        self.apply_button.configure(state="normal")

    def refresh(self, _=None):
        if self.app.busy:
            return
        mode = self.mode_codes[self.choice.get()]
        self.apply_button.configure(state="disabled")
        driver = self.app.driver

        def complete(result):
            if self.winfo_exists():
                actual, values, state = result
                self.channel_state = state
                self.active.set(f"仪器当前模式 · {self.mode_names.get(actual, actual)}")
                self.populate(mode, values)

        self.app.run("读取工作模式", lambda: (driver.work_mode(self.channel), driver.read_mode_values(self.channel, mode), driver.read(self.channel)),
                     complete)

    def apply(self):
        mode = self.mode_codes[self.choice.get()]
        if not self.app.generator_change_allowed():
            return
        if self.app.busy or mode != self.loaded:
            return
        values = {}
        try:
            if mode == "BURS":
                values = self.burst_editor.command_values()
            for field in (() if mode == "BURS" else MODES[mode][1]):
                text = self.inputs[field.command].get()
                if field.choices:
                    choices = {name: code for code, name in field.choices}
                    if text not in choices:
                        raise ValueError(f"请选择{field.label}。")
                    values[field.command] = choices[text]
                else:
                    number = val(text, field.label)
                    if not field.minimum <= number <= field.maximum:
                        raise ValueError(f"{field.label}超出范围。")
                    if field.command == "BURS:NCYC" and not number.is_integer():
                        raise ValueError("循环数必须为整数。")
                    values[field.command] = str(int(number)) if field.command == "BURS:NCYC" else str(number)
        except ValueError as exc:
            messagebox.showerror("检查模式设置", str(exc), parent=self)
            return

        def complete(result):
            actual, states = result
            self.app.show_states(states)
            if self.winfo_exists():
                self.channel_state = states[self.channel]
                self.active.set(f"仪器当前模式 · {self.mode_names[states[self.channel].mode]}")
                self.populate(mode, actual)

        frequency = self.channel_state.frequency if mode == "BURS" else None
        self.app.run("写入工作模式", lambda: self.app.driver.apply_mode(self.channel, mode, values, expected_frequency=frequency),
                     complete, invalidate=True)

    def trigger(self):
        if not self.app.generator_change_allowed():
            return
        self.app.run("手动触发", lambda: self.app.driver.trigger(self.channel), lambda _: None)


class Application:
    def generator_change_allowed(self):
        amplifier = self.amplifier.driver
        if amplifier is not None and amplifier.output is not False and not self.amplifier.uses_external_input():
            self.status.set("功放输出已开启或状态未知；请先关闭功放，必要时先关闭信号源，再修改波形、幅度、模式或同步设置。")
            return False
        return True

    def __init__(self, root, auto_scan=True):
        self.root = root
        self.closing = False
        self.driver = None
        self.simulation = False
        self.busy = False
        self.job = None
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.log_queue = SimpleQueue()
        self.session_logger, self.communication_log_path = communication_log()
        self.identity = tk.StringVar(value="未连接")
        self.status = tk.StringVar(value="点击「扫描 USB 设备」查找仪器。")
        self.address = tk.StringVar()
        self.auto_read = tk.BooleanVar(value=False)
        set_window_identity(root)
        root.geometry("1180x860")
        root.minsize(1020, 790)
        root.protocol("WM_DELETE_WINDOW", self.exit)
        self.style()

        header_background = "#ffffff"
        header = tk.Frame(root, background=header_background, padx=22, pady=12)
        header.pack(fill="x")
        self.header_icon = tk.PhotoImage(master=root, file=str(asset_path("td-40.png")))
        tk.Label(header, image=self.header_icon, background=header_background).pack(side="left", padx=(0, 13))
        brand = tk.Frame(header, background=header_background)
        brand.pack(side="left")
        tk.Label(brand, text=APP_NAME, font=(self.font_family, 19, "bold"), foreground=NAVY, background=header_background).pack(anchor="w")
        tk.Label(brand, text="仪器集中管理  /  参数设置  /  数据采集", font=(self.font_family, 9), foreground="#64758b", background=header_background).pack(anchor="w")
        logo_card = tk.Frame(header, background=header_background, padx=10, pady=4)
        logo_card.pack(side="right")
        with Image.open(asset_path("tiandun-logo.png")) as source:
            logo = source.convert("RGBA")
            logo.thumbnail((148, 48), Image.Resampling.LANCZOS)
        self.company_logo = ImageTk.PhotoImage(logo, master=root)
        tk.Label(logo_card, image=self.company_logo, background=header_background, borderwidth=0).pack()
        self.version_label = tk.Label(logo_card, text=f"版本 {DISPLAY_VERSION}", font=(self.font_family, 9),
                                      foreground="#596674", background=header_background, borderwidth=0)
        self.version_label.pack(pady=(3, 0))
        tk.Frame(root, background="#dce4ef", height=1).pack(fill="x")
        layout = ttk.Frame(root, padding=(16, 12), style="App.TFrame")
        layout.pack(fill="both", expand=True)
        notebook = self.notebook = ttk.Notebook(layout)
        notebook.pack(fill="both", expand=True)
        generator = self.generator_page = ttk.Frame(notebook, padding=(16, 12))
        self.scope = ScopePane(notebook, self)
        self.amplifier = AmplifierPane(notebook, self)
        self.power = PowerPane(notebook, self)
        self.safety = SafetyPane(notebook, self)
        logs = ttk.Frame(notebook, padding=12)
        self.connections = ConnectionsPane(notebook, self)
        notebook.add(self.connections, text="设备连接")
        notebook.add(generator, text="信号发生器")
        notebook.add(self.scope, text="示波器")
        notebook.add(self.amplifier, text="功率放大器")
        notebook.add(self.power, text="可调电源")
        notebook.add(self.safety, text="安规测试仪")
        notebook.add(logs, text="通信日志")
        ttk.Label(generator, textvariable=self.status, style="Muted.TLabel", wraplength=805).pack(
            side="bottom", anchor="w", pady=(6, 0))
        self.build_generator(generator)
        self.build_log(logs)
        self.scope.update_controls()
        self.amplifier.update_controls()
        self.power.update_controls()
        self.safety.update_controls()
        self.update_buttons()
        if auto_scan:
            root.after(250, self.connections.scan)
        root.after(60, self.poll)
        root.after(1500, self.auto_refresh)

    def style(self):
        self.font_family = apply_theme(self.root)

    def build_generator(self, page):
        controls = ttk.Frame(page)
        controls.pack(fill="x", pady=(0, 10))
        ttk.Label(controls, text="DG4202", style="Section.TLabel").pack(side="left")
        ttk.Button(controls, text="设备连接", command=lambda: self.notebook.select(self.connections)).pack(side="right")
        ttk.Label(page, textvariable=self.identity, style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
        controls = ttk.Frame(page)
        controls.pack(fill="x", pady=(0, 12))
        self.all_off_button = ttk.Button(controls, text="关闭全部输出", command=self.all_off)
        self.all_off_button.pack(side="right")
        self.read_button = ttk.Button(controls, text="读取仪器参数", command=self.read)
        self.read_button.pack(side="right", padx=(0, 6))
        self.sync_button = ttk.Button(controls, text="双通道同步", command=self.sync_settings)
        self.sync_button.pack(side="right", padx=(0, 6))
        self.panel_button = ttk.Button(controls, text="面板操作", command=self.front_panel)
        self.panel_button.pack(side="right", padx=(0, 6))
        self.auto_button = ttk.Checkbutton(controls, text="自动回读", variable=self.auto_read)
        self.auto_button.pack(side="right", padx=(0, 7))

        channel_area = ttk.Frame(page)
        channel_area.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(channel_area, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        canvas = self.generator_canvas = tk.Canvas(channel_area, highlightthickness=0,
                                                    background=BACKGROUND, yscrollcommand=scrollbar.set)
        canvas.pack(fill="both", expand=True)
        scrollbar.configure(command=canvas.yview)
        channels = ttk.Frame(canvas)
        window = canvas.create_window(0, 0, window=channels, anchor="nw")
        channels.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))

        def wheel(event):
            if self.notebook.select() == str(page) and event.widget.winfo_class() != "TCombobox":
                step = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120)
                canvas.yview_scroll(step, "units")

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind(event, wheel, add="+")
        self.panels = {channel: ChannelPanel(channels, channel, self) for channel in (1, 2)}
        for channel, panel in self.panels.items():
            channels.columnconfigure(channel, weight=1, uniform="channel")
            panel.grid(row=0, column=channel, sticky="nsew", padx=(0, 5) if channel == 1 else (5, 0))

        self.update_buttons()

    def build_log(self, logs):
        ttk.Button(logs, text="导出日志", command=self.save_log).pack(side="right", anchor="n", padx=(6, 0))
        scroller = ttk.Scrollbar(logs)
        scroller.pack(side="right", fill="y")
        self.log_view = tk.Text(logs, height=4, wrap="word", background="#ffffff", foreground="#172a40",
                                relief="flat", state="disabled", yscrollcommand=scroller.set, padx=7, pady=4)
        self.log_view.pack(side="left", fill="both", expand=True)
        scroller.configure(command=self.log_view.yview)

    def update_buttons(self):
        connected = self.driver is not None
        free = not self.busy
        for button in (self.connect_button, self.demo_button):
            button.configure(state="normal" if free and not connected else "disabled")
        self.device_list.configure(state="readonly" if free and not connected else "disabled")
        for button in (self.read_button, self.all_off_button, self.disconnect_button,
                       self.sync_button, self.panel_button, self.auto_button):
            button.configure(state="normal" if free and connected else "disabled")
        for panel in self.panels.values():
            panel.update_buttons(connected, self.busy)
        self.connections.refresh()

    def log(self, line):
        self.session_logger.info(line)
        self.log_queue.put(f"{datetime.now():%H:%M:%S}  {line}")

    def poll(self):
        if self.closing:
            return
        lines = []
        while True:
            try:
                lines.append(self.log_queue.get_nowait())
            except Empty:
                break
        if lines:
            self.log_view.configure(state="normal")
            self.log_view.insert("end", "\n".join(lines) + "\n")
            line_count = int(self.log_view.index("end-1c").split(".")[0])
            if line_count > 5000:
                self.log_view.delete("1.0", f"{line_count - 5000}.0")
            self.log_view.see("end")
            self.log_view.configure(state="disabled")

        if self.job is not None and self.job[0].done():
            future, title, callback, invalidate, quiet = self.job
            self.job = None
            self.busy = False
            try:
                result = future.result()
                if not quiet:
                    self.status.set(f"{title}完成。")
                callback(result)
            except Exception as exc:
                if invalidate:
                    self.show_states({})
                self.log(f"{title}失败：{exc}")
                self.status.set(f"{title}失败，请查看通信日志。")
                if quiet:
                    self.auto_read.set(False)
                else:
                    messagebox.showerror(title, str(exc), parent=self.root)
            self.update_buttons()
        self.root.after(60, self.poll)

    def run(self, title, operation, callback, invalidate=False, quiet=False):
        if self.closing:
            return
        if self.busy:
            return
        self.busy = True
        if not quiet:
            self.status.set(f"正在{title}…")
            self.log(title)
        self.update_buttons()
        self.job = (self.worker.submit(operation), title, callback, invalidate, quiet)

    def scan(self):
        self.connections.scan()

    def connect(self, simulation=False):
        address = self.address.get()
        if not simulation and not address:
            self.status.set("请在「设备连接」页扫描并选择 DG4202。")
            return

        def operation():
            self.log("使用内置模拟仪器" if simulation else f"USB 地址 {address}")
            connection = Simulator() if simulation else UsbVisa(address)
            driver = DG4202(connection, self.log)
            try:
                serial, firmware = driver.identify()
                return driver, serial, firmware, driver.read_both()
            except Exception:
                driver.close()
                raise

        def complete(result):
            self.driver, serial, firmware, states = result
            self.simulation = simulation
            mode = "模拟设备" if simulation else "USB 已连接"
            self.identity.set(f"{mode}  ·  {serial}  ·  固件 {firmware}")
            for panel in self.panels.values():
                panel.dirty = False
            self.show_states(states)

        self.run("连接模拟设备" if simulation else "连接 DG4202", operation, complete)

    def show_states(self, states):
        for channel, panel in self.panels.items():
            panel.show_state(states.get(channel))

    def read(self):
        self.run("刷新仪器回读", self.driver.read_both, self.show_states, invalidate=True)

    def auto_refresh(self):
        if self.closing:
            return
        if self.driver and self.auto_read.get() and not self.busy:
            self.run("自动回读", lambda: self.driver.read_both(quiet=True), self.show_states,
                     invalidate=True, quiet=True)
        self.root.after(1500, self.auto_refresh)

    def front_panel(self):
        self.auto_read.set(False)
        messagebox.showinfo("使用仪器前面板",
                            "已暂停自动回读。若仪器处于远程模式，请按仪器上的 Burst 键切回本地。"
                            "\n改完参数后，点击「刷新回读」。",
                            parent=self.root)

    def sync_settings(self):
        self.auto_read.set(False)
        self.run("读取双通道同步设置", self.driver.read_sync, lambda settings: SyncDialog(self, settings))

    def all_off(self):
        self.run("关闭全部输出", self.driver.all_off, self.show_states, invalidate=True)

    def confirm_release(self, action):
        if not self.driver or self.simulation:
            return True
        return messagebox.askokcancel(
            action, f"{action}将释放 USB 会话，仪器保留输出状态。如需停机，请先关闭全部输出。",
            parent=self.root,
        )

    def release(self):
        try:
            self.driver.close()
        except Exception as exc:
            self.log(f"关闭 USB 会话时收到错误：{exc}")

    def disconnect(self):
        def complete(_):
            self.driver = None
            self.auto_read.set(False)
            self.identity.set("未连接")
            self.show_states({})

        self.run("断开连接", self.release, complete)

    def save_log(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".txt",
                                          initialfile="机柜仪器通信日志.txt", filetypes=[("文本", "*.txt")])
        if path:
            try:
                Path(path).write_text(self.log_view.get("1.0", "end-1c"), encoding="utf-8-sig")
            except OSError as exc:
                messagebox.showerror("无法导出日志", str(exc), parent=self.root)

    def exit(self, force=False):
        if self.closing:
            return
        if not force and self.safety.driver and self.safety.driver.active:
            self.safety.status.set("请先点击停止 / 结束本次，再退出软件；输出状态以仪器本体为准。")
            self.status.set("请先在安规测试仪页停止当前测试，再退出软件。")
            return
        if not force and not self.confirm_release("退出软件"):
            return
        self.closing = True
        self.cancel_ui_callbacks()
        self.auto_read.set(False)
        self.power.auto_read.set(False)
        self.log("正在退出：停止刷新、关闭保存文件并释放所有设备连接。")
        if self.safety.driver:
            self.safety.driver.cancel_requested.set()
        # Hide the main controls while its callbacks are stopped. Keep the event
        # loop alive for a responsive progress window and bounded cleanup.
        self.root.withdraw()
        progress = tk.Toplevel(self.root)
        progress.title("机柜控制 · 正在退出")
        progress.geometry("440x110")
        progress.protocol("WM_DELETE_WINDOW", lambda: None)
        ttk.Label(progress, text="正在释放设备连接和保存文件…", padding=22).pack()
        ttk.Label(progress, text="通信无响应时将自动结束进程。", style="Muted.TLabel").pack()
        def close_imports(widget):
            for child in widget.winfo_children():
                if isinstance(child, SignalImportDialog): child.close()
                else: close_imports(child)
        close_imports(self.root)
        pending = self.scope.release()
        owners = [(self, lambda: self.release() if self.driver else None)]
        owners.extend((pane, pane.release) for pane in (self.amplifier, self.power, self.safety))
        self.shutdown = Shutdown([queue_cleanup(owner, cleanup) for owner, cleanup in owners], self.log,
                                 pending=[pending] if pending is not None else [])
        self.root.after(30, self.finish_exit)

    def finish_exit(self):
        if not self.shutdown.poll():
            self.root.after(50, self.finish_exit)
            return
        self.log("退出清理达到时限，剩余句柄由进程退出回收；仪器状态未确认。" if self.shutdown.timed_out else
                 "退出清理完成；设备实际输出状态以仪器本体为准。")
        self.session_logger.disabled = True
        for handler in list(self.session_logger.handlers):
            handler.flush()
            handler.close()
            self.session_logger.removeHandler(handler)
        self.cancel_ui_callbacks()
        self.root.destroy()

    def cancel_ui_callbacks(self):
        # Cancel Tcl timers while letting their owning widgets unregister the
        # Python commands during destroy (cross-widget after_cancel can leak or
        # double-delete those commands).
        for identifier in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", identifier)


def main(simulate=False):
    root = tk.Tk(className="TdCabinet")
    app = Application(root, auto_scan=not simulate)
    if simulate:
        root.after(100, lambda: app.connect(simulation=True))
        for pane in (app.scope, app.amplifier, app.power, app.safety):
            root.after(100, lambda device=pane: device.connect(simulate=True))
    import signal
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, lambda *_: root.after(0, lambda: app.exit(force=True)))
    try:
        root.mainloop()
    finally:
        # Also clean up when Tcl or an unexpected UI exception ends mainloop.
        try:
            if not app.closing:
                app.exit(force=True)
                from time import monotonic, sleep
                deadline = monotonic() + 9
                while monotonic() < deadline:
                    root.update()
                    sleep(.02)
        except tk.TclError:
            from .resources import registry
            registry.seal()
            registry.close_remaining()
        finally:
            for sig, handler in previous.items(): signal.signal(sig, handler)
            arm_exit_fallback()
