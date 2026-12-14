"""Shared device connection page for the cabinet application."""

import tkinter as tk
from tkinter import filedialog, ttk
from pathlib import Path

from .visa_usb import list_usb, usb_identity
from .ata_l2b import usb_serial_ports
from .theme import BACKGROUND
from .serial_discovery import discover_serial
from .serial_scpi import PARITIES
from .th9110_transport import RS232, USB_SERIAL


class ConnectionsPane(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=20)
        self.app = app
        self.cards = []
        self.available_usb = []
        self.available_serial = []
        self.identifying = False
        self.columnconfigure(0, weight=1)
        title = ttk.Frame(self)
        title.grid(row=0, column=0, sticky="ew", pady=(0, 18))
        ttk.Label(title, text="设备连接", style="Section.TLabel").pack(side="left")
        self.scan_button = ttk.Button(title, text="扫描 USB 设备", command=self.scan)
        self.scan_button.pack(side="right")
        self.identify_button = ttk.Button(title, text="识别 USB 串口", command=self.identify_serial)
        self.identify_button.pack(side="right", padx=(8, 0))
        self.connect_all_button = ttk.Button(title, text="连接已发现设备", command=self.connect_all,
                                              style="Primary.TButton")
        self.connect_all_button.pack(side="right", padx=8)
        ttk.Label(self, text="先扫描，再用“识别 USB 串口”查询并匹配电源/安规仪；功放需人工选择。识别不自动连接或开启输出。",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 10))
        self.rowconfigure(2, weight=1)
        viewport = ttk.Frame(self)
        viewport.grid(row=2, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(viewport, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        canvas = self.canvas = tk.Canvas(viewport, highlightthickness=0, background=BACKGROUND, yscrollcommand=scrollbar.set)
        canvas.pack(fill="both", expand=True)
        scrollbar.configure(command=canvas.yview)
        self.card_content = ttk.Frame(canvas)
        self.card_content.columnconfigure((0, 1), weight=1, uniform="connection-card")
        window = canvas.create_window(0, 0, window=self.card_content, anchor="nw")
        self.card_content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))

        def wheel(event):
            if app.notebook.select() == str(self) and event.widget.winfo_class() != "TCombobox":
                step = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120)
                canvas.yview_scroll(step, "units")

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            app.root.bind(event, wheel, add="+")
        self.add_card(0, app, "信号发生器", "DG4202", 0x0641, app.generator_page, True)
        self.add_card(1, app.scope, "示波器", "DHO4204", 0x0610, app.scope, False)
        self.add_card(2, app.amplifier, "功率放大器", "ATA-L2B · RS232", None, app.amplifier, False)
        self.add_card(3, app.power, "可调直流电源", "DP711", None, app.power, False)
        self.add_card(4, app.safety, "安规测试仪", "TH9110", "TH9110", app.safety, False)
        guide = ttk.LabelFrame(self.card_content, text="连接与操作", padding=18)
        guide.grid(row=2, column=1, sticky="nsew", padx=(8, 0), pady=8)
        ttk.Label(guide, text="01  扫描并选择设备\n02  连接后进入对应操作页\n03  应用参数，查看仪器回读\n04  按设备操作条件启用输出", justify="left", style="Readback.TLabel").pack(anchor="w")
        ttk.Label(guide, text="USB DEVICE 用于连接电脑；USB 转 RS232 设备需分别选择自己的串口。", wraplength=390, style="Muted.TLabel").pack(anchor="w", pady=(15, 12))
        ttk.Button(guide, text="环境检查", command=self.show_environment).pack(anchor="w")
        self.refresh()

    def add_card(self, row, device, name, model, product, page, generator):
        card = ttk.LabelFrame(self.card_content, text=f"{name}  ·  {model}", padding=12)
        card.grid(row=row // 2, column=row % 2, sticky="nsew", padx=(0, 8) if row % 2 == 0 else (8, 0), pady=8)
        card.columnconfigure(0, weight=1)
        identity = ttk.Label(card, textvariable=device.identity, style="State.TLabel", wraplength=410)
        identity.grid(row=0, column=0, columnspan=2, sticky="w")
        actions = ttk.Frame(card)
        enter = ttk.Button(actions, text="进入操作 →", command=lambda: self.app.notebook.select(page))
        address = ttk.Combobox(card, textvariable=device.address, state="readonly", width=24)
        address.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        connect = ttk.Button(actions, text="连接", command=device.connect)
        disconnect = ttk.Button(actions, text="断开", command=device.disconnect)
        simulate = ttk.Button(actions, text="模拟设备",
                              command=(lambda: device.connect(simulation=True)) if generator else
                              (lambda: device.connect(simulate=True)))
        for button in (connect, disconnect, simulate):
            button.pack(side="left", padx=(0, 5))
        enter.pack(side="right")
        detail_row = 2
        if hasattr(device, "transport_kind"):
            interfaces = ttk.Frame(card)
            interfaces.grid(row=detail_row, column=0, columnspan=2, sticky="w", pady=(8, 0))
            ttk.Label(interfaces, text="连接路径").pack(side="left")
            device.transport_selector = ttk.Combobox(interfaces, textvariable=device.transport_kind,
                                                     values=device.interface_choices, state="readonly", width=26)
            device.transport_selector.pack(side="left", padx=8)
            device.transport_kind.trace_add("write", lambda *_, controller=device: self.interface_changed(controller))
            detail_row += 1
        if product is None or hasattr(device, "transport_kind"):
            if hasattr(device, "baud"):
                parameters = ttk.Frame(card)
                parameters.grid(row=detail_row, column=0, columnspan=2, sticky="w", pady=(8, 0))
                ttk.Label(parameters, text="波特率").pack(side="left")
                device.baud_selector = ttk.Combobox(parameters, textvariable=device.baud, values=device.baud_choices,
                                                   state="readonly", width=8)
                device.baud_selector.pack(side="left", padx=(6, 14))
                ttk.Label(parameters, text="校验").pack(side="left")
                device.parity_selector = ttk.Combobox(parameters, textvariable=device.parity, values=device.parity_choices,
                                                     state="readonly", width=8)
                device.parity_selector.pack(side="left", padx=6)
                detail_row += 1
            ttk.Label(card, text=getattr(device, "connection_hint", "USB 转 RS232 · 115200 / 8N1 · 请手动选择功放对应串口"),
                      style="Muted.TLabel", wraplength=410).grid(row=detail_row, column=0, columnspan=2, sticky="w", pady=(8, 0))
            detail_row += 1
        ttk.Label(card, textvariable=device.status, style="Muted.TLabel", wraplength=410).grid(
            row=detail_row, column=0, columnspan=2, sticky="w", pady=(8, 0))
        actions.grid(row=detail_row + 1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        def resize_card(event):
            for child in card.winfo_children():
                if isinstance(child, ttk.Label):
                    child.configure(wraplength=max(240, event.width - 30))
        card.bind("<Configure>", resize_card)
        # Existing driver controllers own connection state and button availability.
        device.connect_button = connect
        device.disconnect_button = disconnect
        device.demo_button = simulate
        if generator:
            device.device_list = address
        else:
            device.resources = address
        self.cards.append((device, product, address, enter))

    def show_environment(self):
        from .diagnostics import environment_text
        report = environment_text()
        window = tk.Toplevel(self)
        window.title("机柜控制 · 环境检查")
        window.geometry("760x540")
        window.transient(self.app.root)
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="运行环境与 USB 依赖", style="Section.TLabel").pack(anchor="w", pady=(0, 10))
        view = tk.Text(body, wrap="word", relief="flat", background="#f8faff", foreground="#294c77", padx=12, pady=10)
        view.insert("1.0", report)
        view.configure(state="disabled")
        view.pack(fill="both", expand=True)
        def save():
            path = filedialog.asksaveasfilename(parent=window, defaultextension=".json", initialfile="机柜控制-环境检查.json")
            if path:
                Path(path).write_text(report, encoding="utf-8")
        ttk.Button(body, text="导出报告", command=save).pack(side="left", pady=(10, 0))
        ttk.Button(body, text="关闭", command=window.destroy).pack(side="right", pady=(10, 0))

    def refresh(self):
        any_busy = any(device.busy for device, _, _, _ in self.cards)
        self.scan_button.configure(state="disabled" if any_busy or self.identifying else "normal")
        self.identify_button.configure(state="disabled" if any_busy or self.identifying else "normal")
        found = False
        for device, _, address, enter in self.cards:
            enter.configure(state="normal" if device.driver else "disabled")
            found |= bool(device.address.get()) and not device.driver
        self.connect_all_button.configure(state="normal" if found and not any_busy and not self.identifying else "disabled")
        if self.identifying:
            for device, _, selector, _ in self.cards:
                for button in (device.connect_button, device.demo_button):
                    button.configure(state="disabled")
                selector.configure(state="disabled")
                for name in ("baud_selector", "parity_selector", "transport_selector"):
                    if hasattr(device, name): getattr(device, name).configure(state="disabled")

    def identify_serial(self):
        if self.identifying or any(device.busy for device, _, _, _ in self.cards):
            return
        power, safety, amp = self.app.power, self.app.safety, self.app.amplifier
        profiles = [(int(device.baud.get()), PARITIES[device.parity.get()]) for device in (power, safety) if not device.driver]
        excluded = [device.address.get() for device, product, _, _ in self.cards
                    if (product is None or getattr(device, "uses_serial", False)) and (device.driver is not None or device is amp) and device.address.get()]
        if not profiles:
            self.app.status.set("电源和安规仪均已连接，无需串口识别。")
            return
        self.identifying = True
        self.app.run("查询 USB 串口型号", lambda: discover_serial(usb_serial_ports(), profiles, excluded), self.show_serial_identities)
        future = self.app.job[0]
        def finish():
            if self.app.closing: return
            if not future.done() or self.app.busy:
                self.after(60, finish)
                return
            self.identifying = False
            self.app.update_buttons()
            for pane in (self.app.scope, amp, power, safety): pane.update_controls()
            self.refresh()
        self.after(60, finish)

    def show_serial_identities(self, results):
        ports = [item.port for item in results]
        self.available_serial = ports
        for device, product, selector, _ in self.cards:
            if device.driver:
                continue
            if product is None or getattr(device, "uses_serial", False):
                selector.configure(values=ports)
        for kind, device in (("power", self.app.power), ("safety", self.app.safety)):
            if device.driver:
                continue
            matches = [item for item in results if item.kind == kind]
            if len(matches) == 1:
                item = matches[0]
                if kind == "safety":
                    device.transport_kind.set(RS232 if item.character_echo else USB_SERIAL)
                    device.resources.configure(values=ports)
                device.baud.set(str(item.baud))
                device.parity.set(next(name for name, code in PARITIES.items() if code == item.parity))
                device.address.set(item.port)
                device.status.set(f"型号查询识别：{item.model} · {item.port} · {item.baud} / 8{item.parity}1；请点击连接。")
            elif len(matches) > 1:
                device.address.set("")
                device.status.set("发现多个同类设备，请手动选择：" + "、".join(item.port for item in matches))
            else:
                device.status.set("未识别到此设备；请检查面板波特率/校验、连接线及串口占用，也可手动选择。")
        for item in results:
            self.app.log(f"[串口识别] {item.port} · {item.model or '未识别'} · {item.note}")
        found = sum(bool(item.kind) for item in results)
        self.app.status.set(f"串口识别完成：{found} 个型号匹配；未自动连接。功放无型号查询，需人工选择。")

    def scan(self):
        def operation():
            errors = []
            try:
                addresses = list_usb()
            except Exception as exc:
                addresses = []
                errors.append(f"USB VISA 扫描失败：{exc}")
            try:
                ports = usb_serial_ports()
            except Exception as exc:
                ports = []
                errors.append(f"USB 串口扫描失败：{exc}")
            return addresses, ports, errors

        def complete(result):
            addresses, ports, errors = result
            self.available_usb, self.available_serial = addresses, ports
            found_addresses = set()
            for device, product, selector, _ in self.cards:
                if device.driver:
                    continue
                matched = device.available_resources(addresses, ports) if hasattr(device, "available_resources") else ports if product is None else [
                    address for address in addresses
                    if usb_identity(address) == (0x1AB1, product)]
                previous = device.address.get()
                selector.configure(values=matched)
                selected = previous if previous in matched else matched[0] if matched and isinstance(product, int) else ""
                device.address.set(selected)
                if hasattr(device, "transport_kind"):
                    device.status.set("请手动选择安规仪实际接口，连接前会核对 TH9110 型号。" if matched else
                                      "此路径未发现资源，请核对 USB 驱动或切换到实际串口路径。")
                elif product is None:
                    device.status.set("请手动选择此设备对应的 USB 转 RS232 串口。" if matched else "当前未发现 USB 串口，请检查连接并重新扫描。")
                else:
                    device.status.set("已发现设备，可以连接。" if matched else "未发现设备，请检查电源、USB 数据线和驱动。")
                found_addresses.update(matched)
            self.app.status.set(f"扫描完成，发现 {len(found_addresses)} 个可选设备或串口。")
            for error in errors:
                self.app.log(error)
            if errors:
                self.app.status.set("部分接口扫描失败，请查看通信日志。")
            self.refresh()

        self.app.run("扫描 USB 设备", operation, complete)

    def connect_all(self):
        serial_targets = {}
        for device, product, _, _ in self.cards:
            if (product is None or getattr(device, "uses_serial", False)) and device.address.get() and not device.driver:
                serial_targets.setdefault(device.address.get(), []).append(device)
        conflicts = {address for address, devices in serial_targets.items() if len(devices) > 1}
        for device, _, _, _ in self.cards:
            if not device.driver and device.address.get() and not device.busy:
                if device.address.get() in conflicts:
                    device.status.set("多个设备选择了同一串口，请分别选择各自的 USB 转 RS232 串口。")
                else:
                    device.connect()

    def validate_serial_port(self, device, address):
        if not address:
            raise ValueError("请在设备连接页选择此设备对应的 USB 转 RS232 串口。")
        for other, product, _, _ in self.cards:
            if ((product is None or getattr(other, "uses_serial", False)) and other is not device and not other.simulation and other.address.get() == address
                    and (other.driver is not None or other.busy)):
                raise ValueError(f"串口 {address} 正由其他设备使用，请选择正确串口。")

    def interface_changed(self, device):
        if device.driver or device.busy:
            return
        device.address.set("")
        matched = device.available_resources(self.available_usb, self.available_serial)
        device.resources.configure(values=matched)
        device.status.set("连接路径已更换，请选择对应资源；波特率仅用于串口路径。")
        device.update_controls()
