"""Instrument-resident DP711 memory and system controls."""

import tkinter as tk
from tkinter import messagebox, ttk

from .dp711 import PowerSystemSettings


class PowerExtras:
    def __init__(self, pane, notebook):
        self.pane = pane
        self.slots = {}
        self.system_known = False
        memory = ttk.Frame(notebook, padding=14)
        system = ttk.Frame(notebook, padding=14)
        notebook.add(memory, text="Memory 存储")
        notebook.add(system, text="系统设置")
        self.memory_page = memory
        self.system_page = system
        self.selection_text = tk.StringVar(value="选择存储位，刷新后可操作。")
        self.system_text = tk.StringVar(value="尚未读取系统设置。")
        self.power_on = tk.StringVar(value="恢复默认设置")
        self.beeper = tk.BooleanVar(value=False)
        self.saver = tk.BooleanVar(value=False)
        self.brightness = tk.StringVar(value="50")

        top = ttk.Frame(memory)
        top.pack(fill="x", pady=(0, 10))
        self.refresh_button = ttk.Button(top, text="刷新存储列表", command=self.refresh_memory)
        self.refresh_button.pack(side="left")
        ttk.Label(top, text="管理电源内部文件，与面板 Memory 共用存储位。", style="Muted.TLabel").pack(side="left", padx=12)
        table = ttk.Frame(memory)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("slot", "type", "saved", "locked"), show="headings", height=10,
                                 selectmode="browse")
        for name, title, width in (("slot", "存储位置", 150), ("type", "保存内容", 240),
                                   ("saved", "文件状态", 160), ("locked", "覆盖保护", 150)):
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, anchor="w")
        self.tree.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.update_controls())
        actions = ttk.Frame(memory)
        actions.pack(fill="x", pady=12)
        self.store_button = ttk.Button(actions, text="保存当前仪器设置", command=self.store)
        self.load_button = ttk.Button(actions, text="调用选中文件…", command=self.load)
        self.lock_button = ttk.Button(actions, text="锁定文件", command=self.lock)
        self.delete_button = ttk.Button(actions, text="删除文件…", command=self.delete)
        for button in (self.store_button, self.load_button, self.lock_button, self.delete_button):
            button.pack(side="left", padx=(0, 10))
        ttk.Label(memory, textvariable=self.selection_text, style="State.TLabel").pack(anchor="w")
        ttk.Label(memory, text="State 保存仪器当前状态；Timer 保存定时参数，需要 DP7-TIMER 选件。\n"
                  "保存前请先应用待写入的参数；文件在仪器内部保存，断电后保留。锁定后仍可调用，但不能覆盖或删除。\n"
                  "程控保存使用仪器默认文件名；手册未提供文件名、文件内容及重命名查询，本表只显示有效性和锁定状态。\n"
                  "调用状态文件可能恢复输出开关；软件会在调用前后关闭输出，但不能保证调用过程中没有短暂输出。",
                  style="Muted.TLabel", wraplength=950).pack(anchor="w", pady=(12, 0))

        ttk.Label(system, text="仪器系统设置", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 16))
        ttk.Label(system, text="下次开机时").grid(row=1, column=0, sticky="w", padx=(0, 20), pady=10)
        self.power_selector = ttk.Combobox(system, textvariable=self.power_on, state="readonly", width=27,
                                          values=("恢复默认设置", "恢复上次关机前状态"))
        self.power_selector.grid(row=1, column=1, sticky="w")
        self.beeper_check = ttk.Checkbutton(system, text="启用蜂鸣器", variable=self.beeper)
        self.beeper_check.grid(row=2, column=1, sticky="w", pady=10)
        self.saver_check = ttk.Checkbutton(system, text="启用屏幕保护", variable=self.saver)
        self.saver_check.grid(row=3, column=1, sticky="w", pady=10)
        ttk.Label(system, text="屏幕亮度（%）").grid(row=4, column=0, sticky="w", padx=(0, 20), pady=10)
        self.brightness_input = ttk.Spinbox(system, from_=1, to=100, increment=1, width=12, textvariable=self.brightness)
        self.brightness_input.grid(row=4, column=1, sticky="w")
        row = ttk.Frame(system)
        row.grid(row=5, column=0, columnspan=3, sticky="w", pady=18)
        self.system_read_button = ttk.Button(row, text="读取系统设置", command=self.refresh_system)
        self.system_apply_button = ttk.Button(row, text="应用系统设置", command=self.apply_system)
        self.local_button = ttk.Button(row, text="切回面板并断开", command=pane.disconnect)
        for button in (self.system_read_button, self.system_apply_button, self.local_button):
            button.pack(side="left", padx=(0, 10))
        ttk.Label(system, textvariable=self.system_text, style="State.TLabel", wraplength=900).grid(
            row=6, column=0, columnspan=3, sticky="w")
        ttk.Label(system, text="开机恢复方式在下次开机时生效。恢复上次状态可能包含输出开关，请结合设备接线选择。\n"
                  "应用本页设置不改变当前电压、电流及输出开关。切回面板并断开会释放串口，硬件输出保持原状态。",
                  style="Muted.TLabel", wraplength=950).grid(row=7, column=0, columnspan=3, sticky="w", pady=16)
        self.reset()

    @staticmethod
    def key(kind, position):
        return f"{kind}-{position}"

    def reset(self):
        self.slots.clear()
        self.system_known = False
        self.system_text.set("尚未读取系统设置。")
        for item in self.tree.get_children():
            self.tree.delete(item)
        for kind, count in (("RSF", 10), ("RTF", 2)):
            for position in range(1, count + 1):
                self.tree.insert("", "end", iid=self.key(kind, position), values=(
                    f"{'State' if kind == 'RSF' else 'Timer'}{position}",
                    "仪器状态" if kind == "RSF" else "定时参数（需选件）", "未读取", "—"))
        self.tree.selection_set("RSF-1")
        self.update_controls()

    def selected(self):
        selection = self.tree.selection()
        return self.slots.get(selection[0]) if selection else None

    def show_slot(self, slot):
        self.slots[self.key(slot.file_type, slot.position)] = slot
        self.tree.item(self.key(slot.file_type, slot.position), values=(slot.name,
                       "仪器状态" if slot.file_type == "RSF" else "定时参数",
                       "已有文件" if slot.valid else "空", "已锁定" if slot.locked else "未锁定" if slot.valid else "—"))

    def update_controls(self):
        ready = self.pane.driver is not None and not self.pane.busy
        slot = self.selected()
        known = ready and slot is not None
        writable = known and not slot.locked
        idle = ready and self.pane.state is not None and not self.pane.state.timer_on
        for button in (self.refresh_button, self.system_read_button, self.local_button):
            button.configure(state="normal" if ready else "disabled")
        for button, enabled in ((self.store_button, writable and idle),
                                (self.load_button, known and slot.valid and idle),
                                (self.lock_button, known and slot.valid),
                                (self.delete_button, writable and slot.valid),
                                (self.system_apply_button, ready and self.system_known)):
            button.configure(state="normal" if enabled else "disabled")
        self.lock_button.configure(text="解锁文件" if slot and slot.locked else "锁定文件")
        if slot:
            self.selection_text.set(f"已选 {slot.name} · " + ("已有文件" if slot.valid else "空存储位")
                                    + (" · 已锁定" if slot.locked else ""))
        else:
            self.selection_text.set("请刷新存储列表，再选择要操作的存储位。")
        for widget in (self.beeper_check, self.saver_check, self.brightness_input):
            widget.configure(state="normal" if ready and self.system_known else "disabled")
        self.power_selector.configure(state="readonly" if ready and self.system_known else "disabled")

    def refresh_memory(self):
        def complete(slots):
            self.slots.clear()
            for slot in slots:
                self.show_slot(slot)
            if not self.pane.driver.has_timer:
                for position in (1, 2):
                    self.tree.set(self.key("RTF", position), "saved", "未安装定时选件")
        self.pane.run("刷新存储列表", self.pane.driver.read_memory, complete)

    def store(self):
        slot = self.selected()
        if slot is None:
            return
        if self.pane.dirty:
            messagebox.showinfo("先应用参数", "输入框中有尚未应用的修改。请先应用参数，或载入仪器回读放弃修改，再保存。", parent=self.pane)
            return
        text = f"将电源当前实际{'状态' if slot.file_type == 'RSF' else '定时参数'}保存到 {slot.name}。"
        if slot.valid:
            text += "\n该位置已有文件，将覆盖原文件。"
        if not messagebox.askokcancel("保存到仪器", text, parent=self.pane):
            return

        def operation():
            saved = self.pane.driver.store_memory(slot)
            return saved, self.pane.driver.read()

        def complete(result):
            saved, state = result
            self.show_slot(saved)
            self.pane.show_state(state)
        self.pane.run(f"保存 {slot.name}", operation, complete)

    def load(self):
        slot = self.selected()
        if slot is None:
            return
        text = f"调用 {slot.name}，替换仪器当前{'状态' if slot.file_type == 'RSF' else '定时参数'}及界面待写入值。\n"
        if slot.file_type == "RSF":
            text += "存储状态可能包含开启输出。软件会在调用前后关闭输出，但调用瞬间仍可能有输出，请先确认负载允许。\n"
        text += "完成后重新回读，保持输出关闭。"
        if not messagebox.askokcancel("调用仪器内部文件", text, parent=self.pane):
            return
        self.pane.auto_read.set(False)

        def complete(state):
            self.pane.dirty = False
            self.pane.show_state(state)
            self.system_known = False
            self.system_text.set("调用文件后请重新读取系统设置。")
        self.pane.run(f"调用 {slot.name}", lambda: self.pane.driver.load_memory(slot), complete)

    def lock(self):
        slot = self.selected()
        if slot:
            self.pane.run(f"{'解锁' if slot.locked else '锁定'} {slot.name}",
                          lambda: self.pane.driver.lock_memory(slot, not slot.locked), self.show_slot)

    def delete(self):
        slot = self.selected()
        if slot and messagebox.askokcancel("删除仪器内部文件", f"删除 {slot.name} 中的文件？删除后无法恢复。", parent=self.pane):
            self.pane.run(f"删除 {slot.name}", lambda: self.pane.driver.delete_memory(slot), self.show_slot)

    def show_system(self, settings):
        self.system_known = True
        self.power_on.set("恢复默认设置" if settings.power_on == "DEFAULT" else "恢复上次关机前状态")
        self.beeper.set(settings.beeper)
        self.saver.set(settings.saver)
        self.brightness.set(str(settings.brightness))
        self.system_text.set(f"仪器回读 · 开机：{self.power_on.get()} · 蜂鸣器：{'开' if settings.beeper else '关'}"
                             f" · 屏保：{'开' if settings.saver else '关'} · 亮度：{settings.brightness}%")

    def refresh_system(self):
        self.pane.run("读取系统设置", self.pane.driver.read_system, self.show_system)

    def apply_system(self):
        try:
            settings = PowerSystemSettings("DEFAULT" if self.power_on.get() == "恢复默认设置" else "LAST",
                                           self.beeper.get(), self.saver.get(), int(self.brightness.get()))
            settings.validate()
        except ValueError as exc:
            messagebox.showerror("检查系统设置", str(exc), parent=self.pane)
            return
        if settings.power_on == "LAST" and not messagebox.askokcancel(
                "下次开机恢复上次状态", "下次开机将恢复上次状态，可能同时恢复输出开关。确认使用此开机方式？", parent=self.pane):
            return
        self.pane.run("应用系统设置", lambda: self.pane.driver.apply_system(settings), self.show_system)
