"""Independent oscilloscope workspace in the cabinet application."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .dg4202 import val
from .dho4204 import (ACQUISITION_COMMANDS, CHANNELS, METRICS, PROBES, SLOPES, SWEEPS,
                      TRIGGER_SOURCES, USB_PRODUCT_ID, Channel, DHO4204, Trigger, export_csv)
from .scope_recording import ScopeRecording
from .scope_screen import ScopeScreen
from .scope_simulator import ScopeSimulator
from .visa_usb import UsbVisa, list_usb
from .scope_process import ScopeProcess


TRIGGER_STATUS = {"RUN": "运行", "AUTO": "自动触发", "WAIT": "等待触发", "TD": "已触发", "STOP": "停止"}
COUPLINGS = ("DC", "AC", "GND")
CHANNEL_NAMES = tuple(f"CH{number}" for number in CHANNELS)
TIME_UNITS = {"s": 1, "ms": .001, "µs": 1e-6, "ns": 1e-9}


def time_unit(seconds):
    return next((name for name, scale in TIME_UNITS.items() if abs(seconds) >= scale), "ns")


def pick_name(choices, value):
    return next((name for name, code in choices.items() if code == value), "")


def scope_addresses():
    return list_usb(USB_PRODUCT_ID)


class ScopePane(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(12, 9))
        self.app = app
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.screen_job = None
        self.record_job = None
        self.recording = None
        self.next_frame = 0
        self.next_record = 0
        self.prefer_screen = False
        self.screen_error = False
        self.disconnecting = False
        self.opening_connection = None
        self.released = False
        self.frame_started = 0
        self.frame_requested = False
        self.screen_window = None
        self.large_screen = None
        self.driver = None
        self.state = None
        self.simulation = False
        self.loading_form = False
        self.channel_drafts = {}
        self.selected_channel = "CH1"
        self.trigger_dirty = False
        self.channel_hint = tk.StringVar(value="参数已读取")
        self.trigger_hint = tk.StringVar(value="参数已读取")
        self.address = tk.StringVar()
        self.identity = tk.StringVar(value="DHO4204 · 未连接")
        self.trigger_status = tk.StringVar(value="触发状态：—")
        self.status = tk.StringVar(value="使用后面板 USB DEVICE 接口连接示波器")
        self.screen_status = tk.StringVar(value="等待示波器连接")
        self.record_status = tk.StringVar(value="未记录")
        self.controls = []
        self.build()
        self.update_controls()
        self.after(40, self.poll)

    @property
    def busy(self):
        return self.job is not None or self.recording is not None or self.disconnecting

    @property
    def communication_failed(self):
        return self.driver is not None and getattr(self.driver.connection, "failed", False)

    def build(self):
        heading = ttk.Frame(self)
        heading.pack(fill="x", pady=(0, 4))
        ttk.Label(heading, text="DHO4204", style="Section.TLabel").pack(side="left")
        ttk.Button(heading, text="设备连接", command=lambda: self.app.notebook.select(self.app.connections)).pack(side="right")
        identity_bar = ttk.Frame(self)
        identity_bar.pack(fill="x", pady=(9, 6))
        ttk.Label(identity_bar, textvariable=self.identity, style="Muted.TLabel").pack(side="left")
        ttk.Label(identity_bar, textvariable=self.trigger_status, style="State.TLabel").pack(side="right")

        status_bar = ttk.Frame(self)
        status_bar.pack(side="bottom", fill="x", pady=(5, 0))
        ttk.Label(status_bar, textvariable=self.status, style="Muted.TLabel", wraplength=850).pack(side="left")
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 8))
        for action in ACQUISITION_COMMANDS:
            self.button(toolbar, action, lambda name=action: self.acquisition(name)).pack(side="left", padx=(0, 5))
        self.button(toolbar, "放大屏幕", self.enlarge).pack(side="left", padx=(9, 0))
        self.resume_screen_button = self.button(toolbar, "重试屏幕", self.resume_screen)
        self.resume_screen_button.pack(side="left", padx=(5, 0))
        self.button(toolbar, "导出 CSV", self.export).pack(side="right")
        self.button(toolbar, "读取仪器参数", self.read_settings).pack(side="right", padx=(0, 6))

        recording_bar = ttk.Frame(self)
        recording_bar.pack(fill="x", pady=(0, 8))
        ttk.Label(recording_bar, text="完整波形自动保存", style="State.TLabel").pack(side="left", padx=(0, 9))
        self.start_record_button = ttk.Button(recording_bar, text="开始保存", command=self.start_recording,
                                              style="Primary.TButton")
        self.stop_record_button = ttk.Button(recording_bar, text="停止保存", command=self.stop_recording)
        self.start_record_button.pack(side="left", padx=(0, 5))
        self.stop_record_button.pack(side="left", padx=(0, 9))
        ttk.Label(recording_bar, text="自动等待触发 → 保存完整内存 → 下一次采集", style="Muted.TLabel").pack(side="left")
        ttk.Label(self, textvariable=self.record_status, style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(0, 3))
        ttk.Label(self, text="时基与存储深度决定每次记录范围，请覆盖整段信号。传输期间有采集空档；停止保存后仪器保持停止。",
                  style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(0, 8))

        content = ttk.Frame(self)
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        monitor = ttk.Frame(content)
        monitor.grid(row=0, column=0, sticky="nsew", padx=(0, 9))
        control_side = ttk.Frame(content)
        control_side.grid(row=0, column=1, sticky="new")
        settings_tabs = ttk.Notebook(control_side)
        settings_tabs.pack(fill="x")
        channel_tab = ttk.Frame(settings_tabs, padding=4)
        trigger_tab = ttk.Frame(settings_tabs, padding=4)
        settings_tabs.add(channel_tab, text="通道")
        settings_tabs.add(trigger_tab, text="时基与触发")
        self.build_channel_settings(channel_tab)
        self.build_trigger_settings(trigger_tab)
        self.channel_variables = (self.displayed, self.vscale, self.offset, self.coupling, self.probe)
        self.trigger_variables = (self.timebase, self.timebase_unit, self.source, self.slope, self.level, self.sweep)
        for variable in self.channel_variables:
            variable.trace_add("write", self.channel_edited)
        for variable in self.trigger_variables:
            variable.trace_add("write", self.trigger_edited)
        self.build_measurement(monitor)
        ttk.Label(monitor, textvariable=self.screen_status, style="Muted.TLabel").pack(side="bottom", anchor="w", pady=(4, 5))
        self.screen = ScopeScreen(monitor)
        self.screen.pack(fill="both", expand=True)
        self.screen.bind("<Double-1>", lambda _: self.enlarge())

    def button(self, parent, label, command, primary=False):
        button = ttk.Button(parent, text=label, command=command, style="Primary.TButton" if primary else "TButton")
        self.controls.append(button)
        return button

    @staticmethod
    def form_row(parent, row, label, variable, choices=None, width=12):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 10))
        if choices is None:
            widget = ttk.Entry(parent, textvariable=variable, width=width)
        else:
            widget = ttk.Combobox(parent, textvariable=variable, values=choices, width=width, state="readonly")
        widget.grid(row=row, column=1, sticky="ew")
        return widget

    def build_channel_settings(self, parent):
        panel = ttk.LabelFrame(parent, text="通道", padding=(10, 6))
        panel.pack(fill="x", pady=(0, 7))
        panel.columnconfigure(1, weight=1)
        self.channel = tk.StringVar(value="CH1")
        self.displayed = tk.BooleanVar(value=True)
        self.vscale = tk.StringVar(value="0.2")
        self.offset = tk.StringVar(value="0")
        self.coupling = tk.StringVar(value="DC")
        self.probe = tk.StringVar(value="1")
        selector = self.form_row(panel, 0, "编辑通道", self.channel, CHANNEL_NAMES)
        selector.bind("<<ComboboxSelected>>", self.change_channel)
        ttk.Checkbutton(panel, text="开启通道显示", variable=self.displayed).grid(row=1, column=0, columnspan=2, sticky="w")
        self.form_row(panel, 2, "垂直档位 (V/div)", self.vscale)
        self.form_row(panel, 3, "垂直偏移 (V)", self.offset)
        self.form_row(panel, 4, "耦合", self.coupling, COUPLINGS)
        self.form_row(panel, 5, "探头倍率 (×)", self.probe, [f"{ratio:g}" for ratio in PROBES])
        self.button(panel, "应用通道设置", self.apply_channel).grid(row=6, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        feedback = ttk.Frame(panel)
        feedback.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        ttk.Label(feedback, textvariable=self.channel_hint, style="Muted.TLabel").pack(side="left")
        ttk.Button(feedback, text="撤销", width=4, command=self.reset_channel).pack(side="right")

    def build_trigger_settings(self, parent):
        panel = ttk.LabelFrame(parent, text="时基与边沿触发", padding=(10, 6))
        panel.pack(fill="x")
        panel.columnconfigure(1, weight=1)
        self.timebase = tk.StringVar(value="200")
        self.timebase_unit = tk.StringVar(value="µs")
        self.source = tk.StringVar(value="CH1")
        self.slope = tk.StringVar(value="上升沿")
        self.level = tk.StringVar(value="0")
        self.sweep = tk.StringVar(value="自动")
        self.trigger_mode = tk.StringVar(value="当前触发：—")
        ttk.Label(panel, textvariable=self.trigger_mode, style="Muted.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(panel, text="时基 (/div)").grid(row=1, column=0, sticky="w", pady=3, padx=(0, 10))
        time_editor = ttk.Frame(panel)
        time_editor.grid(row=1, column=1, sticky="ew")
        ttk.Entry(time_editor, textvariable=self.timebase, width=7).pack(side="left", fill="x", expand=True)
        ttk.Combobox(time_editor, textvariable=self.timebase_unit, state="readonly", values=list(TIME_UNITS),
                     width=3).pack(side="left", padx=(4, 0))
        self.form_row(panel, 2, "触发源", self.source, list(TRIGGER_SOURCES))
        self.form_row(panel, 3, "边沿", self.slope, list(SLOPES))
        self.form_row(panel, 4, "电平 (V)", self.level)
        self.form_row(panel, 5, "触发方式", self.sweep, list(SWEEPS))
        self.button(panel, "应用时基与触发", self.apply_trigger).grid(
            row=6, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        feedback = ttk.Frame(panel)
        feedback.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        ttk.Label(feedback, textvariable=self.trigger_hint, style="Muted.TLabel").pack(side="left")
        ttk.Button(feedback, text="撤销", width=4, command=self.reset_trigger).pack(side="right")

    def build_measurement(self, parent):
        panel = ttk.LabelFrame(parent, text="仪器测量", padding=(8, 6))
        panel.pack(side="bottom", fill="x")
        bar = ttk.Frame(panel)
        bar.pack(fill="x")
        self.measure_channel = tk.StringVar(value="CH1")
        ttk.Combobox(bar, state="readonly", textvariable=self.measure_channel, values=CHANNEL_NAMES,
                     width=5).pack(side="left")
        self.button(bar, "读取测量", self.measure).pack(side="left", padx=6)
        self.measurements = tk.StringVar(value="峰峰值、频率、有效值、平均值、正占空比")
        ttk.Label(panel, textvariable=self.measurements, wraplength=560).pack(anchor="w", pady=(4, 0))

    def update_controls(self):
        available = self.driver is not None and not self.busy and not self.communication_failed
        for widget in self.controls:
            widget.configure(state="normal" if available else "disabled")
            if str(widget.cget("text")) in {"运行", "单次"}:
                widget.configure(state="normal" if available and self.state is not None and not self.pending_settings else "disabled")
        if hasattr(self, "connect_button"):
            for widget in (self.connect_button, self.demo_button):
                widget.configure(state="normal" if not self.driver and not self.busy else "disabled")
            self.disconnect_button.configure(state="normal" if self.driver is not None and not self.disconnecting else "disabled")
            self.resources.configure(state="readonly" if not self.driver and not self.busy else "disabled")
            self.app.connections.refresh()
        idle_recording = available and self.recording is None
        self.start_record_button.configure(state="normal" if idle_recording and self.state is not None and not self.pending_settings else "disabled")
        can_stop = self.recording is not None and not self.recording.stop_requested.is_set()
        self.stop_record_button.configure(state="normal" if can_stop else "disabled")
        self.resume_screen_button.configure(state="normal" if available and self.screen_error else "disabled")

    def log(self, message):
        self.app.log(f"[DHO4204] {message}")

    def run(self, title, operation, callback):
        if getattr(self.app, "closing", False):
            return
        if self.busy:
            self.status.set("请先等待当前操作或停止完整保存，再执行其它操作。")
            return
        if self.communication_failed:
            self.status.set("USB 会话已中断，请先断开并重新连接示波器。")
            return
        self.status.set(f"正在{title}…")
        # Serial executor gives the action the next slot after an in-flight screen frame.
        self.job = (self.worker.submit(operation), title, callback)
        self.update_controls()

    def poll(self):
        if getattr(self.app, "closing", False):
            return
        if self.screen_job and not self.screen_job.done() and monotonic() - self.frame_started > .8:
            self.screen_status.set("正在等待屏幕数据；点击设备连接页的「断开」可取消，不必等待 USB 返回。")
        if self.recording and self.record_job and not self.record_job.done():
            state = "正在停止，保留已完成记录" if self.recording.stop_requested.is_set() else self.recording.progress
            self.record_status.set(f"{state} · 已保存 {self.recording.batches} 次 / {self.recording.samples:,} 点")
            if self.recording.progress.startswith("保存第"):
                self.screen_status.set("正在保存完整内存，屏幕镜像暂缓更新")
        if self.screen_job and self.screen_job.done():
            future = self.screen_job
            self.screen_job = None
            try:
                self.show_frame(*future.result())
            except Exception as exc:
                if not self.screen_error:
                    self.log(f"读取仪器屏幕失败：{exc}")
                self.screen_error = True
                self.screen_status.set("屏幕读取失败，已暂停；请断开重连。" if self.communication_failed else "屏幕读取失败，已暂停；可点击「重试屏幕」。")
                if self.communication_failed:
                    self.state = None
                    self.status.set("USB 通信失败，未再发送查询；可直接断开或退出软件。")
                    if self.recording:
                        self.recording.request_stop()
                        if self.record_job is None:
                            self.record_job = self.worker.submit(self.recording.sample, self.driver)
                self.update_controls()
        if self.record_job and self.record_job.done():
            future = self.record_job
            self.record_job = None
            self.finish_record_batch(future)
        if self.job and self.job[0].done():
            future, title, callback = self.job
            self.job = None
            try:
                result = future.result()
                self.status.set(f"{title}完成。")
                callback(result)
            except Exception as exc:
                self.state = None
                self.trigger_status.set("触发状态：未确认，请重新读取")
                self.status.set(f"{title}失败：{exc}")
                self.log(f"{title}失败：{exc}")
                messagebox.showerror(title, str(exc), parent=self)
            self.update_controls()
        self.schedule_background()
        self.after(15 if self.screen_job or self.record_job or self.job else 45, self.poll)

    def schedule_background(self):
        if not self.driver or self.disconnecting or self.released or self.communication_failed or self.job or self.screen_job or self.record_job:
            return
        now = monotonic()
        visible = self.winfo_viewable() or (self.large_screen and self.large_screen.winfo_viewable())
        screen_due = visible and not self.screen_error and now >= self.next_frame
        record_due = self.recording is not None and now >= self.next_record
        if record_due and not (screen_due and self.prefer_screen):
            self.next_record = now + .1
            self.prefer_screen = True
            self.record_job = self.worker.submit(self.recording.sample, self.driver)
        elif screen_due:
            if not self.frame_requested:
                self.log("开始屏幕读取 :DISP:DATA? JPG（独立通信进程，整体超时保护）")
                self.frame_requested = True
            self.next_frame = now + .1
            self.prefer_screen = False
            self.frame_started = monotonic()
            self.screen_job = self.worker.submit(self.driver.screen)

    def resume_screen(self):
        if self.driver is not None and not self.busy and not self.communication_failed:
            self.screen_error = False
            self.frame_requested = False
            self.next_frame = 0
            self.screen_status.set("准备重新读取示波器屏幕")
            self.update_controls()

    def scan(self):
        self.app.connections.scan()

    def connect(self, simulate=False):
        if self.driver is not None or self.busy or self.released:
            return
        address = self.address.get()
        if not simulate and not address:
            self.status.set("请在「设备连接」页扫描并选择示波器。")
            return

        def operation():
            if self.released:
                raise RuntimeError("软件已退出，已取消连接示波器。")
            connection = ScopeSimulator() if simulate else ScopeProcess()
            self.opening_connection = connection
            try:
                if self.released:
                    raise RuntimeError("软件已退出，已取消连接示波器。")
                if not simulate:
                    connection.open(address)
                if self.released:
                    raise RuntimeError("软件已退出，已取消连接示波器。")
                driver = DHO4204(connection, self.log)
                serial, firmware = driver.identify()
                return driver, serial, firmware, driver.read_settings()
            except Exception:
                connection.close()
                self.opening_connection = None
                raise

        def complete(result):
            self.driver, serial, firmware, state = result
            self.opening_connection = None
            self.simulation = simulate
            mode = "模拟设备" if simulate else "USB 已连接"
            self.identity.set(f"{mode}  ·  {serial}  ·  固件 {firmware}")
            self.channel_drafts.clear()
            self.trigger_dirty = False
            self.show_state(state)
            self.next_frame = 0
            self.screen_error = False
            self.frame_requested = False
            self.screen.show(None, "正在获取示波器屏幕…")
            self.screen_status.set("等待首帧")

        self.run("连接模拟示波器" if simulate else "连接示波器", operation, complete)

    def disconnect(self):
        if self.driver is None or self.disconnecting:
            return
        recording = self.recording
        driver = self.driver
        self.disconnecting = True
        if recording:
            recording.request_stop()
        for future in (self.screen_job, self.record_job, self.job[0] if self.job else None):
            if future is not None: future.cancel()
        self.screen_job = self.record_job = self.job = None
        self.driver = self.state = self.recording = None
        self.close_screen_window()
        abort = getattr(driver.connection, "abort", None)
        if abort is not None:
            abort()
        self.screen.show(None, "正在断开示波器 USB 会话…")
        self.screen_status.set("已取消屏幕读取，正在释放连接")
        self.status.set("正在断开；不等待屏幕读取返回。")

        def operation():
            errors = []
            try:
                if recording:
                    try: recording.close()
                    except Exception as error: errors.append(str(error))
            finally:
                try: driver.close()
                except Exception as error: errors.append(str(error))
            return errors

        def complete(errors):
            self.disconnecting = False
            if recording:
                self.record_status.set(f"已关闭保存文件；保留 {recording.batches} 次完整记录。")
            self.driver = None
            self.state = None
            self.close_screen_window()
            self.screen.show(None, "连接示波器后自动显示仪器屏幕")
            self.identity.set("DHO4204 · 未连接")
            self.trigger_status.set("触发状态：—")
            self.trigger_mode.set("当前触发：—")
            self.screen_status.set("等待示波器连接")
            self.measurements.set("峰峰值、频率、有效值、平均值、正占空比")
            self.status.set("示波器 USB 已断开；采集状态以仪器本体为准。")
            for error in errors: self.log(f"断开时未确认的清理操作：{error}")

        self.job = (self.worker.submit(operation), "断开示波器连接", complete)
        self.update_controls()

    def release(self):
        if self.released:
            return
        self.released = True
        self.close_screen_window()
        if self.opening_connection:
            abort = getattr(self.opening_connection, "abort", None)
            if abort: abort()
        if not self.disconnecting:
            for future in (self.screen_job, self.record_job, self.job[0] if self.job else None):
                if future: future.cancel()
        if self.driver:
            abort = getattr(self.driver.connection, "abort", None)
            if abort: abort()
        recording, driver = self.recording, self.driver
        if recording: recording.request_stop()
        def cleanup():
            try:
                if recording: recording.close()
            finally:
                if driver: driver.close()
        future = self.worker.submit(cleanup)
        self.worker.shutdown(wait=False)
        return future

    def show_status(self, state):
        self.trigger_status.set(f"触发状态：{TRIGGER_STATUS.get(state, state)}")

    def show_state(self, state):
        self.state = state
        self.show_channel()
        if not self.trigger_dirty:
            self.fill_trigger(state)
        self.show_status(state.status)

    def fill_trigger(self, state):
        self.loading_form = True
        unit = time_unit(state.timebase)
        self.timebase.set(f"{state.timebase / TIME_UNITS[unit]:.9g}")
        self.timebase_unit.set(unit)
        trigger = state.trigger
        self.source.set(pick_name(TRIGGER_SOURCES, trigger.source))
        self.slope.set(pick_name(SLOPES, trigger.slope))
        self.level.set(f"{trigger.level:.9g}")
        self.sweep.set(pick_name(SWEEPS, trigger.sweep))
        self.trigger_mode.set("当前触发：边沿" if trigger.mode == "EDGE" else f"当前触发：{trigger.mode}")
        self.loading_form = False
        self.trigger_hint.set("与仪器一致")

    def show_channel(self):
        if self.state is None:
            return
        self.loading_form = True
        self.selected_channel = self.channel.get()
        draft = self.channel_drafts.get(self.selected_channel)
        if draft is not None:
            for variable, value in zip(self.channel_variables, draft):
                variable.set(value)
            self.loading_form = False
            self.channel_hint.set("已修改，点击应用后生效")
            return
        channel = self.state.channels[int(self.channel.get()[-1])]
        self.displayed.set(channel.displayed)
        self.vscale.set(f"{channel.scale:.9g}")
        self.offset.set(f"{channel.offset:.9g}")
        self.coupling.set(channel.coupling)
        self.probe.set(f"{channel.probe:g}")
        self.loading_form = False
        self.channel_hint.set("与仪器一致")

    def change_channel(self, _=None):
        self.show_channel()

    def reset_channel(self):
        self.channel_drafts.pop(self.channel.get(), None)
        self.show_channel()
        self.update_controls()

    def reset_trigger(self):
        if self.state:
            self.trigger_dirty = False
            self.fill_trigger(self.state)
            self.update_controls()

    def channel_edited(self, *_):
        if not self.loading_form:
            self.channel_drafts[self.selected_channel] = tuple(variable.get() for variable in self.channel_variables)
            self.channel_hint.set("已修改，点击应用后生效")
            self.update_controls()

    def trigger_edited(self, *_):
        if not self.loading_form:
            self.trigger_dirty = True
            self.trigger_hint.set("已修改，点击应用后生效")
            self.update_controls()

    @property
    def pending_settings(self):
        return bool(self.channel_drafts) or self.trigger_dirty

    def read_settings(self):
        self.run("回读示波器设置", self.driver.read_settings, self.show_state)

    def apply_channel(self):
        channel = int(self.channel.get()[-1])
        try:
            settings = Channel(self.displayed.get(), val(self.vscale.get(), "垂直档位"), val(self.offset.get(), "偏移"),
                               self.coupling.get(), val(self.probe.get(), "探头倍率"))
        except ValueError as exc:
            messagebox.showerror("检查通道设置", str(exc), parent=self)
            return

        def operation():
            self.driver.set_channel(channel, settings)
            return self.driver.read_settings()

        def complete(state):
            self.channel_drafts.pop(f"CH{channel}", None)
            self.show_state(state)

        self.run(f"应用 CH{channel} 设置", operation, complete)

    def apply_trigger(self):
        try:
            scale = val(self.timebase.get(), "时基") * TIME_UNITS[self.timebase_unit.get()]
            trigger = Trigger("EDGE", TRIGGER_SOURCES[self.source.get()], SLOPES[self.slope.get()],
                              val(self.level.get(), "触发电平"), SWEEPS[self.sweep.get()])
        except (KeyError, ValueError):
            messagebox.showerror("检查时基和触发", "请选择时基单位、触发源、边沿和触发方式，并输入有效数值。", parent=self)
            return
        def complete(state):
            self.trigger_dirty = False
            self.show_state(state)

        self.run("应用时基和边沿触发", lambda: self.driver.set_time_trigger(scale, trigger), complete)

    def acquisition(self, action):
        if action in {"运行", "单次"} and (self.pending_settings or self.state is None):
            self.status.set("通道/触发参数尚未应用或状态未确认，请先应用、撤销或重新读取，再开始采集。")
            return
        expected = self.state
        def operation():
            status = self.driver.command(action, expected=expected if action in {"运行", "单次"} else None)
            return self.driver.read_settings() if action in {"自动设置", "运行", "单次"} else status

        def complete(status):
            if action in {"自动设置", "运行", "单次"}:
                self.show_state(status)
            else:
                self.show_status(status)

        self.run(action, operation, complete)

    def show_frame(self, frame, status):
        self.screen_error = False
        if self.winfo_viewable():
            self.screen.show(frame)
        if self.large_screen:
            self.large_screen.show(frame)
        self.show_status(status)
        mode = "模拟屏幕" if self.simulation else "示波器屏幕"
        self.screen_status.set(f"{mode} · 更新于 {datetime.now():%H:%M:%S}")

    def enlarge(self):
        if not self.driver:
            return
        if self.screen_window:
            self.screen_window.lift()
            return
        self.screen_window = tk.Toplevel(self)
        self.screen_window.title("DHO4204 · 屏幕镜像")
        self.screen_window.geometry("1024x640")
        self.screen_window.protocol("WM_DELETE_WINDOW", self.close_screen_window)
        self.screen_window.bind("<Escape>", lambda _: self.close_screen_window())
        self.large_screen = ScopeScreen(self.screen_window)
        self.large_screen.pack(fill="both", expand=True)
        self.large_screen.show(self.screen.frame, self.screen.hint)

    def close_screen_window(self):
        if self.screen_window:
            self.screen_window.destroy()
            self.screen_window = None
            self.large_screen = None

    def measure(self):
        selected = self.measure_channel.get()
        channel = int(selected[-1])

        def complete(values):
            formatted = [f"{label} {'—' if values[key] is None else f'{values[key]:.5g} {unit}'}"
                         for key, (label, unit) in METRICS.items()]
            self.measurements.set(f"{selected}  " + "  ·  ".join(formatted))

        self.run(f"测量 {selected}", lambda: self.driver.measure(channel), complete)

    def start_recording(self):
        if self.busy or self.driver is None or self.state is None or self.pending_settings:
            self.status.set("请先完成连接和参数确认，应用或撤销通道/触发修改，再开始完整保存。")
            return
        expected = self.state
        folder = filedialog.askdirectory(parent=self, title="选择完整波形保存文件夹", mustexist=True)
        if not folder:
            return

        def operation():
            self.driver.verify_settings(expected)
            recording = ScopeRecording(folder, self.simulation)
            try:
                recording.begin(self.driver)
            except Exception:
                try:
                    recording.close()
                except Exception as exc:
                    self.log(f"启动失败后的清理未确认：{exc}")
                raise
            return recording

        def complete(recording):
            self.recording = recording
            self.next_record = 0
            self.record_status.set(f"等待触发完成 · {recording.path.name}")
            self.trigger_mode.set("自动完整保存中 · 单次采集")
            self.log(f"开始自动保存完整采集记录：{recording.path}")

        self.run("开始完整波形自动保存", operation, complete)

    def finish_record_batch(self, future):
        recording = self.recording
        if recording is None:
            return
        try:
            batches, samples, count = future.result()
        except Exception as exc:
            self.recording = None
            self.worker.submit(recording.close)
            self.record_status.set(f"记录已中断 · 已保存 {recording.batches} 批 / {recording.samples} 点")
            self.log(f"连续记录中断：{recording.path}\n{exc}")
            if recording.cleanup_error:
                self.log(f"停止采集或恢复触发未确认：{recording.cleanup_error}")
            self.trigger_mode.set("记录已中断，请重新读取仪器参数")
            self.trigger_status.set("触发状态：需重新读取")
            self.update_controls()
            messagebox.showerror("连续记录中断", f"{exc}\n文件：{recording.path}", parent=self)
            return
        if recording.closed:
            self.show_record_closed(recording)
            return
        self.record_status.set(f"{recording.progress} · {batches} 次 / {samples:,} 点 · {recording.path.name}")

    def show_record_closed(self, recording):
        if self.recording is recording:
            self.recording = None
            self.record_status.set(f"已保存 {recording.batches} 次完整采集 / {recording.samples:,} 点 · {recording.path.name}")
            self.show_status("STOP")
            self.status.set("完整波形保存已停止。仪器保持停止，点击「运行」可恢复采集。")
            if self.state:
                self.state = replace(self.state, trigger=replace(self.state.trigger, sweep=recording.original_sweep), status="STOP")
                if not self.trigger_dirty:
                    self.fill_trigger(self.state)
                else:
                    self.trigger_mode.set("完整保存已停止，待编辑参数未写入")
            self.log(f"已关闭记录文件：{recording.path}")
            self.update_controls()

    def stop_recording(self):
        recording = self.recording
        if recording:
            recording.request_stop()
            self.record_status.set("正在停止；未完成的一次采集不计入保存文件。")
            self.next_record = 0
            self.update_controls()

    def export(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv",
                                           initialfile="DHO4204_波形.csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return

        def operation():
            traces, status = self.driver.capture()
            if not traces:
                raise ValueError("请开启至少一个模拟通道后再导出。")
            export_csv(path, traces)
            return status

        self.run("导出波形 CSV", operation, self.show_status)
