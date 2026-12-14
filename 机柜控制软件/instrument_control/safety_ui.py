"""TH9110 ordinary-test page. Command status is never a high-voltage-off indication."""

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .dg4202 import val
from .serial_scpi import PARITIES
from .th9110 import ActionCancelled, FIELDS, KINDS, StepSettings, TH9110
from .th9110_transport import INTERFACES, RS232, USB_VISA, THSerial, THVisa
from .safety_simulator import SafetySimulator
from .visa_usb import usb_identity


SAFETY_HELP = """使用顺序：连接 → 读取已有步骤 → 修改并应用（如需）→ 启动 → 查看结果 → 停止 / 结束本次。

1. 连接仪器
在仪器本体选择 USBTMC，软件“设备连接”页选择“USB DEVICE（VISA）”，扫描并选择 TH9110 的 USB 地址后连接。使用 USBTMC 时无需设置 COM 口和波特率。

2. 确定要使用的方案
直接使用仪器当前方案时，“仪器内部方案名”可以留空。要切换方案，输入仪器中已有的英文方案名，点击“载入方案”；这里填写的是仪器内部名称，不是电脑上的文件路径。
本页只编辑已有步骤，不创建步骤，也不切换步骤类型。首次建立方案、增删步骤及检查全部步骤，请在仪器本体完成。

3. 读取已有步骤
在“已有步骤参数”中选择 STEP 编号及与仪器一致的类型：ACW（交流耐压）、DCW（直流耐压）、IR（绝缘电阻），点击“读取步骤”。
没有未应用修改时，回读会填入输入框。有未应用修改时，读取会保留编辑内容；点击“载入回读”才会用仪器读数替换输入框。

4. 修改并应用
按测试要求修改参数，再点“应用到此步骤（不启动测试）”。软件会写入并逐项回读核对，完成后不会启动高压。
设置单位：电压 V；耐压电流上下限 mA；绝缘电阻上下限 MΩ；时间 s。结果表中的电压则使用 kV。
如需将整套当前方案保存到仪器内部，填写方案名后点击“保存方案”，同名方案可能被覆盖。

5. 启动测试
读取或应用完成、输入框没有未应用修改后，点击“启动高压测试…”，核对弹窗内容后确认。
启动的是仪器当前整个方案，可能包含其它步骤；上方 STEP 编号只指定本页读取和编辑的步骤。启动前请在本体核对整套方案、接线和互锁条件。

6. 查看和导出结果
启动后自动进入“测试结果”，逐条显示仪器返回的步骤结论。“导出结果 CSV”导出当前列表中的记录，包含接收时间、步骤和仪器原始回传。
AC/DC 测量值显示为 mA；其它类型按仪器原始读数展示，不自行换算单位。

7. 结束本次
结果接收结束后，点击“停止 / 结束本次”，再修改参数、载入方案或开始下一次。某一步 PASS 不代表整套方案结束；放电和实际输出状态以仪器本体为准。紧急停止请使用本体 STOP。

启动按钮灰色时：检查是否已连接、仪器是否为普通模式、是否已读取步骤，以及输入框是否仍有未应用修改。可先“载入回读”或“应用到此步骤”；接收尚未结束时，先“停止 / 结束本次”。
"""


class SafetyPane(ttk.Frame):
    connection_hint = "USB：本体 USBTMC 对应 VISA，USBCDC 对应虚拟串口；RS232 使用交叉线、8 数据位 / 1 停止位。"

    def __init__(self, parent, app):
        super().__init__(parent, padding=14)
        self.app = app
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.stop_future = None
        self.driver = None
        self.simulation = False
        self.address = tk.StringVar()
        self.transport_kind = tk.StringVar(value=USB_VISA)
        self.interface_choices = INTERFACES
        self.baud = tk.StringVar(value="9600")
        self.parity = tk.StringVar(value="无校验")
        self.baud_choices = ("9600", "19200", "38400", "115200")
        self.parity_choices = list(PARITIES)
        self.identity = tk.StringVar(value="TH9110 安规测试仪 · 未连接")
        self.status = tk.StringVar(value="先在设备连接页选择接口并连接 TH9110。")
        self.command_status = tk.StringVar(value="输出状态未知，以仪器本体为准。")
        self.step = tk.StringVar(value="1")
        self.kind = tk.StringVar(value=KINDS["AC"])
        self.filename = tk.StringVar()
        self.file_hint = tk.StringVar(value="输入仪器内部方案名，不是电脑文件路径。")
        self.readback = tk.StringVar(value="尚未读取已有步骤。")
        self.edit_hint = tk.StringVar(value="请选择与本体一致的步骤类型，再读取参数。")
        self.snapshot = None
        self.normal_mode = None
        self.dirty = False
        self.monitor_failed = False
        self.next_receive = 0
        self.history = []
        self.build()
        self.update_controls()
        self.after(60, self.poll)

    @property
    def uses_serial(self):
        return self.transport_kind.get() != USB_VISA

    @property
    def busy(self):
        return self.job is not None or self.stop_future is not None or bool(self.driver and self.driver.active)

    def available_resources(self, usb, ports):
        if self.uses_serial:
            return ports
        # Model is checked only after manual selection; never identify by guessed VID/PID.
        return [address for address in usb if (usb_identity(address) or (None, None))[0] != 0x1AB1]

    def build(self):
        heading = ttk.Frame(self)
        heading.pack(fill="x")
        ttk.Label(heading, text="TH9110 安规测试仪", style="Section.TLabel").pack(side="left")
        ttk.Button(heading, text="设备连接", command=lambda: self.app.notebook.select(self.app.connections)).pack(side="right")
        ttk.Button(heading, text="使用说明", command=self.show_help).pack(side="right", padx=8)
        ttk.Label(self, textvariable=self.identity, style="Muted.TLabel").pack(anchor="w", pady=(5, 6))
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=6)
        self.start_button = ttk.Button(toolbar, text="启动高压测试…", command=self.start, style="Primary.TButton")
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(toolbar, text="停止 / 结束本次", command=self.stop)
        self.stop_button.pack(side="left", padx=8)
        ttk.Label(toolbar, textvariable=self.command_status, style="State.TLabel", wraplength=680).pack(side="left", padx=8)
        ttk.Label(self, text="启动的是仪器当前整个方案。互锁与保护保留本体设置；本页只修改已有步骤，不自动创建或切换步骤类型。",
                  wraplength=950, style="Muted.TLabel").pack(anchor="w", pady=(3, 8))
        filebar = ttk.Frame(self)
        filebar.pack(fill="x")
        ttk.Label(filebar, text="仪器内部方案名").pack(side="left")
        self.file_entry = ttk.Entry(filebar, textvariable=self.filename, width=22)
        self.file_entry.pack(side="left", padx=8)
        self.load_file_button = ttk.Button(filebar, text="载入方案", command=lambda: self.file_action("LOAD"))
        self.save_file_button = ttk.Button(filebar, text="保存方案", command=lambda: self.file_action("SAVE"))
        self.load_file_button.pack(side="left")
        self.save_file_button.pack(side="left", padx=6)
        ttk.Label(self, textvariable=self.file_hint, style="Muted.TLabel", wraplength=950).pack(anchor="w", pady=(5, 8))
        tabs = self.tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True)
        parameter_tab = ttk.Frame(tabs, padding=10)
        result_tab = ttk.Frame(tabs, padding=10)
        tabs.add(parameter_tab, text="已有步骤参数")
        tabs.add(result_tab, text="测试结果")
        parameter_scroll = ttk.Scrollbar(parameter_tab)
        parameter_scroll.pack(side="right", fill="y")
        canvas = self.parameter_canvas = tk.Canvas(parameter_tab, highlightthickness=0, background="#f0f4f8",
                                                   yscrollcommand=parameter_scroll.set)
        canvas.pack(fill="both", expand=True)
        parameter_scroll.configure(command=canvas.yview)
        content = ttk.Frame(canvas)
        window = canvas.create_window(0, 0, window=content, anchor="nw")
        content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        parameter_tab = content

        def wheel(event):
            if (self.app.notebook.select() == str(self) and self.tabs.index(self.tabs.select()) == 0
                    and event.widget.winfo_class() not in {"TCombobox", "TSpinbox"}):
                step = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120)
                canvas.yview_scroll(step, "units")

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.app.root.bind(event, wheel, add="+")
        selector = ttk.Frame(parameter_tab)
        selector.pack(fill="x", pady=(0, 8))
        ttk.Label(selector, text="已有 STEP").pack(side="left")
        self.step_selector = ttk.Spinbox(selector, from_=1, to=50, textvariable=self.step, width=5)
        self.step_selector.pack(side="left", padx=7)
        self.kind_selector = ttk.Combobox(selector, textvariable=self.kind, values=list(KINDS.values()), state="readonly", width=20)
        self.kind_selector.pack(side="left", padx=(0, 8))
        self.read_button = ttk.Button(selector, text="读取步骤", command=self.read_step)
        self.read_button.pack(side="left")
        self.fill_button = ttk.Button(selector, text="载入回读", command=self.fill)
        self.fill_button.pack(side="left", padx=6)
        self.fields_area = ttk.Frame(parameter_tab)
        self.fields_area.pack(fill="x")
        for column in (1, 4):
            self.fields_area.columnconfigure(column, weight=1)
        self.apply_button = ttk.Button(parameter_tab, text="应用到此步骤（不启动测试）", command=self.apply, style="Primary.TButton")
        self.apply_button.pack(fill="x", pady=(12, 7))
        ttk.Label(parameter_tab, textvariable=self.edit_hint, style="Muted.TLabel", wraplength=900).pack(anchor="w")
        ttk.Label(parameter_tab, textvariable=self.readback, wraplength=900).pack(anchor="w", pady=8)
        ttk.Label(parameter_tab, text="电压单位 V；耐压电流限值单位 mA；绝缘电阻限值单位 MΩ。仅读取/核对当前类别，不能据此确认整个方案。",
                  style="Muted.TLabel", wraplength=900).pack(anchor="w")
        resultbar = ttk.Frame(result_tab)
        resultbar.pack(fill="x", pady=(0, 8))
        ttk.Button(resultbar, text="导出结果 CSV", command=self.export_results).pack(side="right")
        ttk.Label(resultbar, text="显示仪器返回的逐步结论；不将某一步 PASS 当作整个方案结束。",
                  style="Muted.TLabel", wraplength=650).pack(side="left")
        scroller = ttk.Scrollbar(result_tab)
        scroller.pack(side="right", fill="y")
        self.results = ttk.Treeview(result_tab, columns=("step", "kind", "voltage", "measured", "conclusion", "time"),
                                    show="headings", yscrollcommand=scroller.set, height=8)
        for column, title, width in (("step", "来源 / STEP", 130), ("kind", "模式", 70),
                                     ("voltage", "电压 (kV)", 110), ("measured", "仪器测量值", 200),
                                     ("conclusion", "仪器结论", 110), ("time", "电脑接收时间", 180)):
            self.results.heading(column, text=title)
            self.results.column(column, width=width, minwidth=50)
        self.results.pack(fill="both", expand=True)
        scroller.configure(command=self.results.yview)
        ttk.Label(self, text="手册无整体完成/高压输出状态查询。接收结束后点停止；紧急停止请使用本体 STOP，软件停止可能等待当前通信结束。",
                  wraplength=950, style="Muted.TLabel").pack(anchor="w", pady=(9, 4))
        ttk.Label(self, textvariable=self.status, wraplength=950, style="Muted.TLabel").pack(anchor="w")
        self.step.trace_add("write", self.selection_changed)
        self.kind.trace_add("write", self.selection_changed)
        self.build_fields()

    def show_help(self):
        window = tk.Toplevel(self)
        window.title("安规测试仪 · 使用说明")
        window.geometry("760x650")
        window.minsize(620, 430)
        window.transient(self.app.root)
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="TH9110 操作顺序", style="Section.TLabel").pack(anchor="w", pady=(0, 10))
        area = ttk.Frame(body)
        area.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(area)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(area, wrap="word", relief="flat", background="white", foreground="#172a40",
                       font="TkDefaultFont", padx=12, pady=10, yscrollcommand=scrollbar.set)
        text.insert("1.0", SAFETY_HELP)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        scrollbar.configure(command=text.yview)
        ttk.Button(body, text="关闭", command=window.destroy).pack(side="right", pady=(10, 0))

    def key(self):
        value = val(self.step.get(), "步骤")
        if not value.is_integer() or not 1 <= value <= 50:
            raise ValueError("步骤请选择 1～50 的整数。")
        return int(value), {name: code for code, name in KINDS.items()}[self.kind.get()]

    def selection_changed(self, *_):
        self.snapshot = None
        self.readback.set("已更换步骤或类别，请重新读取与本体一致的已有步骤。")
        self.build_fields()
        self.update_controls()

    def build_fields(self):
        for widget in self.fields_area.winfo_children():
            widget.destroy()
        kind = {name: code for code, name in KINDS.items()}[self.kind.get()]
        self.inputs = {}
        self.field_widgets = []
        for index, field in enumerate(FIELDS[kind]):
            row, column = index // 2, index % 2 * 3
            ttk.Label(self.fields_area, text=field.label).grid(row=row, column=column, sticky="w", pady=5, padx=(0, 10))
            names = dict(field.choices)
            variable = tk.StringVar(value=names.get(float(field.default), field.default))
            widget = (ttk.Combobox(self.fields_area, textvariable=variable, values=list(names.values()), state="readonly", width=12)
                      if field.choices else ttk.Entry(self.fields_area, textvariable=variable, width=12))
            widget.grid(row=row, column=column+1, sticky="ew")
            ttk.Label(self.fields_area, text=field.unit).grid(row=row, column=column+2, padx=(6, 18), sticky="w")
            self.inputs[field.key] = variable
            self.field_widgets.append((widget, bool(field.choices)))
            variable.trace_add("write", self.edited)
        self.dirty = False

    def edited(self, *_):
        self.dirty = True
        self.edit_hint.set("输入值尚未写入；读取时保留编辑内容，点载入回读可替换。")
        self.update_controls()

    def fill(self):
        if self.snapshot is None:
            return
        for field in FIELDS[self.snapshot.kind]:
            value = self.snapshot.values[field.key]
            self.inputs[field.key].set(dict(field.choices).get(value, f"{value:g}"))
        self.dirty = False
        self.edit_hint.set("输入框与最近回读一致；启动前仍会重新核对该步骤。")
        self.update_controls()

    def log(self, message):
        self.app.log(f"[TH9110] {message}")

    def show_settings(self, settings):
        self.snapshot = settings
        summary = " · ".join(f"{field.label} {settings.values[field.key]:g} {field.unit}" for field in FIELDS[settings.kind])
        self.readback.set(f"STEP {settings.step} · {KINDS[settings.kind]} · 最后回读：\n{summary}")
        if not self.dirty:
            self.fill()

    def update_controls(self):
        idle = self.job is None and self.stop_future is None
        connected = self.driver is not None
        active = connected and self.driver.active
        ready = connected and idle and not active
        for button in (self.read_button, self.load_file_button, self.save_file_button):
            button.configure(state="normal" if ready else "disabled")
        known = ready and self.snapshot is not None
        self.apply_button.configure(state="normal" if known else "disabled")
        self.fill_button.configure(state="normal" if known else "disabled")
        self.start_button.configure(state="normal" if known and not self.dirty and self.normal_mode == 0 else "disabled")
        self.stop_button.configure(state="normal" if connected and self.stop_future is None else "disabled")
        self.step_selector.configure(state="normal" if not active and idle else "disabled")
        self.kind_selector.configure(state="readonly" if not active and idle else "disabled")
        for widget, choice in self.field_widgets:
            widget.configure(state=("readonly" if choice else "normal") if not active and idle else "disabled")
        if hasattr(self, "connect_button"):
            disconnected = not connected and idle
            for button in (self.connect_button, self.demo_button):
                button.configure(state="normal" if disconnected else "disabled")
            self.disconnect_button.configure(state="normal" if connected and idle else "disabled")
            for widget in (self.resources, self.transport_selector):
                widget.configure(state="readonly" if disconnected else "disabled")
            for widget in (self.baud_selector, self.parity_selector):
                widget.configure(state="readonly" if disconnected and self.uses_serial else "disabled")
            self.app.connections.refresh()

    def run(self, title, operation, callback=None, pump=False):
        if getattr(self.app, "closing", False):
            return
        if self.job is not None or self.stop_future is not None:
            return
        if self.driver and not pump:
            self.driver.cancel_requested.clear()
        if not pump:
            self.status.set(f"正在{title}…")
        self.job = self.worker.submit(operation), title, callback, pump
        self.update_controls()

    def poll(self):
        if getattr(self.app, "closing", False):
            return
        if self.job and self.job[0].done():
            future, title, callback, pump = self.job
            self.job = None
            try:
                value = future.result()
                if callback:
                    callback(value)
                if not pump:
                    self.status.set(f"{title}完成。")
            except ActionCancelled as exc:
                self.snapshot = None
                self.status.set(str(exc))
            except Exception as exc:
                self.snapshot = None
                self.monitor_failed = True
                self.command_status.set("通信或操作异常；输出状态未知，请检查仪器本体。")
                self.status.set(f"{title}失败：{exc}")
                self.log(f"{title}失败：{exc}")
                messagebox.showerror(title, str(exc), parent=self)
            self.next_receive = monotonic() + .15
            self.update_controls()
        if self.stop_future and self.stop_future.done():
            future = self.stop_future
            self.stop_future = None
            try:
                future.result()
                self.monitor_failed = False
                self.command_status.set("停止指令已发送；放电及输出状态请确认本体。")
                self.status.set("本次接收已结束，未将停止命令等同于高压已解除。")
            except Exception as exc:
                self.command_status.set("停止未确认，请立即检查仪器本体。")
                self.log(f"停止失败：{exc}")
                messagebox.showerror("停止未确认", str(exc), parent=self)
            self.update_controls()
        if self.driver and self.driver.active and not self.monitor_failed and self.job is None and self.stop_future is None and monotonic() >= self.next_receive:
            self.run("接收测试结果", self.driver.receive, self.add_results, pump=True)
        self.after(60, self.poll)

    def connect(self, simulate=False):
        if not simulate:
            if self.uses_serial:
                try:
                    self.app.connections.validate_serial_port(self, self.address.get())
                except ValueError as exc:
                    self.status.set(str(exc))
                    return
            elif not self.address.get():
                self.status.set("请手动选择实际枚举到的 USB VISA 资源；未枚举时核对 USB 驱动或选择实际串口路径。")
                return
        address, interface = self.address.get(), self.transport_kind.get()
        baud, parity = int(self.baud.get()), PARITIES[self.parity.get()]
        self.simulation = simulate

        def operation():
            connection = (SafetySimulator() if simulate else THVisa(address) if interface == USB_VISA else
                          THSerial(address, baud, parity, character_echo=interface == RS232))
            driver = TH9110(connection, self.log)
            try:
                model, firmware = driver.identify()
                mode = driver.initialize()
                return driver, model, firmware, mode
            except Exception:
                connection.close()
                raise

        def complete(value):
            self.driver, model, firmware, self.normal_mode = value
            self.identity.set(f"{'模拟设备' if simulate else interface} · {model} · {firmware}")
            self.snapshot = None
            self.monitor_failed = False
            self.command_status.set("尚未由软件启动；实际输出状态以本体为准。")
            self.file_hint.set("模拟内置 DEMO_AC、DEMO_DC、DEMO_IR，均为 STEP 1。" if simulate else "仪器内部方案名；载入会替换当前工作方案，不会启动测试。")

        self.run("连接安规测试仪", operation, complete)

    def read_step(self):
        try:
            step, kind = self.key()
        except ValueError as exc:
            messagebox.showerror("检查步骤", str(exc), parent=self)
            return
        self.run("读取已有步骤", lambda: self.driver.read_step(step, kind), self.show_settings)

    def apply(self):
        try:
            step, kind = self.key()
            values = {}
            for field in FIELDS[kind]:
                text = self.inputs[field.key].get()
                values[field.key] = {name: code for code, name in field.choices}[text] if field.choices else val(text, field.label)
            settings = StepSettings(step, kind, values)
            settings.validate()
        except (ValueError, KeyError) as exc:
            messagebox.showerror("检查测试参数", str(exc), parent=self)
            return

        def complete(actual):
            self.dirty = False
            self.show_settings(actual)

        self.run("应用已有步骤参数", lambda: self.driver.apply(settings), complete)

    def start(self):
        confirmed = self.snapshot
        if confirmed is None or self.dirty or self.job is not None or self.stop_future is not None:
            self.status.set("请先完成已有步骤的读取/应用，清除待写入修改，再启动测试。")
            return
        if not messagebox.askokcancel("启动高压测试", "将启动仪器当前整个方案，可能包括其他步骤。\n"
                                     "普通模式执行一次、失败停止；互锁及保护保持本体设置。\n"
                                     f"已核对 STEP {confirmed.step}：{KINDS[confirmed.kind]}，{confirmed.values['VOLT']:g} V。\n"
                                     "请确认整个方案和接线，并确保人员远离测试端。", parent=self):
            return

        def complete(_):
            self.monitor_failed = False
            self.command_status.set("启动指令已发送，正在接收结果；整体结束请看本体。")
            self.tabs.select(1)

        self.run("发送高压启动指令", lambda: self.driver.start(confirmed), complete)

    def stop(self):
        if self.driver is None or self.stop_future is not None:
            return
        self.driver.cancel_requested.set()
        self.stop_future = self.worker.submit(self.driver.stop)
        self.command_status.set("停止已排队，等待当前通信结束后发送。")
        self.update_controls()

    def file_action(self, action):
        name = self.filename.get().strip()
        if action == "LOAD" and not messagebox.askokcancel("载入仪器内部方案", f"将用仪器内部文件 {name} 替换当前工作方案，不会启动测试。", parent=self):
            return
        if action == "SAVE" and not messagebox.askokcancel("保存仪器内部方案", f"将当前仪器方案保存为 {name}，可能覆盖仪器内的同名方案。", parent=self):
            return

        def operation():
            self.driver.file_action(action, name)
            return int(val(self.driver.query("FUNC:MODE?"), "仪器模式"))

        def complete(mode):
            self.normal_mode = mode
            if action == "LOAD":
                self.snapshot = None
                self.readback.set("方案已更换，请选择与本体实际类型一致的已有步骤并重新读取。")
            self.file_hint.set(f"仪器内部方案 {name} · {'已载入' if action == 'LOAD' else '已保存'}")

        self.run("载入方案" if action == "LOAD" else "保存方案", operation, complete)

    def add_results(self, results):
        for result in results:
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            source = "模拟" if self.simulation else "实机"
            self.history.append((stamp, source, result))
            voltage = "—" if result.voltage_kv is None else f"{result.voltage_kv:g}"
            self.results.insert("", "end", values=(f"{source} / {result.step if result.step is not None else '—'}", result.kind, voltage,
                                                      result.display_measurement, result.conclusion, stamp))
        if results:
            self.results.yview_moveto(1)
            self.command_status.set(f"已收到 {len(self.history)} 条步骤结果；不代表整体测试已结束。")

    def export_results(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", initialfile="TH9110_测试结果.csv",
                                          filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(("ReadTime", "Source", "Step", "Mode", "Voltage_kV", "MeasuredRaw", "Unit", "InstrumentConclusion", "RawReply"))
                writer.writerows((stamp, source, row.step, row.kind, row.voltage_kv, row.measured,
                                  "A" if row.kind in {"AC", "DC"} else "RAW", row.conclusion, row.raw)
                                 for stamp, source, row in self.history)
            self.status.set(f"已导出 {len(self.history)} 条结果：{path}")
        except OSError as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)

    def disconnect(self):
        driver = self.driver

        def operation():
            try:
                driver.close()
            except Exception as exc:
                return str(exc)

        def complete(error):
            self.driver = None
            self.snapshot = None
            self.identity.set("TH9110 · 未连接")
            self.command_status.set("连接已断开；输出状态请确认本体。" if not error else "连接已关闭，但停止未确认，请检查本体。")
            if error:
                self.log(f"停止未确认，连接已释放：{error}")

        self.run("发送停止并断开连接", operation, complete)

    def release(self):
        try:
            if self.driver:
                self.driver.close()
        finally:
            self.worker.shutdown(wait=False)
