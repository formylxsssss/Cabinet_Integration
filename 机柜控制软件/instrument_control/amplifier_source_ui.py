"""Read DG4202 on its existing executor and gate amplifier enable on fresh data."""

from dataclasses import replace
from datetime import datetime
import tkinter as tk
from tkinter import ttk

from .amplifier_input import estimate_input


def value(number, unit):
    return "无法可靠计算" if number is None else f"{number:.6g} {unit}"


class AmplifierSourcePane(ttk.Frame):
    def __init__(self, notebook, pane):
        super().__init__(notebook, padding=12)
        self.pane, self.app = pane, pane.app
        self.pending = False
        self._app_busy = self.app.busy
        self.future = None
        self.generator = self.state = self.report = None
        self.read_channel = None
        self.channel = tk.StringVar(value="请选择实际接入通道")
        self.identity = tk.StringVar(value="尚未读取；请先在设备连接页连接信号发生器。")
        self.results = tk.StringVar(value="选择通道并读取后，显示理想功放输出及 10 mV/V 监测口电压。")
        self.verdict = tk.StringVar(value="未校验，不能据此启用输出。")
        self.badge = tk.StringVar(value="未校验 · 启用前必须重新回读")
        row = ttk.Frame(self)
        row.pack(fill="x", pady=(0, 10))
        ttk.Label(row, text="接到功放 Input 的通道").pack(side="left")
        self.selector = ttk.Combobox(row, textvariable=self.channel, values=("CH1", "CH2"), state="readonly", width=23)
        self.selector.pack(side="left", padx=10)
        self.read_button = ttk.Button(row, text="读取并计算（不改参数）", command=self.start)
        self.read_button.pack(side="left")
        ttk.Label(self, textvariable=self.identity, style="Muted.TLabel", wraplength=980).pack(anchor="w", pady=(0, 8))
        self.badge_label = ttk.Label(self, textvariable=self.badge, style="State.TLabel", wraplength=980)
        self.badge_label.pack(anchor="w", pady=(0, 8))
        area = ttk.Frame(self)
        area.pack(fill="both", expand=True)
        area.columnconfigure(0, weight=1)
        area.columnconfigure(1, weight=1)
        self.table = ttk.Treeview(area, columns=("name", "value"), show="headings", height=9)
        self.table.heading("name", text="信号发生器实际回读项")
        self.table.heading("value", text="回读值")
        self.table.column("name", width=175)
        self.table.column("value", width=240)
        self.table.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        estimates = ttk.Frame(area)
        estimates.grid(row=0, column=1, sticky="nsew")
        ttk.Label(estimates, textvariable=self.results, style="State.TLabel", wraplength=410).pack(anchor="w", pady=(0, 12))
        self.verdict_label = ttk.Label(estimates, textvariable=self.verdict, wraplength=410)
        self.verdict_label.pack(anchor="w", pady=(0, 10))
        ttk.Label(self, text="输入满幅参考：1 Vrms；零偏置正弦约 2.828 Vpp。它是满幅条件，不是已核实的绝对损坏阈值。\n"
                  "G＝档位电压 / 1 Vrms × 输出幅度；理想输出＝输入 × G；10 mV/V 监测口＝输出 × 0.01。\n"
                  "软件内信号源：这里是设置推算，不是实测波形；文件/噪声等波形无法可靠核验时拦截，启用前重新回读。\n"
                  "外部信号源：跳过回读和输入量程校验，请自行确认输入；不会显示校验通过或理想输出。\n"
                  "软件不会自动降低信号幅度；联锁不能代替硬件限幅，也不能阻止面板或其它程序在启用后改参。",
                  style="Muted.TLabel", wraplength=980).pack(anchor="w")
        self.channel.trace_add("write", self.changed_channel)
        self.after(100, self.poll)

    def changed_channel(self, *_):
        self.state = self.report = self.generator = None
        self.read_channel = None
        for item in self.table.get_children(): self.table.delete(item)
        if self.pane.uses_external_input():
            self.show_external()
            self.pane.update_controls()
            return
        self.verdict.set("通道已更换，请按实际接线重新读取。")
        self.identity.set(f"{self.channel.get()} · 待读取；旧通道参数已失效。")
        self.results.set("旧通道数据已失效。")
        self.badge.set("通道已更换 · 未校验")
        self.pane.update_controls()

    def show_external(self):
        self.identity.set("外部信号源 · 不读取软件内信号发生器，与其连接状态无关。")
        self.badge.set("外部输入未校验 · 已跳过自动回读与量程校验")
        self.badge_label.configure(foreground="#985000")
        self.results.set("外部信号参数未知，不计算理想功放输出或监测口电压。")
        self.verdict.set("请自行确认输入幅度、偏置、频段、脉冲占空比及负载。输入限幅提示在本页顶部持续显示。")
        self.verdict_label.configure(foreground="#985000")

    def mixed_simulation(self):
        return self.pane.driver is not None and self.app.simulation != self.pane.simulation

    def recalculate(self):
        if self.pane.uses_external_input():
            self.show_external()
            return
        if self.state is None:
            return
        if self.generator is not self.app.driver:
            self.state = self.report = None
            self.verdict.set("信号发生器连接已变化，旧读数失效，请重新读取。")
            self.badge.set("连接已变化 · 未校验")
            return
        try:
            settings = self.pane.form_settings()
            self.report = estimate_input(self.state, settings)
            if self.mixed_simulation():
                self.report = replace(self.report, blockers=self.report.blockers + ("模拟与实机不能混用，禁止以模拟读数启用真实功放。",))
        except ValueError as error:
            self.report = None
            self.verdict.set(str(error))
            self.badge.set("功放参数无效 · 禁止启用")
            return
        report = self.report
        self.badge.set(f"回读估算未通过（{len(report.blockers)} 项）· 禁止启用" if report.blockers else "回读估算范围通过 · 启用前仍会重新读取")
        self.badge_label.configure(foreground="#a12d32" if report.blockers else "#176548")
        basis = "已应用功放设置" if self.pane.form_matches() else "当前编辑值预估（尚未应用）"
        self.results.set(f"{basis}：{settings.voltage} Vrms 档 × {settings.gain}% · 理想增益 {report.voltage_gain:g} 倍\n"
                         f"输入：{value(report.input_vpp, 'Vpp')} / {value(report.input_rms, 'Vrms')}\n"
                         f"理想功放输出：{value(report.output_vpp, 'Vpp')} / {value(report.output_rms, 'Vrms')}\n"
                         f"理想 10 mV/V 监测口：{value(report.monitor_vpp, 'Vpp')} / {value(report.monitor_rms, 'Vrms')}")
        text = "禁止启用：\n" + "\n".join(report.blockers) if report.blockers else "设置范围校验通过；启用前仍会重新回读。"
        if report.burst_seconds is not None:
            text += f"\n发射窗口 {report.burst_seconds:g} s / 重复周期 {report.period:g} s，窗口占比 {report.duty * 100:g}%。"
        text += "\n" + "\n".join(report.notes)
        if report.blockers:
            text += "\n上方数值仅为理论外推，不代表允许输出，也不保证不会削顶。"
        self.verdict.set(text)
        self.verdict_label.configure(foreground="#a12d32" if report.blockers else "#176548")

    def blocks_cached_enable(self):
        return not self.pane.uses_external_input() and bool(self.state is not None and self.generator is self.app.driver and self.report and self.report.blockers)

    def can_attempt(self):
        return not self.pane.uses_external_input() and self.channel.get() in {"CH1", "CH2"} and self.app.driver is not None and not self.app.busy

    def start(self, enable_settings=None):
        if self.pending or self.pane.job is not None or not self.can_attempt():
            self.pane.status.set("请先连接信号发生器、选择实际接入通道，并等待其它操作结束。")
            return
        try:
            settings = enable_settings or self.pane.form_settings()
        except ValueError as error:
            self.pane.status.set(str(error)); return
        generator, amplifier = self.app.driver, self.pane.driver
        channel = int(self.channel.get()[-1])
        mixed = self.mixed_simulation()

        def operation():
            state = generator.read(channel)
            generator.check_errors()
            report = estimate_input(state, settings)
            if mixed:
                report = replace(report, blockers=report.blockers + ("模拟与实机不能混用。",))
            enabled = False
            if enable_settings is not None and not report.blockers:
                if self.app.closing or self.app.driver is not generator or self.pane.driver is not amplifier:
                    raise ValueError("设备连接已变化，已取消启用。")
                self.pane.worker.submit(lambda: amplifier.enable(settings, input_check=report)).result()
                enabled = True
            return generator, channel, state, report, enabled, enable_settings is not None

        self.pending = True
        self.pane.update_controls()
        self.app.run("回读功放输入并校验" if enable_settings is None else "重新校验输入并启用功放", operation, lambda _: None)
        self.future = self.app.job[0]

    def poll(self):
        if getattr(self.app, "closing", False):
            return
        if self.future is not None and self.future.done():
            future, self.future = self.future, None
            try:
                generator, channel, state, report, enabled, requested = future.result()
                self.generator, self.read_channel, self.state = generator, channel, state
                self.identity.set(f"{'模拟读数' if self.app.simulation else '仪器设置回读'} · CH{channel} · {datetime.now():%H:%M:%S} · 非电压实测")
                for item in self.table.get_children(): self.table.delete(item)
                for name, val in (("波形", state.wave), ("频率 / 文件重复频率", state.frequency + " Hz"),
                                  ("幅度", state.amplitude + " " + state.unit), ("直流偏置", state.offset + " V"),
                                  ("相位或延时 / 串相位", f"{state.phase} / {state.burst_phase or '—'}"), ("负载显示", state.load + " Ω"),
                                  ("工作模式 / 输出", state.mode + (" / ON" if state.enabled else " / OFF")),
                                  ("脉冲串循环数", state.burst_cycles or "—"),
                                  ("内部周期 / 触发源", f"{state.burst_period or '—'} / {state.burst_source or '—'}")):
                    self.table.insert("", "end", values=(name, val))
                if self.app.driver is generator:
                    self.app.panels[channel].show_state(state)
                self.recalculate()
                self.pane.status.set("输入校验通过，已发送启用指令。" if enabled else
                                     "输入校验未通过，未发送开启功放输出指令。" if requested else "信号参数已读取并计算。")
            except Exception as error:
                self.state = self.report = None
                self.identity.set("回读失败，旧参数和估算已失效。")
                self.results.set("无法计算；请重新读取信号发生器。")
                for item in self.table.get_children(): self.table.delete(item)
                self.verdict.set(f"读取或启用失败，旧结果失效：{error}")
                self.badge.set("读取或启用失败 · 旧校验失效")
                self.pane.status.set(str(error))
            self.pending = False
            self.pane.show_state()
            self.pane.update_controls()
        if self.state is not None and self.generator is not self.app.driver:
            self.recalculate()
            self.pane.update_controls()
        if self._app_busy != self.app.busy:
            self._app_busy = self.app.busy
            self.pane.update_controls()
        self.read_button.configure(state="normal" if self.can_attempt() and not self.pane.busy else "disabled")
        self.selector.configure(state="disabled" if self.pending or self.pane.uses_external_input() else "readonly")
        self.after(100, self.poll)
