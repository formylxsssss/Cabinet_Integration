"""TH9110 program editor, system settings, storage, and test results."""

import csv
from datetime import date, datetime, time
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from time import monotonic

from .safety_ui import SafetyPane as BasicSafetyPane
from .safety_simulator import SafetySimulator
from .th9110 import ActionCancelled, TH9110
from .th9110_program import (BREAK_FIELDS, ENV_FIELDS, KIND_NAMES, STEP_FIELDS, TEST_FIELDS,
                              Program, ProgramStep, default_step)
from .th9110_transport import RS232, USB_VISA, THSerial, THVisa
from .serial_scpi import PARITIES
from .visa_usb import CommunicationError


HELP = """1. 连接与读取
本体选择 USBTMC；在“设备连接”页选择 USB DEVICE（VISA）并连接。连接后自动读取当前工作模式、普通方案或击穿参数、测试设置和界面声音设置。上方“读取仪器方案与设置”可重新读取。
仪器新建后可能返回 0 V 空白步骤；软件会保留真实回读，并准备合法的电脑草稿，写入后才生效。方案与系统设置分别读取，一项异常时其它已读成功的设置仍可使用。

2. 编辑普通方案
左侧列出整套方案，点选一个 STEP 在右侧编辑。支持 ACW、DCW、IR、暂停 PA、开短路 OSC。输入修改后先点“更新草稿”。新建、新增、插入、复制、删除、上移、下移只改变电脑中的草稿；“撤销”可恢复前一次草稿。
“写入整套方案”才会修改仪器当前工作方案。软件先回读核对仪器未被其它操作改变，再备份原方案，写入并逐项回读；不会启动测试。备份位置会显示在页面下方。
若只改一个已有 STEP，可点“写入当前步骤”。改变多个步骤或顺序时使用“写入整套方案”。

3. 参数单位
普通耐压电压使用 V、电流限值使用 mA、绝缘电阻使用 MΩ、时间使用 s。结果表中的电压使用 kV。暂停时间 0 表示等待本体按键；OSC 标准电容使用 nF，采样按钮会实际进行标准电容采样。

4. 测试设置与界面设置
在“系统设置”中修改触发方式、执行一次/重复/连续、失败处理、各项时间、补偿、量程和触电保护。“应用测试设置”仅写入改变的项目并回读，不启动测试。触电保护设为关闭或浮地时会单独提示。
“界面与声音”提供语言、声音、亮度和按键控制方式。“日期时间”可读取或设置仪器时钟。本设备未提供的项目显示为“不适用”，不会写入。

5. 电压击穿
上方选择“电压击穿”，点“切换工作模式”，再在“电压击穿”页读取、修改并应用参数。普通方案与击穿参数分开编辑。击穿测试可能损坏被测件，启动前必须核对电压范围和电流限值。

6. 文件管理
“文件与备份”中，电脑 JSON 文件用于在电脑保存、导入和交换草稿；导入不自动写入仪器。仪器文件名是本体内部存储或本体前面板 U 盘里的名称，不是电脑文件路径。支持保存、载入、删除，以及内部存储与本体 U 盘之间复制。“仪器文件列表”打开本体 FILE 页面。
载入仪器文件后会重新读取，替换当前电脑草稿。保存到仪器只保存仪器当前设置，不会代替“写入整套方案”。

7. 启动与结束
普通方案须与仪器回读一致，击穿模式须已读取/应用参数，且没有未应用的输入修改。选择“电脑 / 总线”后，先点“应用测试设置（不启动）…”，再点页面上方或测试设置内的“电脑总线触发…”。选择和应用触发方式本身不会启动；点击触发按钮后仍须确认高压测试。按钮不可用时，页面会显示需要完成的操作。
若当前为按键/外部触发，点击“电脑总线触发…”的弹窗会明确提示切到电脑总线触发；执行方式和失败处理保留你已确认的设置。
启动的是整套方案，不只选中的 STEP。结果逐步显示在“测试结果”，可导出当前列表的 CSV。某一步 PASS 不代表整体结束。接收结束后点“停止 / 结束本次”；放电和实际输出状态以仪器本体为准。紧急停止使用本体 STOP。
使用本体按键或外部触发时，应用对应触发方式后点“接收本体/外部…”。软件准备结果接收并切到测试页，不发送启动命令；外部信号可能立即启动测试，须先核对接线和防护。结束时同样点“停止 / 结束本次”。
"""


class Form(ttk.Frame):
    def __init__(self, parent, changed=lambda: None, columns=2):
        super().__init__(parent)
        self.changed = changed
        self.columns = columns
        self.loading = False
        self.dirty = False
        self.loaded = False
        self.fields = ()
        self.variables = {}
        self.widgets = []
        self.unavailable = set()

    def build(self, fields, values=None):
        self.loading = True
        for widget in self.winfo_children(): widget.destroy()
        self.fields, self.variables, self.widgets = tuple(fields), {}, []
        self.unavailable = set()
        for column in (1, 4): self.columnconfigure(column, weight=1)
        for index, field in enumerate(fields):
            row, column = index // self.columns, (index % self.columns) * 3
            ttk.Label(self, text=field.label).grid(row=row, column=column, sticky="w", padx=(0, 5), pady=6)
            variable = tk.StringVar()
            widget = (ttk.Combobox(self, textvariable=variable, values=list(dict(field.choices).values()), width=16, state="readonly")
                      if field.choices else ttk.Entry(self, textvariable=variable, width=16))
            widget.grid(row=row, column=column + 1, sticky="ew")
            ttk.Label(self, text=field.unit).grid(row=row, column=column + 2, sticky="w", padx=(4, 12))
            self.variables[field.key] = variable
            self.widgets.append((field, widget))
            variable.trace_add("write", self.edited)
        self.loading = False
        self.show(values)

    def show(self, values):
        self.loading = True
        self.loaded = values is not None
        self.unavailable = set()
        for field in self.fields:
            value = values.get(field.key) if values is not None else field.default
            if value is None:
                self.unavailable.add(field.key)
                text = "不适用"
            elif field.choices:
                text = dict(field.choices).get(value, str(value))
            else:
                text = str(value) if isinstance(value, str) else f"{value:g}"
            self.variables[field.key].set(text)
        self.loading = False
        self.dirty = False
        self.enable(True)

    def edited(self, *_):
        if not self.loading:
            self.dirty = True
            self.changed()

    def values(self):
        values = {}
        for field in self.fields:
            if field.key in self.unavailable:
                values[field.key] = None
                continue
            text = self.variables[field.key].get()
            if field.choices:
                try: text = {label: number for number, label in field.choices}[text]
                except KeyError: raise ValueError(f"请选择{field.label}。")
            values[field.key] = field.parse(text)
        return values

    def enable(self, enabled):
        for field, widget in self.widgets:
            state = "disabled" if not enabled or field.key in self.unavailable else "readonly" if field.choices else "normal"
            widget.configure(state=state)


def scrolling_tab(notebook, title):
    tab = ttk.Frame(notebook, padding=10)
    notebook.add(tab, text=title)
    bar = ttk.Scrollbar(tab)
    bar.pack(side="right", fill="y")
    canvas = tk.Canvas(tab, width=200, height=140, highlightthickness=0, background="#f0f4f8", yscrollcommand=bar.set)
    canvas.pack(fill="both", expand=True)
    bar.configure(command=canvas.yview)
    body = ttk.Frame(canvas)
    window = canvas.create_window(0, 0, window=body, anchor="nw")
    body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
    def wheel(event):
        if str(event.widget).startswith(str(tab)) and event.widget.winfo_class() != "TCombobox":
            delta = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120)
            canvas.yview_scroll(delta, "units")
    for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"): tab.bind_all(event, wheel, add="+")
    return tab, body


class SafetyPane(BasicSafetyPane):
    def build(self):
        self.draft = Program((default_step(),))
        self.confirmed_program = None
        self.last_read_errors = {}
        self.test_snapshot = self.env_snapshot = self.break_snapshot = None
        self.undo_stack = []
        self.selected = 0
        self.selecting = False
        self.program_hint = tk.StringVar(value="电脑草稿 · 尚未写入仪器")
        self.backup_hint = tk.StringVar(value="写入前会自动备份仪器当前方案。")
        self.mode_choice = tk.StringVar(value="普通方案")
        self.trigger_hint = tk.StringVar()
        self.storage = tk.StringVar(value="内部存储")
        heading = ttk.Frame(self)
        heading.pack(fill="x")
        ttk.Label(heading, text="TH9110 安规测试仪", style="Section.TLabel").pack(side="left")
        ttk.Button(heading, text="设备连接", command=lambda: self.app.notebook.select(self.app.connections)).pack(side="right")
        ttk.Button(heading, text="使用说明", command=self.show_help).pack(side="right", padx=8)
        ttk.Label(self, textvariable=self.identity, style="Muted.TLabel").pack(anchor="w", pady=(5, 8))
        actions = ttk.Frame(self)
        actions.pack(fill="x")
        self.read_all_button = ttk.Button(actions, text="读取仪器方案与设置", command=self.read_all)
        self.read_all_button.pack(side="left")
        self.mode_selector = ttk.Combobox(actions, textvariable=self.mode_choice, values=("普通方案", "电压击穿"), state="readonly", width=12)
        self.mode_selector.pack(side="left", padx=(10, 5))
        self.mode_selector.bind("<<ComboboxSelected>>", self.mode_edited)
        self.mode_button = ttk.Button(actions, text="切换工作模式", command=self.switch_mode)
        self.mode_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="停止 / 结束本次", command=self.stop)
        self.stop_button.pack(side="right")
        self.start_button = ttk.Button(actions, text="电脑总线触发…", command=self.start, style="Primary.TButton")
        self.start_button.pack(side="right", padx=8)
        self.listen_button = ttk.Button(actions, text="接收本体/外部…", command=self.listen)
        self.listen_button.pack(side="right")
        ttk.Label(self, textvariable=self.trigger_hint, style="Muted.TLabel", wraplength=980).pack(anchor="w", pady=(7, 0))
        ttk.Label(self, textvariable=self.command_status, style="State.TLabel", wraplength=980).pack(anchor="w", pady=8)
        footer = ttk.Frame(self)
        footer.pack(side="bottom", fill="x", pady=(7, 0))
        ttk.Label(footer, textvariable=self.backup_hint, style="Muted.TLabel", wraplength=920).pack(anchor="w")
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel", wraplength=920).pack(anchor="w", pady=(3, 0))
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self.build_program()
        self.break_tab, break_body = scrolling_tab(self.tabs, "电压击穿")
        self.break_form = Form(break_body, self.update_controls)
        self.break_form.build(BREAK_FIELDS)
        self.break_form.pack(fill="x")
        self.break_apply = ttk.Button(break_body, text="应用并保存击穿参数（不启动）", command=self.apply_breakdown)
        self.break_apply.pack(anchor="w", pady=10)
        ttk.Label(break_body, text="起始 / 终止电压单位 V；电流限值单位 mA。击穿测试可能损坏被测件。切换到电压击穿模式后再启动。",
                  wraplength=900, style="Muted.TLabel").pack(anchor="w")
        self.build_system()
        self.build_files()
        self.build_results()

    def build_program(self):
        self.program_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.program_tab, text="普通方案")
        panes = ttk.Panedwindow(self.program_tab, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left, right = ttk.Frame(panes, padding=(0, 0, 8, 0)), ttk.Frame(panes, padding=(8, 0, 0, 0))
        panes.add(left, weight=2)
        panes.add(right, weight=3)
        area = ttk.Frame(left)
        area.pack(fill="both", expand=True)
        bar = ttk.Scrollbar(area)
        bar.pack(side="right", fill="y")
        self.step_tree = ttk.Treeview(area, columns=("step", "kind", "summary"), show="headings", selectmode="browse", yscrollcommand=bar.set, height=4)
        for key, label, width in (("step", "STEP", 48), ("kind", "类型", 116), ("summary", "主要参数", 220)):
            self.step_tree.heading(key, text=label)
            self.step_tree.column(key, width=width, minwidth=40, stretch=key == "summary")
        self.step_tree.pack(fill="both", expand=True)
        bar.configure(command=self.step_tree.yview)
        self.step_tree.bind("<<TreeviewSelect>>", self.select_step)
        buttons = ttk.Frame(left)
        buttons.pack(fill="x", pady=8)
        self.local_buttons = []
        for index, (text, action) in enumerate((("新建方案", self.new_program), ("新增", lambda: self.insert_step(at_end=True)),
                ("插入", self.insert_step), ("复制步骤", self.duplicate_step), ("删除", self.delete_local),
                ("上移", lambda: self.move_step(-1)), ("下移", lambda: self.move_step(1)), ("撤销", self.undo))):
            button = ttk.Button(buttons, text=text, command=action)
            button.grid(row=index // 4, column=index % 4, sticky="ew", padx=(0, 4), pady=3)
            buttons.columnconfigure(index % 4, weight=1)
            self.local_buttons.append(button)
        self.write_all_button = ttk.Button(left, text="写入整套方案（不启动）…", command=self.write_program, style="Primary.TButton")
        self.write_all_button.pack(fill="x")
        ttk.Label(left, textvariable=self.program_hint, wraplength=380, style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        header = ttk.Frame(right)
        header.pack(fill="x")
        self.editor_title = ttk.Label(header, text="STEP 1", style="Section.TLabel")
        self.editor_title.pack(side="left")
        self.kind_selector = ttk.Combobox(header, textvariable=self.kind, values=list(KIND_NAMES.values()), state="readonly", width=18)
        self.kind_selector.pack(side="right")
        self.kind_selector.bind("<<ComboboxSelected>>", self.change_kind)
        editor_tabs = ttk.Notebook(right)
        editor_tabs.pack(fill="both", expand=True, pady=(8, 0))
        _, body = scrolling_tab(editor_tabs, "步骤参数")
        self.step_form = Form(body, self.update_controls, columns=1)
        self.step_form.pack(fill="both", expand=True)
        self.editor_buttons = ttk.Frame(right)
        self.editor_buttons.pack(side="bottom", fill="x", pady=(8, 0), before=editor_tabs)
        self.draft_button = ttk.Button(self.editor_buttons, text="更新草稿", command=self.commit_editor)
        self.draft_button.pack(side="left")
        self.reset_button = ttk.Button(self.editor_buttons, text="撤销输入", command=self.show_editor)
        self.reset_button.pack(side="left", padx=5)
        self.write_step_button = ttk.Button(self.editor_buttons, text="写入当前步骤…", command=self.write_step)
        self.write_step_button.pack(side="left")
        self.sample_button = ttk.Button(right, text="OSC：采样标准电容…", command=self.sample_os)
        self.sample_button.pack(anchor="w", pady=(6, 0))
        self.refresh_program()

    def build_system(self):
        self.system_tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(self.system_tab, text="系统设置")
        inner = ttk.Notebook(self.system_tab)
        inner.pack(fill="both", expand=True)
        _, body = scrolling_tab(inner, "测试设置")
        trigger_actions = ttk.Frame(body)
        trigger_actions.pack(fill="x", pady=(0, 5))
        self.test_apply = ttk.Button(trigger_actions, text="应用测试设置（不启动）…", command=lambda: self.apply_group("test"))
        self.test_apply.pack(side="left", padx=(0, 10))
        self.bus_trigger_button = ttk.Button(trigger_actions, text="电脑总线触发…", command=self.start, style="Primary.TButton")
        self.bus_trigger_button.pack(side="left")
        ttk.Label(trigger_actions, text="修改后先应用，再触发并确认启动", style="Muted.TLabel").pack(side="left", padx=12)
        ttk.Label(body, textvariable=self.trigger_hint, style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(0, 5))
        self.test_form = Form(body, self.update_controls)
        self.test_form.build(TEST_FIELDS)
        self.test_form.pack(fill="x")
        ttk.Label(body, text="普通、重复及连续循环均按此处设置执行。触发方式决定使用本体按键、外部信号还是电脑总线启动。",
                  wraplength=900, style="Muted.TLabel").pack(anchor="w")
        _, body = scrolling_tab(inner, "界面与声音")
        self.env_form = Form(body, self.update_controls)
        self.env_form.build(ENV_FIELDS)
        self.env_form.pack(fill="x")
        controls = ttk.Frame(body)
        controls.pack(fill="x", pady=10)
        self.env_apply = ttk.Button(controls, text="应用界面与声音设置", command=lambda: self.apply_group("env"))
        self.env_apply.pack(side="left")
        self.unlock_button = ttk.Button(controls, text="解除面板按键锁定", command=self.unlock)
        self.unlock_button.pack(side="left", padx=8)
        clock = ttk.Frame(inner, padding=18)
        inner.add(clock, text="日期时间")
        self.clock_date = tk.StringVar(value=date.today().isoformat())
        self.clock_time = tk.StringVar(value=datetime.now().strftime("%H:%M:%S"))
        self.clock_hint = tk.StringVar(value="尚未读取仪器时钟。")
        self.clock_widgets = []
        for row, (label, variable) in enumerate((("日期 YYYY-MM-DD", self.clock_date), ("时间 HH:MM:SS", self.clock_time))):
            ttk.Label(clock, text=label).grid(row=row, column=0, sticky="w", pady=7)
            entry = ttk.Entry(clock, textvariable=variable, width=24)
            entry.grid(row=row, column=1, padx=12, pady=7)
            self.clock_widgets.append(entry)
        actions = ttk.Frame(clock)
        actions.grid(row=2, column=0, columnspan=2, sticky="w", pady=12)
        self.clock_buttons = []
        for label, action in (("读取仪器时钟", self.read_clock), ("填入电脑时间", self.fill_clock), ("写入时钟", self.write_clock)):
            button = ttk.Button(actions, text=label, command=action)
            button.pack(side="left", padx=(0, 6))
            self.clock_buttons.append(button)
        ttk.Label(clock, textvariable=self.clock_hint).grid(row=3, column=0, columnspan=2, sticky="w")

    def build_files(self):
        self.files_tab, body = scrolling_tab(self.tabs, "文件与备份")
        ttk.Label(body, text="电脑方案文件", style="Section.TLabel").pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(fill="x", pady=10)
        self.import_button = ttk.Button(row, text="导入电脑 JSON 草稿", command=self.import_program)
        self.export_button = ttk.Button(row, text="导出草稿 JSON", command=self.export_program)
        self.import_button.pack(side="left")
        self.export_button.pack(side="left", padx=8)
        ttk.Label(body, text="导入只更新电脑草稿；需要修改仪器时，再写入整套方案。原方案备份同样可用 JSON 导入恢复。",
                  wraplength=900, style="Muted.TLabel").pack(anchor="w")
        ttk.Separator(body).pack(fill="x", pady=18)
        ttk.Label(body, text="仪器文件", style="Section.TLabel").pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(fill="x", pady=10)
        self.storage_selector = ttk.Combobox(row, textvariable=self.storage, values=("内部存储", "仪器前面板 U 盘"), width=20, state="readonly")
        self.storage_selector.pack(side="left")
        self.file_entry = ttk.Entry(row, textvariable=self.filename, width=28)
        self.file_entry.pack(side="left", padx=10)
        self.file_buttons = []
        row = ttk.Frame(body)
        row.pack(fill="x", pady=8)
        for label, action in (("载入方案…", lambda: self.file_action("LOAD")), ("保存当前仪器方案…", lambda: self.file_action("SAVE")),
                              ("删除文件…", lambda: self.file_action("DEL")), ("复制到另一存储…", lambda: self.file_action("COPY")),
                              ("仪器文件列表", lambda: self.device_page("FILE"))):
            button = ttk.Button(row, text=label, command=action)
            button.pack(side="left", padx=(0, 6))
            self.file_buttons.append(button)
        ttk.Label(body, text="文件名使用英文、数字、下划线或连字符，不含路径和扩展名。这里的 U 盘插在仪器前面板，文件列表在仪器 FILE 页面查看。",
                  wraplength=900, style="Muted.TLabel").pack(anchor="w", pady=8)
        ttk.Label(body, textvariable=self.file_hint, wraplength=900).pack(anchor="w", pady=8)

    def build_results(self):
        self.result_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.result_tab, text="测试结果")
        top = ttk.Frame(self.result_tab)
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="显示逐步骤回传；结束本次后再开始下一次。", style="Muted.TLabel").pack(side="left")
        ttk.Button(top, text="导出结果 CSV", command=self.export_results).pack(side="right")
        self.clear_results_button = ttk.Button(top, text="清空列表", command=self.clear_results)
        self.clear_results_button.pack(side="right", padx=6)
        area = ttk.Frame(self.result_tab)
        area.pack(fill="both", expand=True)
        bar = ttk.Scrollbar(area)
        bar.pack(side="right", fill="y")
        self.results = ttk.Treeview(area, columns=("step", "kind", "voltage", "measured", "conclusion", "time"), show="headings", yscrollcommand=bar.set)
        for key, label, width in (("step", "来源 / STEP", 110), ("kind", "类型", 65), ("voltage", "电压 kV", 95),
                                   ("measured", "测量值", 190), ("conclusion", "结论", 95), ("time", "接收时间", 190)):
            self.results.heading(key, text=label)
            self.results.column(key, width=width, minwidth=40)
        self.results.pack(fill="both", expand=True)
        bar.configure(command=self.results.yview)

    def show_help(self):
        window = tk.Toplevel(self)
        window.title("安规测试仪 · 使用说明")
        window.geometry("780x670")
        window.transient(self.app.root)
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        area = ttk.Frame(body)
        area.pack(fill="both", expand=True)
        bar = ttk.Scrollbar(area)
        bar.pack(side="right", fill="y")
        text = tk.Text(area, wrap="word", relief="flat", font="TkDefaultFont", padx=12, pady=10, yscrollcommand=bar.set)
        text.insert("1.0", HELP)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        bar.configure(command=text.yview)
        ttk.Button(body, text="关闭", command=window.destroy).pack(side="right", pady=(10, 0))

    def free(self):
        return self.job is None and self.stop_future is None and not (self.driver and self.driver.active)

    def update_controls(self):
        if not hasattr(self, "test_form"): return
        free = self.free() and not getattr(self.app, "closing", False)
        connected = self.driver is not None
        transport_failed = connected and getattr(self.driver.connection, "failed", False)
        online = free and connected and not transport_failed
        normal = online and self.normal_mode == 0
        for button in self.local_buttons + [self.draft_button, self.reset_button, self.import_button, self.export_button]:
            button.configure(state="normal" if free else "disabled")
        self.step_form.enable(free)
        self.kind_selector.configure(state="readonly" if free else "disabled")
        for button in (self.read_all_button, self.mode_button, self.unlock_button, *self.file_buttons, *self.clock_buttons):
            button.configure(state="normal" if online else "disabled")
        self.mode_selector.configure(state="readonly" if online else "disabled")
        self.storage_selector.configure(state="readonly" if online else "disabled")
        self.file_entry.configure(state="normal" if online else "disabled")
        for widget in self.clock_widgets: widget.configure(state="normal" if online else "disabled")
        known = self.confirmed_program is not None
        self.write_all_button.configure(state="normal" if normal and known else "disabled")
        self.write_step_button.configure(state="normal" if normal and self.single_step_change() else "disabled")
        self.sample_button.configure(state="normal" if normal and self.draft.steps[self.selected].kind == "OS" and self.draft == self.confirmed_program and not self.step_form.dirty else "disabled")
        if self.draft.steps[self.selected].kind == "OS":
            if not self.sample_button.winfo_manager(): self.sample_button.pack(anchor="w", pady=(6, 0))
        else:
            self.sample_button.pack_forget()
        for form, button, snapshot in ((self.test_form, self.test_apply, self.test_snapshot), (self.env_form, self.env_apply, self.env_snapshot), (self.break_form, self.break_apply, self.break_snapshot)):
            form.enable(online and snapshot is not None)
            button.configure(state="normal" if online and snapshot is not None else "disabled")
        reason = self.start_block_reason()
        for button in (self.start_button, self.bus_trigger_button):
            button.configure(state="disabled" if reason else "normal")
        trigger = self.test_snapshot.get("TRGMODE") if self.test_snapshot is not None else None
        trigger_name = {0: "本体按键", 1: "外部触发", 2: "电脑 / 总线"}.get(trigger, "尚未读取")
        hint = reason or ("点击“电脑总线触发…”并确认后开始整套测试。" if trigger == 2 else
                          "本体/外部启动时点“接收本体/外部…”；电脑启动时点“电脑总线触发…”并确认切换。")
        self.trigger_hint.set(f"仪器触发方式：{trigger_name}。{hint}")
        self.listen_button.configure(state="normal" if not reason and trigger in (0, 1) else "disabled")
        self.stop_button.configure(state="normal" if connected and self.stop_future is None else "disabled")
        self.clear_results_button.configure(state="normal" if free else "disabled")
        if hasattr(self, "connect_button"):
            for button in (self.connect_button, self.demo_button): button.configure(state="normal" if free and not connected else "disabled")
            self.disconnect_button.configure(state="normal" if free and connected else "disabled")
            for widget in (self.resources, self.transport_selector): widget.configure(state="readonly" if free and not connected else "disabled")
            for widget in (self.baud_selector, self.parity_selector): widget.configure(state="readonly" if free and not connected and self.uses_serial else "disabled")
            self.app.connections.refresh()

    def start_block_reason(self):
        """Use the same readiness checks for both visible trigger entry points."""
        if getattr(self.app, "closing", False): return "程序正在退出。"
        if self.driver is None: return "请先在设备连接页连接安规测试仪。"
        if getattr(self.driver.connection, "failed", False): return "通信已异常，请断开后重新连接。"
        if self.stop_future is not None: return "正在停止，请等待完成。"
        if self.job is not None: return "正在通信，请等待当前操作完成。"
        if self.driver.active: return "正在接收测试结果；再次触发前请先点“停止 / 结束本次”。"
        if self.normal_mode not in (0, 1): return "请先读取仪器工作模式。"
        if self.mode_choice.get() != ("普通方案" if self.normal_mode == 0 else "电压击穿"):
            return "请先点击“切换工作模式”，使仪器与所选模式一致。"
        if self.test_snapshot is None: return "请先读取仪器的测试设置。"
        if self.test_form.dirty: return "触发方式或测试设置尚未应用，请先点“应用测试设置（不启动）…”。"
        if self.step_form.dirty: return "步骤参数尚未保存，请先更新草稿并写入仪器，或重新读取。"
        if self.normal_mode == 0:
            if self.confirmed_program is None: return "请先读取仪器的完整方案。"
            if self.draft != self.confirmed_program: return "电脑草稿尚未写入仪器，请先写入方案或重新读取。"
        elif self.normal_mode == 1:
            if self.break_snapshot is None: return "请先读取仪器的击穿参数。"
            if self.break_form.dirty: return "击穿参数尚未应用，请先应用或重新读取。"
        return ""

    def single_step_change(self):
        confirmed = self.confirmed_program
        return (confirmed is not None and len(confirmed.steps) == len(self.draft.steps)
                and all(a == b for i, (a, b) in enumerate(zip(confirmed.steps, self.draft.steps)) if i != self.selected))

    def refresh_program(self):
        self.selecting = True
        self.step_tree.delete(*self.step_tree.get_children())
        for index, step in enumerate(self.draft.steps):
            self.step_tree.insert("", "end", iid=str(index), values=(index + 1, KIND_NAMES[step.kind], step.summary()))
        self.selected = min(self.selected, len(self.draft.steps) - 1)
        self.step_tree.selection_set(str(self.selected))
        self.step_tree.see(str(self.selected))
        self.selecting = False
        self.show_editor()
        self.program_hint.set(f"{len(self.draft.steps)} 个步骤 · " + ("与仪器最近回读一致" if self.draft == self.confirmed_program else "电脑草稿尚未写入仪器"))
        self.update_controls()

    def show_editor(self):
        step = self.draft.steps[self.selected]
        self.editor_title.configure(text=f"STEP {self.selected + 1}")
        self.kind.set(KIND_NAMES[step.kind])
        self.step_form.build(STEP_FIELDS[step.kind], step.values)
        self.update_controls()

    def current_editor(self):
        kind = next(key for key, name in KIND_NAMES.items() if name == self.kind.get())
        return ProgramStep(kind, self.step_form.values()).validate()

    def commit_editor(self):
        try: step = self.current_editor()
        except (ValueError, CommunicationError) as error:
            messagebox.showerror("检查步骤参数", str(error), parent=self)
            return False
        if step != self.draft.steps[self.selected]:
            self.push_undo()
            steps = list(self.draft.steps)
            steps[self.selected] = step
            self.draft = Program(tuple(steps))
        self.refresh_program()
        return True

    def push_undo(self):
        self.undo_stack.append((self.draft, self.selected))
        del self.undo_stack[:-20]

    def select_step(self, _=None):
        if self.selecting or not self.step_tree.selection(): return
        selected = int(self.step_tree.selection()[0])
        if selected == self.selected: return
        if self.step_form.dirty and not self.commit_editor():
            self.selecting = True
            self.step_tree.selection_set(str(self.selected))
            self.selecting = False
            return
        self.selected = selected
        self.show_editor()

    def change_kind(self, _=None):
        kind = next(key for key, name in KIND_NAMES.items() if name == self.kind.get())
        self.step_form.build(STEP_FIELDS[kind], default_step(kind).values)
        self.step_form.dirty = True
        self.update_controls()

    def new_program(self):
        self.push_undo()
        self.draft, self.selected = Program((default_step(),)), 0
        self.refresh_program()
        self.status.set("已新建电脑草稿；写入整套方案后才会修改仪器。")

    def insert_step(self, at_end=False):
        if not self.commit_editor(): return
        if len(self.draft.steps) >= 50:
            self.status.set("一套方案最多 50 个步骤。")
            return
        self.push_undo()
        position = len(self.draft.steps) if at_end else self.selected + 1
        steps = list(self.draft.steps)
        steps.insert(position, default_step())
        self.draft, self.selected = Program(tuple(steps)), position
        self.refresh_program()

    def duplicate_step(self):
        if not self.commit_editor() or len(self.draft.steps) >= 50: return
        self.push_undo()
        steps = list(self.draft.steps)
        steps.insert(self.selected + 1, steps[self.selected])
        self.draft, self.selected = Program(tuple(steps)), self.selected + 1
        self.refresh_program()

    def delete_local(self):
        if len(self.draft.steps) <= 1:
            self.status.set("方案至少保留一个步骤；可更改该步骤类型或新建方案。")
            return
        self.push_undo()
        self.draft = Program(self.draft.steps[:self.selected] + self.draft.steps[self.selected + 1:])
        self.refresh_program()

    def move_step(self, delta):
        if not self.commit_editor(): return
        other = self.selected + delta
        if not 0 <= other < len(self.draft.steps): return
        self.push_undo()
        steps = list(self.draft.steps)
        steps[self.selected], steps[other] = steps[other], steps[self.selected]
        self.draft, self.selected = Program(tuple(steps)), other
        self.refresh_program()

    def undo(self):
        if self.undo_stack:
            self.draft, self.selected = self.undo_stack.pop()
            self.refresh_program()

    def connect(self, simulate=False):
        if self.driver is not None or not self.free(): return
        if self.step_form.dirty and not self.commit_editor(): return
        address, interface = self.address.get(), self.transport_kind.get()
        if not simulate:
            try:
                if self.uses_serial: self.app.connections.validate_serial_port(self, address)
                elif not address: raise ValueError("请扫描并选择 TH9110 的 USB 地址。")
            except ValueError as error:
                self.status.set(str(error))
                return
        baud, parity = int(self.baud.get()), PARITIES[self.parity.get()]
        def operation():
            connection = SafetySimulator() if simulate else THVisa(address) if interface == USB_VISA else THSerial(address, baud, parity, character_echo=interface == RS232)
            driver = TH9110(connection, self.log)
            try:
                model, firmware = driver.identify()
                return driver, model, firmware, driver.initialize()
            except Exception:
                connection.close()
                raise
        def complete(value):
            self.driver, model, firmware, self.normal_mode = value
            self.simulation = simulate
            self.identity.set(f"{'模拟设备' if simulate else interface} · {model} · {firmware}")
            self.command_status.set("已连接，正在读取仪器当前方案与设置。")
            self.read_all(preserve_draft=bool(self.undo_stack))
        self.run("连接安规测试仪", operation, complete)

    def read_all(self, preserve_draft=False):
        if self.driver is None or not self.free(): return
        control = self.driver.program
        changed = (self.confirmed_program is not None and self.draft != self.confirmed_program or self.step_form.dirty
                   or self.test_form.dirty or self.env_form.dirty or self.break_form.dirty)
        if not preserve_draft and changed:
            if not messagebox.askokcancel("重新读取仪器", "读取后将用仪器值替换电脑草稿和未应用的设置输入。需要保留普通方案时请先导出 JSON。是否继续？", parent=self): return
        self.run("读取仪器方案与设置", control.read_all, lambda result: self.show_all(result, preserve_draft))

    def show_all(self, result, preserve_draft=False):
        self.normal_mode, program = result["mode"], result["program"]
        self.break_snapshot, self.test_snapshot, self.env_snapshot = result["breakdown"], result["test"], result["env"]
        self.last_read_errors = result["errors"]
        if self.normal_mode in (0, 1): self.mode_choice.set("普通方案" if self.normal_mode == 0 else "电压击穿")
        self.confirmed_program = program
        blank_steps = []
        if program is not None:
            if program.steps and not preserve_draft:
                draft = []
                for number, step in enumerate(program.steps, 1):
                    if step.kind in {"AC", "DC", "IR"} and step.values["VOLT"] == 0:
                        blank_steps.append(str(number))
                        draft.append(default_step(step.kind))
                    else:
                        draft.append(step)
                self.draft = Program(tuple(draft))
                self.selected = min(self.selected, len(program.steps) - 1)
            if not preserve_draft: self.undo_stack.clear()
            self.refresh_program()
        self.test_form.show(self.test_snapshot)
        self.env_form.show(self.env_snapshot)
        self.break_form.show(self.break_snapshot)
        if blank_steps:
            self.program_hint.set(f"仪器有 {len(blank_steps)} 个 0 V 空白步骤；50 V 电脑草稿尚未写入。")
        if self.last_read_errors:
            labels = {"mode": "工作模式", "program": "方案", "breakdown": "击穿参数", "test": "测试设置", "env": "界面与声音"}
            failed = "、".join(labels[key] for key in self.last_read_errors)
            self.command_status.set(f"{failed}读取未完成；已读取成功的设置可继续使用，详情见通信日志。")
        else:
            self.monitor_failed = False
            self.command_status.set(f"{'普通方案' if self.normal_mode == 0 else '电压击穿'}已读取；修改后应用，启动前核对整套方案。")
        if self.normal_mode == 1: self.tabs.select(self.break_tab)

    def written_program(self, program):
        self.confirmed_program = self.draft = program
        self.undo_stack.clear()
        self.refresh_program()
        self.backup_hint.set(f"原方案备份：{self.driver.program.last_backup}")
        self.command_status.set("整套方案已回读核对，未启动测试。")

    def write_program(self):
        if not self.commit_editor(): return
        try: self.draft.validate()
        except ValueError as error:
            messagebox.showerror("检查方案", str(error), parent=self)
            return
        if not messagebox.askokcancel("写入整套方案", f"将用电脑草稿的 {len(self.draft.steps)} 个步骤替换仪器当前方案。\n写入前自动备份原方案，完成后保持停止，不启动测试。", parent=self): return
        control, program, expected = self.driver.program, self.draft, self.confirmed_program
        self.run("写入整套方案", lambda: control.apply_program(program, expected), self.written_program)

    def write_step(self):
        if not self.commit_editor() or not self.single_step_change(): return
        if not messagebox.askokcancel("写入当前步骤", f"写入 STEP {self.selected + 1} 并回读整套方案，不启动测试。原方案会自动备份。", parent=self): return
        control, number, step, expected = self.driver.program, self.selected + 1, self.draft.steps[self.selected], self.confirmed_program
        self.run("写入当前步骤", lambda: control.apply_step(number, step, expected), self.written_program)

    def switch_mode(self):
        if self.step_form.dirty and not self.commit_editor(): return
        target = 0 if self.mode_choice.get() == "普通方案" else 1
        notice = "\n未应用的系统设置和击穿参数输入将重新读取。" if self.test_form.dirty or self.env_form.dirty or self.break_form.dirty else ""
        if not messagebox.askokcancel("切换工作模式", f"将停止当前操作并切到{'普通方案' if target == 0 else '电压击穿'}模式，不启动测试。{notice}", parent=self): return
        control = self.driver.program
        self.run("切换工作模式", lambda: control.switch_mode(target), lambda _: self.read_all(preserve_draft=True))

    def mode_edited(self, _=None):
        current = "普通方案" if self.normal_mode == 0 else "电压击穿"
        if self.driver and self.mode_choice.get() != current:
            self.status.set(f"已选择目标模式“{self.mode_choice.get()}”，点击“切换工作模式”后生效；仪器当前为{current}。")
        self.update_controls()

    def apply_group(self, group):
        form, snapshot, prefix, fields = ((self.test_form, self.test_snapshot, "SYST:MEA", TEST_FIELDS) if group == "test" else
                                          (self.env_form, self.env_snapshot, "SYST:ENV", ENV_FIELDS))
        try: values = form.values()
        except (ValueError, CommunicationError) as error:
            messagebox.showerror("检查设置", str(error), parent=self)
            return
        if group == "test" and values.get("GFI") in (0, 2) and snapshot.get("GFI") != values["GFI"]:
            if not messagebox.askokcancel("变更触电保护", "将把触电保护设为“关闭”或“浮地”。请核对测试环境、接线和防护措施。是否写入？", parent=self): return
        control = self.driver.program
        def complete(actual):
            if group == "test": self.test_snapshot = actual
            else: self.env_snapshot = actual
            form.show(actual)
        self.run("应用测试设置" if group == "test" else "应用界面与声音", lambda: control.apply_group(prefix, fields, values, snapshot), complete)

    def apply_breakdown(self):
        try: values = self.break_form.values()
        except (ValueError, CommunicationError) as error:
            messagebox.showerror("检查击穿参数", str(error), parent=self)
            return
        control, expected = self.driver.program, self.break_snapshot
        def complete(actual):
            self.break_snapshot = actual
            self.break_form.show(actual)
        self.run("应用并保存击穿参数", lambda: control.apply_breakdown(values, expected), complete)

    def start(self):
        reason = self.start_block_reason()
        if reason:
            self.status.set(reason)
            return
        test = self.test_snapshot
        mode = "普通方案" if self.normal_mode == 0 else "电压击穿"
        trigger_notice = "将切换为电脑 / 总线触发。\n" if test.get("TRGMODE") != 2 else ""
        execution = dict(TEST_FIELDS[2].choices).get(test.get("MEAMODE"), str(test.get("MEAMODE")))
        failure = dict(TEST_FIELDS[5].choices).get(test.get("AFTERFAIL"), str(test.get("AFTERFAIL")))
        description = (f"整套 {len(self.draft.steps)} 步方案" if self.normal_mode == 0 else
                       f"{self.break_snapshot['VOLTS']:g}～{self.break_snapshot['VOLTE']:g} V（可能损坏被测件）")
        if not messagebox.askokcancel("启动高压测试", f"启动{mode}：{description}\n执行方式：{execution}；失败处理：{failure}\n{trigger_notice}请确认整套方案、负载接线及互锁条件，人员远离测试端。", parent=self): return
        control, program, breakdown = self.driver.program, self.confirmed_program, self.break_snapshot
        def operation():
            actual_test = test
            if test.get("TRGMODE") != 2:
                requested = dict(test)
                requested["TRGMODE"] = 2
                actual_test = control.apply_group("SYST:MEA", TEST_FIELDS, requested, test)
            control.start(program, breakdown, actual_test)
            return actual_test
        def complete(actual):
            self.test_snapshot = actual
            self.test_form.show(actual)
            self.monitor_failed = False
            self.command_status.set("启动指令已发送，正在接收逐步骤结果；整体结束以仪器本体为准。")
            self.tabs.select(self.result_tab)
        self.run("启动高压测试", operation, complete)

    def listen(self):
        if (not self.free() or self.test_snapshot is None or self.test_snapshot.get("TRGMODE") not in (0, 1)
                or self.step_form.dirty or self.test_form.dirty): return
        if self.normal_mode == 0 and self.draft != self.confirmed_program: return
        if self.normal_mode == 1 and (self.break_snapshot is None or self.break_form.dirty): return
        if not messagebox.askokcancel("准备本体 / 外部触发", "将开启结果回传并切到仪器测试页。\n保留本体按键 / 外部触发方式，不发送软件启动命令。\n外部触发信号可能立即启动测试；请核对整套方案、接线、互锁及人员防护。", parent=self): return
        control, program, breakdown, test = self.driver.program, self.confirmed_program, self.break_snapshot, self.test_snapshot
        def complete(_):
            self.monitor_failed = False
            self.command_status.set("已准备本体 / 外部触发结果接收；结束后点停止，本体实际状态为准。")
            self.tabs.select(self.result_tab)
        self.run("准备本体 / 外部触发", lambda: control.start(program, breakdown, test, software_start=False), complete)

    def file_action(self, action):
        name = self.filename.get().strip()
        storage = "MMEM" if self.storage.get() == "内部存储" else "USB"
        labels = {"LOAD": "载入方案", "SAVE": "保存当前仪器方案", "DEL": "删除文件", "COPY": "复制到另一存储"}
        text = f"{labels[action]}：{self.storage.get()} / {name}\n"
        text += {"LOAD": "会替换仪器当前设置及电脑草稿，不启动测试。", "SAVE": "保存的是仪器当前方案；同名文件可能被覆盖。", "DEL": "将删除指定的仪器文件。", "COPY": "内部存储与仪器前面板 U 盘之间复制，同名文件可能被覆盖。"}[action]
        if not messagebox.askokcancel(labels[action], text, parent=self): return
        control = self.driver.program
        def operation():
            if action == "LOAD" and self.normal_mode == 0:
                control.backup(control.read_program())
            control.file_action(storage, action, name)
        def complete(_):
            self.file_hint.set(f"{labels[action]}已完成：{name}")
            if action == "LOAD":
                self.confirmed_program = None
                self.read_all()
        self.run(labels[action], operation, complete)

    def import_program(self):
        path = filedialog.askopenfilename(parent=self, title="导入 TH9110 方案草稿", filetypes=[("TH9110 方案", "*.json")])
        if not path: return
        try: program = Program.load(path)
        except (OSError, ValueError, CommunicationError) as error:
            messagebox.showerror("无法导入方案", str(error), parent=self)
            return
        self.push_undo()
        self.draft, self.selected = program, 0
        self.refresh_program()
        self.tabs.select(self.program_tab)
        self.status.set("JSON 已导入为电脑草稿；写入整套方案后才会修改仪器。")

    def export_program(self):
        if not self.commit_editor(): return
        path = filedialog.asksaveasfilename(parent=self, title="保存电脑方案", defaultextension=".json", initialfile="TH9110_方案.json", filetypes=[("TH9110 方案", "*.json")])
        if not path: return
        try:
            self.draft.validate().save(path)
            self.status.set(f"电脑方案已保存：{path}")
        except (OSError, ValueError, CommunicationError) as error: messagebox.showerror("无法保存方案", str(error), parent=self)

    def sample_os(self):
        if not messagebox.askokcancel("OSC 标准电容采样", "将使用仪器当前连接的被测件采样标准电容。请核对接线和仪器状态。", parent=self): return
        control, number, expected = self.driver.program, self.selected + 1, self.confirmed_program
        self.run("采样标准电容", lambda: control.sample_os(number, expected), self.written_program)

    def device_page(self, page):
        self.run("打开仪器文件页面", lambda: self.driver.program.prepare(page))

    def unlock(self):
        self.run("解除面板锁定", lambda: self.driver.write("SYST:ENV:KEYLOCK:UNLOCK"),
                 lambda _: self.status.set("面板解锁指令已发送，请在仪器上操作确认。"))

    def fill_clock(self):
        now = datetime.now()
        self.clock_date.set(now.date().isoformat())
        self.clock_time.set(now.strftime("%H:%M:%S"))

    def show_clock(self, values):
        day, moment = values
        self.clock_date.set(day.isoformat())
        self.clock_time.set(moment.isoformat())
        self.clock_hint.set(f"仪器时钟：{day.isoformat()} {moment.isoformat()}")

    def read_clock(self):
        self.run("读取仪器时钟", self.driver.program.clock, self.show_clock)

    def write_clock(self):
        try: values = date.fromisoformat(self.clock_date.get()), time.fromisoformat(self.clock_time.get())
        except ValueError:
            messagebox.showerror("日期时间格式", "日期请用 YYYY-MM-DD，时间请用 HH:MM:SS。", parent=self)
            return
        self.run("写入仪器时钟", lambda: self.driver.program.clock(values), self.show_clock)

    def clear_results(self):
        self.history.clear()
        self.results.delete(*self.results.get_children())

    def poll(self):
        if getattr(self.app, "closing", False): return
        if self.job and self.job[0].done():
            future, title, callback, pump = self.job
            self.job = None
            try:
                result = future.result()
                if callback: callback(result)
                if not pump and self.job is None:
                    self.status.set("部分内容读取未完成，已读取的设置可用，请查看页面提示和通信日志。" if title == "读取仪器方案与设置" and self.last_read_errors else f"{title}完成。")
            except ActionCancelled as error:
                self.invalidate_failed_section(title)
                self.status.set(str(error))
            except Exception as error:
                self.invalidate_failed_section(title)
                self.monitor_failed = True
                self.status.set(f"{title}失败：{error}")
                self.log(f"{title}失败：{error}")
                if self.driver and self.driver.program.last_backup:
                    self.backup_hint.set(f"原方案备份：{self.driver.program.last_backup}")
                messagebox.showerror(title, str(error), parent=self)
            self.next_receive = monotonic() + .15
            self.update_controls()
        if self.stop_future and self.stop_future.done():
            future, self.stop_future = self.stop_future, None
            try:
                future.result()
                self.monitor_failed = False
                self.command_status.set("停止指令已发送；请在本体确认输出和放电状态。")
            except Exception as error:
                self.command_status.set("停止未确认，请立即检查仪器本体。")
                self.log(f"停止失败：{error}")
                messagebox.showerror("停止未确认", str(error), parent=self)
            self.update_controls()
        if self.driver and self.driver.active and not self.monitor_failed and self.job is None and self.stop_future is None and monotonic() >= self.next_receive:
            self.run("接收测试结果", self.driver.receive, self.add_results, pump=True)
        self.after(60, self.poll)

    def invalidate_failed_section(self, title):
        if self.driver is None: return
        self.confirmed_program = self.driver.program.confirmed
        if getattr(self.driver.connection, "failed", False):
            self.confirmed_program = self.test_snapshot = self.env_snapshot = self.break_snapshot = None
        elif title in {"应用测试设置", "启动高压测试", "准备本体 / 外部触发"}:
            self.test_snapshot = None
        elif title == "应用界面与声音":
            self.env_snapshot = None
        elif title == "应用并保存击穿参数":
            self.break_snapshot = None

    def disconnect(self):
        driver = self.driver
        if driver is None or not self.free(): return
        def operation():
            try: driver.close()
            except Exception as error: return str(error)
        def complete(error):
            self.driver = None
            self.confirmed_program = self.test_snapshot = self.env_snapshot = self.break_snapshot = None
            self.identity.set("TH9110 安规测试仪 · 未连接")
            self.command_status.set("通信已断开，实际输出状态以仪器本体为准。" if not error else "连接已释放，停止未确认，请检查仪器本体。")
            if error: self.log(f"断开时停止未确认：{error}")
            self.program_hint.set("电脑草稿已保留；重新连接后读取仪器方案与设置。")
        self.run("断开安规仪连接", operation, complete)
