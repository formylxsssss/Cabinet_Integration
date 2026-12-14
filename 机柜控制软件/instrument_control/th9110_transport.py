"""TH9110 LF messages, result-stream routing, and RS232 character echoes."""

from collections import deque
from time import monotonic

from .visa_usb import CommunicationError, is_usb_instrument, resource_manager
from .resources import registry


USB_VISA = "USB DEVICE（VISA）"
USB_SERIAL = "USB 虚拟串口（无回送）"
RS232 = "USB 转 RS232（逐字符回送）"
INTERFACES = (USB_VISA, USB_SERIAL, RS232)


class THLineTransport:
    def __init__(self):
        self.failed = False
        self.buffer = bytearray()
        self.results = deque()

    def read_line(self, wait=.1):
        deadline = monotonic() + wait
        while monotonic() < deadline:
            byte = self.read_byte(min(.03, max(.001, deadline - monotonic())))
            if not byte:
                continue
            self.buffer.extend(byte)
            if len(self.buffer) > 65536:
                self.failed = True
                raise CommunicationError("TH9110 应答超长，请断开重连。")
            if byte == b"\n":
                try:
                    line = bytes(self.buffer).decode("ascii").strip()
                except UnicodeError as exc:
                    self.failed = True
                    raise CommunicationError("TH9110 返回非 ASCII 应答，请检查接口配置。") from exc
                self.buffer.clear()
                return line
        return None

    def write(self, command):
        if "\n" in command or "\r" in command:
            raise ValueError("TH9110 单条指令不可包含换行。")
        if self.failed and command != "*STOP":
            raise CommunicationError("TH9110 通信已失步，请断开后重新连接。")
        try:
            self.send((command + "\n").encode("ascii"), echo=not self.failed)
        except (OSError, ValueError) as exc:
            self.failed = True
            raise CommunicationError(f"TH9110 发送失败，执行状态未知。\n{exc}") from exc

    def query(self, command):
        self.write(command)
        deadline = monotonic() + 4
        while monotonic() < deadline:
            line = self.read_line(.1)
            if not line:
                continue
            if line.upper().startswith("STEP "):
                self.results.append(line)
                continue
            return line
        self.failed = True
        raise CommunicationError(f"TH9110 等待应答超时 {command}，请断开后重新连接。")

    def read_results(self):
        if self.failed:
            raise CommunicationError("TH9110 结果通信已失步，请断开后重新连接。")
        lines = list(self.results)
        self.results.clear()
        deadline = monotonic() + .12
        while monotonic() < deadline:
            line = self.read_line(min(.04, max(.001, deadline - monotonic())))
            if line:
                lines.append(line)
        return lines


class THSerial(THLineTransport):
    def __init__(self, address, baud=9600, parity="N", character_echo=True):
        import serial

        super().__init__()
        if baud not in (9600, 19200, 38400, 115200) or parity not in {"N", "O", "E"}:
            raise ValueError("TH9110 串口设置不支持。")
        self.character_echo = character_echo
        try:
            self.port = serial.Serial(address, baudrate=baud, bytesize=8, parity=parity, stopbits=1,
                                      timeout=.03, write_timeout=2, xonxoff=False, rtscts=False, dsrdtr=False)
            self.port.reset_input_buffer()
            registry.add(self)
        except (OSError, ValueError) as exc:
            if hasattr(self, "port"):
                self.port.close()
            hint = ("使用 USB 数据线时，请确认本体选择 USBCDC、软件选择 USB 虚拟串口，并重新扫描实际 COM 口。"
                    if not character_echo else "请核对 USB 转 RS232 的实际 COM 口和驱动。")
            raise CommunicationError(f"无法打开 TH9110 串口 {address}。\n{exc}\n{hint}") from exc

    def read_byte(self, wait):
        try:
            self.port.timeout = wait
            return self.port.read(1)
        except OSError as exc:
            self.failed = True
            raise CommunicationError(f"TH9110 串口中断，输出状态未知。\n{exc}") from exc

    def send(self, data, echo=True):
        if not self.character_echo or not echo:
            if self.port.write(data) != len(data):
                raise OSError("指令未完整发送。")
            return
        for value in data:
            wanted = bytes([value])
            if self.port.write(wanted) != 1:
                raise OSError("指令字符未完整发送。")
            deadline = monotonic() + 1
            while True:
                actual = self.read_byte(.03)
                if actual == wanted:
                    break
                if actual:
                    # An automatic result may precede an echo. Preserve the whole line.
                    self.buffer.extend(actual)
                    line = self.read_line(.5)
                    if line and line.upper().startswith("STEP "):
                        self.results.append(line)
                    else:
                        raise ValueError("串口逐字符回送不匹配，请核对接口类型及面板通信设置。")
                if monotonic() >= deadline:
                    raise ValueError("串口逐字符回送超时。未自动重发指令。")

    def close(self):
        try: self.port.close()
        finally: registry.remove(self)


class THVisa(THLineTransport):
    def __init__(self, address):
        super().__init__()
        if not is_usb_instrument(address):
            raise ValueError("请选择实际枚举到的 USB VISA 资源。")
        self.device = None
        self.usb_pending = deque()
        self.query_deadline = None
        try:
            from pyvisa.constants import AccessModes
            self.device = resource_manager().open_resource(address, access_mode=AccessModes.exclusive_lock, open_timeout=3000)
            self.device.write_termination = None
            self.device.read_termination = None
            self.device.timeout = 100
            registry.add(self)
        except Exception as exc:
            self.close()
            occupied = any(token in str(exc) for token in ("VI_ERROR_RSRC_LOCKED", "VI_ERROR_RSRC_BUSY"))
            hint = "\n仪器被其它窗口或程序占用，请关闭其它机柜控制和 VISA 工具后重试。" if occupied else ""
            raise CommunicationError(f"无法打开 TH9110 USB VISA 资源。\n{exc}{hint}") from exc

    def read_byte(self, wait):
        if self.usb_pending:
            return bytes([self.usb_pending.popleft()])
        try:
            # TH9110 Ver 1.43 rejects USBTMC one-byte transfer requests with
            # VI_ERROR_INP_PROT_VIOL. Receive a whole USB message, then let the
            # shared LF parser consume its bytes from our local queue.
            seconds = min(2, max(.001, self.query_deadline - monotonic())) if self.query_deadline else max(.001, wait)
            self.device.timeout = max(1, int(seconds * 1000))
            data = self.device.read_raw(size=64 * 1024)
            self.usb_pending.extend(data)
            return bytes([self.usb_pending.popleft()]) if self.usb_pending else b""
        except Exception as exc:
            if getattr(exc, "error_code", None) == -1073807339:
                return b""
            self.failed = True
            raise CommunicationError(f"TH9110 USB 读取失败，输出状态未知。\n{exc}") from exc

    def query(self, command):
        self.query_deadline = monotonic() + 4
        try:
            return super().query(command)
        finally:
            self.query_deadline = None

    def send(self, data, echo=True):
        try:
            self.device.timeout = 2000
            if self.device.write_raw(data) != len(data):
                raise ValueError("USB 指令未完整发送。")
        except Exception as exc:
            self.failed = True
            raise CommunicationError(f"TH9110 USB 发送失败，执行状态未知。\n{exc}") from exc

    def close(self):
        if self.device is not None:
            try: self.device.close()
            finally:
                self.device = None
                self.usb_pending.clear()
                registry.remove(self)
