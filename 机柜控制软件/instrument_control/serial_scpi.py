"""Line-oriented SCPI over USB-to-RS232; DP700 uses LF, 8 data bits, 1 stop bit."""

from time import monotonic, sleep

from .visa_usb import CommunicationError
from .resources import registry


BAUD_RATES = (7200, 9600, 14400, 19200, 38400, 57600, 115200)
PARITIES = {"无校验": "N", "奇校验": "O", "偶校验": "E"}


class SerialSCPI:
    def __init__(self, address, baud=9600, parity="N"):
        import serial

        self.failed = False
        if baud not in BAUD_RATES or parity not in PARITIES.values():
            raise ValueError("串口波特率或校验设置不支持。")
        try:
            self.port = serial.Serial(address, baudrate=baud, bytesize=8, parity=parity, stopbits=1,
                                      timeout=.1, write_timeout=2, xonxoff=False, rtscts=False, dsrdtr=False)
            self.port.reset_input_buffer()
            registry.add(self)
        except (OSError, ValueError) as exc:
            if hasattr(self, "port"):
                self.port.close()
            raise CommunicationError(f"无法打开 DP711 的 USB 转 RS232 串口 {address}。\n{exc}") from exc

    def write(self, command):
        if self.failed:
            raise CommunicationError("串口会话已失步，请断开后重新连接 DP711。")
        if "\n" in command or "\r" in command:
            raise ValueError("单条指令不可含换行符。")
        data = (command + "\n").encode("ascii")
        previous = getattr(self, "last_sent", None)
        if previous is not None:
            # DP711 firmware can drop commands when multiple LF-terminated
            # messages arrive in the same short UART receive burst.
            sleep(max(0, .1 - (monotonic() - previous)))
        try:
            if self.port.write(data) != len(data):
                raise OSError("串口指令未完整发送，结果未知。")
            self.last_sent = monotonic()
        except OSError as exc:
            self.failed = True
            raise CommunicationError(f"DP711 串口发送失败，执行结果未知。\n{exc}") from exc

    def query(self, command):
        self.write(command)
        received = bytearray()
        deadline = monotonic() + 3
        try:
            while monotonic() < deadline:
                received.extend(self.port.read_until(b"\n", size=4096 - len(received)))
                if received.endswith(b"\n"):
                    reply = bytes(received).decode("ascii").strip()
                    if not reply:
                        raise ValueError("收到空串口应答。")
                    return reply
                if len(received) >= 4096:
                    raise ValueError("串口应答超过预期长度。")
            raise ValueError("等待完整换行应答超时。")
        except (OSError, ValueError, UnicodeError) as exc:
            self.failed = True
            raise CommunicationError(f"DP711 串口读取失败，请断开后重新连接。\n{exc}") from exc

    def close(self):
        try: self.port.close()
        finally: registry.remove(self)
