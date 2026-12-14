"""ATA-L2B control page. Values are acknowledged commands, not telemetry."""

from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import messagebox, ttk
from .amplifier_source_ui import AmplifierSourcePane
from .theme import BACKGROUND

from .ata_l2b import (ATAL2B, BANDS, CURRENTS, LOADS, MODES, VOLTAGES,
                     AmplifierSettings, AmplifierSimulator, SerialTransport, gain_code, same_settings)


class AmplifierPane(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=16)
        self.app = app
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.driver = None
        self.simulation = False
        self.address = tk.StringVar()
        self.identity = tk.StringVar(value="ATA-L2B · 未连接")
        self.status = tk.StringVar(value="接管前请在本体确认 POWER OFF；USB 转 RS232，115200 / 8N1。")
        self.mode = tk.StringVar(value="连续")
        self.band = tk.StringVar(value=next(iter(BANDS)))
        self.voltage = tk.StringVar(value="106")
        self.gain = tk.StringVar(value="0")
        self.last_settings = tk.StringVar(value="尚未确认设置")
        self.output_label = tk.StringVar(value="输出状态未知")
        self.remote_label = tk.StringVar(value="外部控制未启用")
        self.sequence_text = tk.StringVar()
        self.limits = tk.StringVar()
        self.input_source = tk.StringVar(value="internal")
        self._last_input_source = "internal"
        self.input_notice = tk.StringVar()
        self.build()
        self.update_controls()
        self.after(50, self.poll)

    @property
    def busy(self):
        return self.job is not None or (hasattr(self, "input_panel") and self.input_panel.pending)

    def build(self):
        source_bar = ttk.Frame(self)
        source_bar.pack(fill="x", pady=(0, 10))
        row = ttk.Frame(source_bar)
        row.pack(fill="x")
        ttk.Label(row, text="功放输入信号来自：").pack(side="left", padx=(0, 12))
        self.source_buttons = []
        for text, choice in (("软件内信号发生器（DG4202）", "internal"), ("外部信号源（不校验）", "external")):
            button = ttk.Radiobutton(row, text=text, value=choice, variable=self.input_source)
            button.pack(side="left", padx=(0, 18))
            self.source_buttons.append(button)
        self.notice_label = ttk.Label(source_bar, textvariable=self.input_notice, wraplength=960, foreground="#985000")
        self.notice_label.pack(anchor="w", pady=(6, 0))
        source_bar.bind("<Configure>", lambda event: self.notice_label.configure(wraplength=max(400, event.width - 10)))
        scroll = ttk.Scrollbar(self, orient="vertical")
        scroll.pack(side="right", fill="y")
        self.canvas = tk.Canvas(self, highlightthickness=0, background=BACKGROUND, yscrollcommand=scroll.set)
        self.canvas.pack(fill="both", expand=True)
        scroll.configure(command=self.canvas.yview)
        body = ttk.Frame(self.canvas)
        window = self.canvas.create_window(0, 0, window=body, anchor="nw")
        body.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))

        def resize(event):
            self.canvas.itemconfigure(window, width=event.width)
            def wrap_children(widget):
                for child in widget.winfo_children():
                    if isinstance(child, ttk.Label) and child.winfo_pixels(str(child.cget("wraplength")) or "0") > 450:
                        child.configure(wraplength=max(460, event.width - 40))
                    wrap_children(child)
            wrap_children(body)
        self.canvas.bind("<Configure>", resize)

        def wheel(event):
            if self.app.notebook.select() == str(self) and event.widget.winfo_class() not in {"TCombobox", "TSpinbox"}:
                step = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120)
                self.canvas.yview_scroll(step, "units")
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.app.root.bind(event, wheel, add="+")
        heading = ttk.Frame(body)
        heading.pack(fill="x", pady=(0, 12))
        ttk.Label(heading, text="ATA-L2B 功率放大器", style="Section.TLabel").pack(side="left")
        ttk.Button(heading, text="设备连接", command=lambda: self.app.notebook.select(self.app.connections)).pack(side="right")
        ttk.Label(body, textvariable=self.identity, style="Muted.TLabel").pack(anchor="w")
        ttk.Label(body, text="显示最后确认的设置及状态来源；实时输出电压、电流请通过监测口接示波器查看。",
                  style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(5, 14))
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 14))
        self.remote_button = ttk.Button(bar, text="接管控制", command=self.take_control)
        self.local_button = ttk.Button(bar, text="切回面板", command=self.local_control)
        self.remote_button.pack(side="left", padx=(0, 6))
        self.local_button.pack(side="left", padx=(0, 14))
        ttk.Label(bar, textvariable=self.remote_label, style="State.TLabel").pack(side="left")
        ttk.Button(bar, text="查看条件检查", command=self.check_details).pack(side="right")
        checks = ttk.LabelFrame(body, text="操作条件检查", padding=10)
        checks.pack(fill="x", pady=(0, 12))
        ttk.Label(checks, textvariable=self.sequence_text, wraplength=1000, style="Muted.TLabel").pack(anchor="w")

        tabs = self.tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True)
        control_page = ttk.Frame(tabs, padding=6)
        tabs.add(control_page, text="功放控制")
        area = ttk.Frame(control_page)
        area.pack(fill="x")
        area.columnconfigure(0, weight=1)
        area.columnconfigure(1, weight=1)
        editor = ttk.LabelFrame(area, text="输出设置", padding=18)
        editor.grid(row=0, column=0, sticky="nsew", padx=(0, 9))
        editor.columnconfigure(1, weight=1)
        fields = (("工作模式", self.mode, list(MODES)), ("频段", self.band, list(BANDS)),
                  ("满幅电压档位 (Vrms)", self.voltage, [str(v) for v in VOLTAGES]))
        self.form_widgets = []
        for row, (label, variable, choices) in enumerate(fields):
            ttk.Label(editor, text=label).grid(row=row, column=0, sticky="w", pady=7, padx=(0, 18))
            widget = ttk.Combobox(editor, state="readonly", textvariable=variable, values=choices, width=22)
            widget.grid(row=row, column=1, sticky="ew")
            self.form_widgets.append(widget)
        ttk.Label(editor, text="输出幅度 (%)").grid(row=3, column=0, sticky="w", pady=7)
        widget = ttk.Spinbox(editor, from_=0, to=100, increment=.1, textvariable=self.gain, width=22)
        widget.grid(row=3, column=1, sticky="ew")
        self.form_widgets.append(widget)
        self.apply_button = ttk.Button(editor, text="应用档位与幅度", command=self.apply, style="Primary.TButton")
        self.gain_button = ttk.Button(editor, text="仅调整幅度", command=self.apply_gain)
        self.apply_button.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(16, 6))
        self.gain_button.grid(row=5, column=0, columnspan=2, sticky="ew")
        ttk.Label(editor, text="先以 0% 配置档位，再设置目标幅度；完成后输出保持关闭。", wraplength=450,
                  style="Muted.TLabel").grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))

        state = ttk.LabelFrame(area, text="最后确认的设置", padding=18)
        state.grid(row=0, column=1, sticky="nsew", padx=(9, 0))
        ttk.Label(state, textvariable=self.output_label, style="State.TLabel").pack(anchor="w", pady=(0, 14))
        ttk.Label(state, textvariable=self.last_settings, wraplength=410).pack(anchor="w")
        buttons = ttk.Frame(state)
        buttons.pack(fill="x", pady=20)
        self.on_button = ttk.Button(buttons, text="启用输出", command=self.enable, style="Primary.TButton")
        self.off_button = ttk.Button(buttons, text="关闭输出", command=self.disable)
        self.on_button.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.off_button.pack(side="left", fill="x", expand=True)
        ttk.Label(state, text="启用前确认负载已连接。手册要求禁止空载输出。",
                  wraplength=410, style="Muted.TLabel").pack(anchor="w")

        reference = ttk.LabelFrame(control_page, text="所选档位参考", padding=16)
        reference.pack(fill="x", pady=(18, 0))
        ttk.Label(reference, textvariable=self.limits, wraplength=1000).pack(anchor="w")
        ttk.Label(reference, text="电压监测 10 mV/V  ·  电流监测 100 mV/A  ·  功放输入阻抗 10 kΩ",
                  style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        ttk.Label(reference, text="操作顺序：本体 POWER OFF → 接管控制 → 应用档位与幅度 → 确认后启用输出。初始化可能需要数秒。",
                  style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(6, 0))
        ttk.Label(reference, text="接管后面板按键锁定；需要手动操作时先切回面板。协议未提供独立电源轨开关或状态查询，显示不代表实时回读。",
                  style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(6, 0))
        self.input_panel = AmplifierSourcePane(tabs, self)
        tabs.add(self.input_panel, text="信号发生器 · 理想输出")
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(16, 0))
        for variable in (self.mode, self.voltage):
            variable.trace_add("write", self.show_limits)
        for variable in (self.mode, self.band, self.voltage, self.gain):
            variable.trace_add("write", self.edited)
        self.show_limits()
        self.input_source.trace_add("write", self.source_changed)
        self.show_input_notice()

    def uses_external_input(self):
        return self.input_source.get() == "external"

    def show_input_notice(self):
        mode = ("外部输入未校验：不读取信号发生器，不检查输入量程；请自行确认输入幅度、偏置、频段及脉冲占空比。"
                if self.uses_external_input() else "软件内信号源：启用前重新回读所选通道，超量程或无法可靠核验时禁止开启。")
        self.input_notice.set("输入满幅参考 1 Vrms（零偏置正弦约 2.828 Vpp），不是已核实的绝对损坏阈值。\n" + mode)

    def source_changed(self, *_):
        if self.input_source.get() == self._last_input_source:
            return
        if self.input_source.get() not in {"internal", "external"} or self.busy or (self.driver is not None and self.driver.output is not False):
            self.input_source.set(self._last_input_source)
            self.status.set("请等待当前操作结束并确认功放输出关闭后，再切换输入来源。")
            return
        self._last_input_source = self.input_source.get()
        self.input_panel.changed_channel()
        self.show_input_notice()
        self.update_controls()

    def form_settings(self):
        settings = AmplifierSettings(self.mode.get(), self.band.get(), int(self.voltage.get()), self.gain.get())
        settings.command()
        return settings

    def form_matches(self, include_gain=True):
        try:
            return self.driver is not None and same_settings(self.driver.settings, self.form_settings(), include_gain)
        except ValueError:
            return False

    def edited(self, *_):
        self.input_panel.recalculate()
        self.update_controls()

    def check_details(self):
        text = "POWER OFF 真实状态：本型号手册未提供查询指令，无法自动读取。\n"
        text += "输入来源：" + ("外部信号源，未校验输入量程。\n" if self.uses_external_input() else "软件内信号发生器，启用前回读校验。\n")
        if self.driver:
            text += "\n".join(f"{name}：{value}" for name, value in self.driver.sequence_checks())
            text += "\n输入参数：" + ("与最后确认设置一致" if self.form_matches() else "尚未应用或不一致")
        else:
            text += "尚未连接功放。"
        messagebox.showinfo("功放操作条件及确认来源", text, parent=self)

    def show_sequence(self):
        driver = self.driver
        panel = "已人工确认" if driver and driver.power_off_confirmed else "待面板确认"
        remote = "已通过" if driver and driver.takeover_verified else "未通过"
        initialized = "已完成" if driver and driver.settings else "未完成"
        matches = self.form_matches()
        if self.busy:
            next_step = "上一步执行中，等待仪器完整应答，后续操作已禁用。"
        elif not driver:
            next_step = "先在设备连接页选择功放串口。"
        elif getattr(driver.transport, "failed", False):
            next_step = "会话异常；切回面板会重开原串口并交还控制，之后核对 POWER OFF 再接管。"
        elif driver.last_failure:
            next_step = "操作异常，旧确认已清除；切回面板核对 POWER OFF 后重新接管。"
        elif driver.remote is not True:
            next_step = "在本体确认 POWER OFF，再检查并接管控制。"
        elif not driver.settings or not matches:
            next_step = "请先应用参数；仅调整幅度要求模式、频段及档位与已确认值一致。"
        elif self.uses_external_input():
            next_step = "外部输入未校验；自行确认输入与负载后可启用。" if driver.output is False else "外部输入未校验；输出状态请见右侧。"
        elif not self.input_panel.can_attempt() or self.input_panel.blocks_cached_enable():
            next_step = "先在“信号发生器 · 理想输出”页选择通道、回读并排除输入校验问题。"
        else:
            next_step = "条件已满足，可在确认负载后启用输出。" if driver.output is False else "输出状态请见右侧；修改档位时先关闭输出。"
        self.sequence_text.set(f"POWER OFF：无查询接口，不能自动实测；接管前面板确认：{panel}\n"
                               f"接管应答：{remote} · 参数初始化：{initialized} · 输入参数：{'已一致' if matches else '待应用'}\n"
                               f"下一步：{next_step}")

    def show_limits(self, *_):
        index = VOLTAGES.index(int(self.voltage.get()))
        mode = self.mode.get()
        power = "连续输出 260 VA" if mode == "连续" else "脉冲输出 650 VA，10% @ 1 s"
        self.limits.set(f"{power}  ·  满幅电压 {VOLTAGES[index]} Vrms  ·  电流上限 {CURRENTS[mode][index]} Arms"
                        f"  ·  输出阻抗匹配档位 {LOADS[mode][index]} Ω")

    def log(self, message):
        self.app.log(f"[ATA-L2B] {message}")

    def run(self, title, operation, callback=None):
        if getattr(self.app, "closing", False):
            return
        if self.busy:
            self.status.set("上一步尚未完成，请等待完整应答后再操作。")
            return
        self.status.set(f"正在{title}…")
        self.job = (self.worker.submit(operation), title, callback)
        self.update_controls()

    def poll(self):
        if getattr(self.app, "closing", False):
            return
        if self.job and self.job[0].done():
            future, title, callback = self.job
            self.job = None
            try:
                result = future.result()
                self.status.set(f"{title}完成，请查看最后确认的设置。")
                if callback:
                    callback(result)
            except Exception as exc:
                self.status.set(f"{title}失败 · {exc}")
                self.log(f"{title}失败：{exc}")
                messagebox.showerror(title, str(exc), parent=self)
            self.show_state()
            self.update_controls()
        self.after(50, self.poll)
        self.show_sequence()

    def show_state(self):
        if not self.driver:
            self.last_settings.set("尚未确认设置")
            self.output_label.set("输出状态未知")
            self.remote_label.set("外部控制未启用")
            return
        self.remote_label.set("外部控制已启用" if self.driver.remote is True else
                              "面板控制" if self.driver.remote is False else "控制状态未知，请检查通信")
        self.output_label.set({True: "最后确认输出已开启", False: "最后确认输出已关闭", None: "输出状态未知"}[self.driver.output])
        if self.driver.output_basis:
            self.output_label.set(self.output_label.get() + "\n来源：" + self.driver.output_basis)
        settings = self.driver.settings
        self.last_settings.set(f"{settings.mode} · {settings.band}\n满幅档位 {settings.voltage} Vrms"
                               f"\n输出幅度 {settings.gain}%" if settings else "尚未确认档位与幅度，请先应用设置。")

    def update_controls(self):
        connected = self.driver is not None
        ready = connected and not self.busy
        healthy = ready and not self.driver.closed and not getattr(self.driver.transport, "failed", False)
        remote = healthy and self.driver.remote is True and self.driver.takeover_verified
        configured = remote and self.driver.settings is not None
        self.remote_button.configure(state="normal" if healthy and self.driver.remote is not True and not self.driver.last_failure else "disabled")
        self.local_button.configure(state="normal" if ready and self.driver.remote is not False else "disabled")
        self.apply_button.configure(state="normal" if remote and self.driver.output is not None else "disabled")
        self.gain_button.configure(state="normal" if configured and self.form_matches(include_gain=False) else "disabled")
        can_check_input = self.uses_external_input() or (self.input_panel.can_attempt() and not self.input_panel.blocks_cached_enable())
        self.on_button.configure(state="normal" if configured and self.driver.output is False and self.form_matches() and can_check_input else "disabled")
        self.on_button.configure(text="启用输出（外部输入）…" if self.uses_external_input() else "校验输入并启用输出…")
        for button in self.source_buttons:
            button.configure(state="normal" if not self.busy and (not connected or self.driver.output is False) else "disabled")
        for index, widget in enumerate(self.form_widgets):
            widget.configure(state="disabled" if self.busy else "normal" if index == 3 else "readonly")
        self.off_button.configure(state="normal" if remote and self.driver.output is not False else "disabled")
        self.show_sequence()
        if hasattr(self, "connect_button"):
            for button in (self.connect_button, self.demo_button):
                button.configure(state="normal" if not connected and not self.busy else "disabled")
            self.disconnect_button.configure(state="normal" if ready else "disabled")
            self.resources.configure(state="readonly" if not connected and not self.busy else "disabled")
            self.app.connections.refresh()

    def connect(self, simulate=False):
        if self.driver is not None or self.busy:
            self.status.set("功放已有连接或操作正在执行，请先断开原连接。")
            return
        address = self.address.get()
        if not simulate:
            try:
                self.app.connections.validate_serial_port(self, address)
            except ValueError as exc:
                self.status.set(str(exc))
                return
            if not self.confirm_takeover():
                return
        self.simulation = simulate

        def operation():
            driver = ATAL2B(AmplifierSimulator() if simulate else SerialTransport(address, self.log), self.log)
            try:
                driver.take_control(output_off_confirmed=True)
                return driver
            except Exception:
                driver.close()
                raise

        def complete(driver):
            self.driver = driver
            self.simulation = simulate
            self.identity.set("模拟设备 · ATA-L2B" if simulate else f"串口已接管 · {address}")

        self.run("接入功率放大器", operation, complete)

    def disconnect(self):
        driver = self.driver

        def operation():
            error = None
            try:
                driver.local_control()
            except Exception as exc:
                error = str(exc)
            finally:
                driver.close()
            return error

        def complete(error):
            self.driver = None
            self.identity.set("ATA-L2B · 未连接")
            self.status.set("已断开并恢复面板控制。输出请以仪器本体显示为准。" if not error else
                            "串口已关闭，恢复面板控制未确认，请检查仪器。")
            if error:
                self.log(error)

        self.run("断开功放连接", operation, complete)

    def release(self):
        try:
            if self.driver:
                try:
                    self.driver.local_control()
                finally:
                    self.driver.close()
        finally:
            self.worker.shutdown(wait=False)

    def take_control(self):
        if self.simulation or self.confirm_takeover():
            self.run("接管控制", lambda: self.driver.take_control(output_off_confirmed=True))

    def confirm_takeover(self):
        return messagebox.askokcancel("接管功放前确认", "请确认本体当前为 POWER OFF、输出关闭。\n"
                                      "接管后面板按键会锁定；随后应用参数时先以 0% 初始化档位，不自动开启输出。\n"
                                      "若本体为 POWER ON，请取消并先在面板切回 POWER OFF。", parent=self)

    def local_control(self):
        self.run("切回面板", self.driver.local_control)

    def apply(self):
        try:
            settings = AmplifierSettings(self.mode.get(), self.band.get(), int(self.voltage.get()), self.gain.get())
            settings.command()
        except ValueError as exc:
            messagebox.showerror("检查功放设置", str(exc), parent=self)
            return
        self.run("应用档位与幅度（电源模块配置可能需要数秒）", lambda: self.driver.apply(settings))

    def apply_gain(self):
        gain = self.gain.get()
        try:
            gain_code(gain)
        except ValueError as exc:
            messagebox.showerror("检查输出幅度", str(exc), parent=self)
            return
        if not self.form_matches(include_gain=False):
            self.status.set("模式、频段或档位尚未应用，请先点击“应用档位与幅度”。")
            return
        expected = self.form_settings()
        self.run("调整输出幅度", lambda: self.driver.set_gain(gain, expected=expected))

    def enable(self):
        if not self.form_matches():
            self.status.set("参数尚未应用或与已确认设置不同，已拦截启用输出；请先应用参数。")
            return
        settings = self.form_settings()
        if self.uses_external_input():
            if messagebox.askokcancel("启用功放输出（外部信号源）",
                                     "外部输入未校验：本次不读取信号发生器，不检查输入量程。\n"
                                     "输入满幅参考 1 Vrms（零偏置正弦约 2.828 Vpp）。请自行确认输入及负载。\n"
                                     f"{settings.mode} · {settings.band}\n满幅档位 {settings.voltage} Vrms，输出幅度 {settings.gain}%。",
                                     parent=self):
                self.run("启用功放输出（外部输入未校验）", lambda: self.driver.enable(settings, external_input=True))
            return
        if not self.input_panel.can_attempt():
            self.status.set("请先连接信号发生器，并在输入计算页选择实际接入通道。")
            self.tabs.select(self.input_panel)
            return
        if messagebox.askokcancel("启用功放输出",
                                 f"请确认已连接负载。输入为 DG4202 {self.input_panel.channel.get()}，请核对实际接线。\n{settings.mode} · {settings.band}\n"
                                 f"满幅档位 {settings.voltage} Vrms，输出幅度 {settings.gain}%。\n"
                                 "确认后先重新回读输入；超量程或无法核验时不会发送启用指令。",
                                 parent=self):
            self.input_panel.start(enable_settings=settings)

    def disable(self):
        self.run("关闭功放输出", lambda: self.driver.set_output(False))
