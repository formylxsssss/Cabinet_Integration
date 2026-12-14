"""DP711 single-output control, with distinct edit values and instrument readback."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from time import monotonic
import tkinter as tk
from tkinter import messagebox, ttk

from .dg4202 import val
from .dp711 import DP711, PowerSettings
from .power_extras_ui import PowerExtras
from .power_simulator import PowerSimulator
from .serial_scpi import BAUD_RATES, PARITIES, SerialSCPI


class PowerPane(ttk.Frame):
    connection_hint = "USB 转 RS232 · 8 数据位 / 1 停止位 · 无流控 · 线端 TX→仪器 3、RX→仪器 2、GND→5"

    def __init__(self, parent, app):
        super().__init__(parent, padding=16)
        self.app = app
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.driver = None
        self.state = None
        self.simulation = False
        self.address = tk.StringVar()
        self.baud = tk.StringVar(value="9600")
        self.parity = tk.StringVar(value="无校验")
        self.baud_choices = [str(rate) for rate in BAUD_RATES]
        self.parity_choices = list(PARITIES)
        self.identity = tk.StringVar(value="DP711 · 未连接")
        self.status = tk.StringVar(value="请在设备连接页选择电源串口和通信参数。")
        self.inputs = {name: tk.StringVar(value=value) for name, value in
                       (("voltage", "5"), ("current", "0.1"), ("ovp", "6"), ("ocp", "0.2"))}
        self.ovp_enabled = tk.BooleanVar(value=True)
        self.ocp_enabled = tk.BooleanVar(value=True)
        self.auto_read = tk.BooleanVar(value=False)
        self.output_text = tk.StringVar(value="输出 · 未知")
        self.settings_text = tk.StringVar(value="等待仪器回读")
        self.measurement_text = tk.StringVar(value="电压 — V     电流 — A     功率 — W")
        self.protection_text = tk.StringVar(value="保护状态未知")
        self.options_text = tk.StringVar(value="标准分辨率 10 mV / 10 mA；连接后自动识别已安装选件。")
        self.edit_text = tk.StringVar(value="设置参数后点击应用，确认回读后启用输出。")
        self.dirty = False
        self.loading = False
        self.next_read = 0
        self.build()
        for variable in (*self.inputs.values(), self.ovp_enabled, self.ocp_enabled):
            variable.trace_add("write", self.edited)
        self.update_controls()
        self.after(60, self.poll)

    @property
    def busy(self):
        return self.job is not None

    def build(self):
        scrollbar = ttk.Scrollbar(self, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        canvas = self.canvas = tk.Canvas(self, highlightthickness=0, background="#f0f4f8", yscrollcommand=scrollbar.set)
        canvas.pack(fill="both", expand=True)
        scrollbar.configure(command=canvas.yview)
        body = ttk.Frame(canvas)
        window = canvas.create_window(0, 0, window=body, anchor="nw")
        body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))

        def wheel(event):
            if self.app.notebook.select() == str(self) and event.widget.winfo_class() not in {"TCombobox", "TSpinbox"}:
                step = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120)
                canvas.yview_scroll(step, "units")

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.app.root.bind(event, wheel, add="+")
        heading = ttk.Frame(body)
        heading.pack(fill="x", pady=(0, 8))
        ttk.Label(heading, text="DP711 可调直流电源", style="Section.TLabel").pack(side="left")
        ttk.Button(heading, text="设备连接", command=lambda: self.app.notebook.select(self.app.connections)).pack(side="right")
        ttk.Label(body, textvariable=self.identity, style="Muted.TLabel").pack(anchor="w")
        ttk.Label(body, text="额定 30 V / 5 A / 150 W · 单路输出",
                  style="Muted.TLabel").pack(anchor="w", pady=(5, 12))
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 12))
        self.read_button = ttk.Button(bar, text="读取仪器参数", command=self.refresh)
        self.read_button.pack(side="left")
        ttk.Checkbutton(bar, text="自动回读", variable=self.auto_read).pack(side="left", padx=12)
        ttk.Label(bar, text="面板改参后可重新读取；有待写入参数时保留编辑值。", style="Muted.TLabel").pack(side="left")
        tabs = self.tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True)
        output_page = ttk.Frame(tabs, padding=14)
        tabs.add(output_page, text="输出与保护")
        area = ttk.Frame(output_page)
        area.pack(fill="x")
        area.columnconfigure(0, weight=1, uniform="power")
        area.columnconfigure(1, weight=1, uniform="power")
        editor = ttk.LabelFrame(area, text="设置输出与保护", padding=16)
        editor.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        editor.columnconfigure(1, weight=1)
        self.spinboxes = []
        for row, (name, title, maximum, unit) in enumerate((
                ("voltage", "设定电压", 32, "V"), ("current", "电流上限", 5.3, "A"),
                ("ovp", "过压保护阈值", 33, "V"), ("ocp", "过流保护阈值", 5.5, "A"))):
            ttk.Label(editor, text=title).grid(row=row, column=0, sticky="w", padx=(0, 16), pady=8)
            spin = ttk.Spinbox(editor, from_=0 if row < 2 else .01, to=maximum, increment=.01,
                               textvariable=self.inputs[name], width=16)
            spin.grid(row=row, column=1, sticky="ew")
            self.spinboxes.append(spin)
            ttk.Label(editor, text=unit).grid(row=row, column=2, padx=(8, 0))
        protections = ttk.Frame(editor)
        protections.grid(row=4, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Checkbutton(protections, text="启用过压保护", variable=self.ovp_enabled).pack(side="left")
        ttk.Checkbutton(protections, text="启用过流保护", variable=self.ocp_enabled).pack(side="left", padx=(12, 0))
        self.apply_button = ttk.Button(editor, text="应用参数（保持输出关闭）", command=self.apply, style="Primary.TButton")
        self.apply_button.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(12, 6))
        ttk.Label(editor, textvariable=self.edit_text, style="Muted.TLabel", wraplength=440).grid(
            row=6, column=0, columnspan=3, sticky="w")
        readback = ttk.LabelFrame(area, text="仪器回读", padding=16)
        readback.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.output_label = ttk.Label(readback, textvariable=self.output_text, style="State.TLabel")
        self.output_label.pack(anchor="w", pady=(0, 12))
        ttk.Label(readback, textvariable=self.measurement_text, style="State.TLabel", wraplength=440).pack(anchor="w")
        ttk.Label(readback, textvariable=self.settings_text, wraplength=440).pack(anchor="w", pady=12)
        ttk.Label(readback, textvariable=self.protection_text, wraplength=440).pack(anchor="w")
        actions = ttk.Frame(readback)
        actions.pack(fill="x", pady=(16, 8))
        self.on_button = ttk.Button(actions, text="启用输出", command=self.enable, style="Primary.TButton")
        self.off_button = ttk.Button(actions, text="关闭输出", command=lambda: self.run("关闭输出", self.driver.disable))
        self.on_button.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.off_button.pack(side="left", fill="x", expand=True)
        self.load_button = ttk.Button(readback, text="载入回读到输入框", command=self.load_readback)
        self.load_button.pack(fill="x")
        tools = ttk.Frame(output_page)
        tools.pack(fill="x", pady=(16, 8))
        self.clear_button = ttk.Button(tools, text="清除保护报警", command=lambda: self.run("清除保护报警", self.driver.clear_protection))
        self.clear_button.pack(side="left")
        self.timer_button = ttk.Button(tools, text="停止定时并关闭输出", command=lambda: self.run("停止定时输出", self.driver.disable))
        self.timer_button.pack(side="left", padx=8)
        ttk.Label(output_page, textvariable=self.options_text, style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(5, 0))
        ttk.Label(output_page, text="编程范围：电压 0～32 V，限流 0～5.3 A；过压阈值最高 33 V，过流阈值最高 5.5 A。",
                  style="Muted.TLabel", wraplength=980).pack(anchor="w", pady=(6, 0))
        ttk.Label(output_page, text="电流上限用于限流，不代表负载一定会流过该电流。CV 为恒压，CC 为恒流，UR 为未稳态。\n"
                  "清除保护前请排除触发原因；清除后保持输出关闭。断开软件不会自动关闭硬件输出。",
                  style="Muted.TLabel", wraplength=980).pack(anchor="w", pady=10)
        self.extras = PowerExtras(self, tabs)
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(6, 0))

    def log(self, message):
        self.app.log(f"[DP711] {message}")

    def edited(self, *_):
        if not self.loading:
            self.dirty = True
            self.edit_text.set("已修改 · 尚未写入仪器，点击应用后生效。")
            self.update_controls()

    def load_readback(self):
        if self.state is None:
            return
        self.loading = True
        try:
            for name, variable in self.inputs.items():
                variable.set(f"{getattr(self.state.settings, name):g}")
            self.ovp_enabled.set(self.state.settings.ovp_enabled)
            self.ocp_enabled.set(self.state.settings.ocp_enabled)
        finally:
            self.loading = False
        self.dirty = False
        self.edit_text.set("输入框与最近仪器回读一致。")
        self.update_controls()

    def show_state(self, state):
        self.state = state
        if state is None:
            self.output_text.set("输出 · 未知")
            self.measurement_text.set("电压 — V     电流 — A     功率 — W")
            self.settings_text.set("未确认仪器状态，请读取参数或重新连接。")
            self.protection_text.set("保护状态未知")
        else:
            settings = state.settings
            self.output_text.set(f"输出 · {'已开启' if state.output else '已关闭'} · {state.mode}")
            self.measurement_text.set(f"{state.voltage:g} V     {state.current:g} A     {state.power:g} W")
            self.settings_text.set(f"设定电压 {settings.voltage:g} V · 电流上限 {settings.current:g} A\n"
                                   f"过压 {settings.ovp:g} V（{'开' if settings.ovp_enabled else '关'}）\n"
                                   f"过流 {settings.ocp:g} A（{'开' if settings.ocp_enabled else '关'}）\n"
                                   f"回读时间 {datetime.now():%H:%M:%S}")
            faults = [name for name, tripped in (("过压", state.ovp_tripped), ("过流", state.ocp_tripped)) if tripped]
            protection = "报警：" + "、".join(faults) if faults else "未检测到过压/过流报警"
            self.protection_text.set(protection + ("\n定时输出运行中，请先停止定时再修改参数。" if state.timer_on else ""))
            if not self.dirty:
                self.load_readback()
        self.output_label.configure(style="OutputOn.TLabel" if state and state.output else "State.TLabel")

    def update_controls(self):
        ready = self.driver is not None and not self.busy
        known = ready and self.state is not None
        for button in (self.read_button, self.off_button, self.clear_button):
            button.configure(state="normal" if ready else "disabled")
        self.apply_button.configure(state="normal" if ready and not (self.state and self.state.timer_on) else "disabled")
        self.on_button.configure(state="normal" if known and not self.dirty and not (self.state.output or self.state.ovp_tripped or self.state.ocp_tripped or self.state.timer_on) else "disabled")
        self.load_button.configure(state="normal" if known else "disabled")
        self.timer_button.configure(state="normal" if known and self.state.timer_on else "disabled")
        self.extras.update_controls()
        if hasattr(self, "connect_button"):
            disconnected = self.driver is None and not self.busy
            for button in (self.connect_button, self.demo_button):
                button.configure(state="normal" if disconnected else "disabled")
            self.disconnect_button.configure(state="normal" if ready else "disabled")
            for selector in (self.resources, self.baud_selector, self.parity_selector):
                selector.configure(state="readonly" if disconnected else "disabled")
            self.app.connections.refresh()

    def run(self, title, operation, callback=None, quiet=False):
        if getattr(self.app, "closing", False):
            return
        if self.busy:
            return
        if not quiet:
            self.status.set(f"正在{title}…")
        self.job = self.worker.submit(operation), title, callback, quiet
        self.update_controls()

    def poll(self):
        if getattr(self.app, "closing", False):
            return
        if self.job and self.job[0].done():
            future, title, callback, quiet = self.job
            self.job = None
            try:
                result = future.result()
                if callback:
                    callback(result)
                else:
                    self.show_state(result)
                if not quiet:
                    self.status.set(f"{title}完成。")
            except Exception as exc:
                self.auto_read.set(False)
                self.show_state(None)
                self.extras.reset()
                self.status.set(f"{title}失败：{exc}")
                self.log(f"{title}失败：{exc}")
                if not quiet:
                    messagebox.showerror(title, str(exc), parent=self)
            self.next_read = monotonic() + 1
            self.update_controls()
        if self.driver and self.auto_read.get() and not self.busy and monotonic() >= self.next_read:
            self.run("自动回读", self.driver.read, quiet=True)
        self.after(60, self.poll)

    def connect(self, simulate=False):
        address = self.address.get()
        if not simulate:
            try:
                self.app.connections.validate_serial_port(self, address)
            except ValueError as exc:
                self.status.set(str(exc))
                return
        baud, parity = int(self.baud.get()), PARITIES[self.parity.get()]
        self.simulation = simulate

        def operation():
            connection = PowerSimulator() if simulate else SerialSCPI(address, baud, parity)
            driver = DP711(connection, self.log)
            try:
                serial, firmware = driver.identify()
                return driver, serial, firmware, driver.read()
            except Exception:
                connection.close()
                raise

        def complete(result):
            self.driver, serial, firmware, state = result
            self.simulation = simulate
            self.identity.set(f"{'模拟设备' if simulate else '串口已连接'} · {serial} · 固件 {firmware}")
            step = .001 if self.driver.hires else .01
            for index, spinbox in enumerate(self.spinboxes):
                spinbox.configure(increment=step, from_=0 if index < 2 else step)
            self.options_text.set(f"设置分辨率 {'1 mV / 1 mA' if self.driver.hires else '10 mV / 10 mA'} · "
                                  f"定时选件：{'已安装' if self.driver.has_timer else '未安装'} · "
                                  + ("模拟测量按 100 Ω 负载演示" if simulate else "仪器参数已回读"))
            self.show_state(state)
            self.extras.reset()

        self.run("连接可调电源", operation, complete)

    def disconnect(self):
        driver = self.driver

        def operation():
            try:
                driver.close()
            except Exception as exc:
                return str(exc)

        def complete(error):
            self.driver = None
            self.auto_read.set(False)
            self.identity.set("DP711 · 未连接")
            self.show_state(None)
            self.extras.reset()
            if error:
                self.log(f"串口关闭，切回面板未确认：{error}")

        self.run("断开电源连接", operation, complete)

    def refresh(self):
        self.run("读取电源参数", self.driver.read)

    def apply(self):
        try:
            settings = PowerSettings(*(val(variable.get(), name) for name, variable in self.inputs.items()),
                                     self.ovp_enabled.get(), self.ocp_enabled.get())
            settings.validate(self.driver.hires)
        except ValueError as exc:
            messagebox.showerror("检查电源设置", str(exc), parent=self)
            return
        if self.state and self.state.output and not messagebox.askokcancel("应用电源参数", "应用前会关闭电源输出，完成后保持关闭。", parent=self):
            return

        def complete(state):
            self.dirty = False
            self.show_state(state)

        self.run("应用电源参数", lambda: self.driver.apply(settings), complete)

    def enable(self):
        if self.dirty or self.state is None or self.busy:
            self.status.set("电源参数尚未确认或有未应用修改，请先应用参数或载入回读。")
            return
        confirmed = self.state
        if messagebox.askokcancel("启用电源输出", f"按已回读的 {confirmed.settings.voltage:g} V、"
                                 f"限流 {confirmed.settings.current:g} A 开启输出，请确认负载和接线。", parent=self):
            self.run("启用电源输出", lambda: self.driver.enable(confirmed))

    def release(self):
        try:
            if self.driver:
                self.driver.close()
        finally:
            self.worker.shutdown(wait=False)
