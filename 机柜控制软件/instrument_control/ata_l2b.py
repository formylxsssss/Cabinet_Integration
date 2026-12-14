"""ATA-L2B control protocol from user manual V1.4, section 6."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from time import monotonic

from .visa_usb import CommunicationError


REPLIES = (b"SET DONE!", b"OVER RANGE ERROR!", b"SET ERROR!")
MODES = {"连续": 0, "脉冲": 16}
BANDS = {"低频 40 Hz～20 kHz": 0, "高频 10～150 kHz": 8}
VOLTAGES = (106, 150, 212, 300)
LOADS = {"连续": (43, 87, 173, 346), "脉冲": (17.3, 34.6, 69, 139)}
CURRENTS = {"连续": (2.47, 1.72, 1.23, .87), "脉冲": (6.13, 4.34, 3.07, 2.16)}


class RejectedCommand(CommunicationError):
    pass


def gain_code(value):
    try:
        decimal = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("输出幅度请输入 0～100%，步进 0.1%。") from exc
    if not decimal.is_finite() or not 0 <= decimal <= 100 or decimal * 10 != (decimal * 10).to_integral_value():
        raise ValueError("输出幅度请输入 0～100%，步进 0.1%。")
    return f"{int(decimal * 10):04d}"


@dataclass(frozen=True)
class AmplifierSettings:
    mode: str
    band: str
    voltage: int
    gain: str

    def command(self):
        if self.mode not in MODES or self.band not in BANDS or self.voltage not in VOLTAGES:
            raise ValueError("请选择有效的模式、频段和输出档位。")
        index = VOLTAGES.index(self.voltage) + 1 + MODES[self.mode] + BANDS[self.band]
        return f"ATA,IMP,{index:02d},GAIN,{gain_code(self.gain)};"


def same_settings(actual, expected, include_gain=True):
    return (actual is not None and expected is not None
            and (actual.mode, actual.band, actual.voltage) == (expected.mode, expected.band, expected.voltage)
            and (not include_gain or gain_code(actual.gain) == gain_code(expected.gain)))


def usb_serial_ports():
    from serial.tools import list_ports

    return sorted(port.device for port in list_ports.comports()
                  if port.vid is not None or "USB" in port.hwid.upper())


class SerialTransport:
    def __init__(self, port, log=lambda _: None):
        import serial

        self.log = log
        self.failed = False
        self.last_reply = ""
        try:
            self.port = serial.Serial(port, baudrate=115200, bytesize=8, parity="N", stopbits=1,
                                      timeout=.05, write_timeout=2, xonxoff=False, rtscts=False, dsrdtr=False)
            from .resources import registry
            registry.add(self)
        except (serial.SerialException, ValueError) as exc:
            raise CommunicationError(f"无法打开 USB 转 RS232 串口 {port}。\n{exc}") from exc

    def transact(self, command):
        if self.failed:
            raise CommunicationError("功放串口会话未同步，请断开后重新连接。")
        if "\r" in command or "\n" in command:
            raise ValueError("单条功放指令不可含换行符。")
        data = (command + "\r\n").encode("ascii")
        try:
            # Finish any late diagnostics from the previous command before
            # sending another one. A reset would silently discard the evidence.
            stale = bytearray()
            quiet_since = monotonic()
            drain_deadline = quiet_since + .6
            while monotonic() < drain_deadline:
                chunk = self.port.read(max(1, min(self.port.in_waiting, 1024)))
                if chunk:
                    stale.extend(chunk)
                    quiet_since = monotonic()
                elif monotonic() - quiet_since >= .1:
                    break
            else:
                raise CommunicationError("发送前功放仍持续返回数据，未发送新指令，请断开后重连。")
            if stale:
                self.log(f"串口发送前历史数据：{bytes(stale)!r}")
            if self.port.write(data) != len(data):
                raise CommunicationError("串口指令未完整发送，执行结果未知。")
            received = bytearray()
            # Changing a range configures EMU/PRCU modules. The physical unit
            # prints Please Wait and needs several seconds on a cold setup.
            deadline = monotonic() + (30 if command.startswith("ATA,IMP,") else 3)
            last_received = monotonic()
            while monotonic() < deadline:
                chunk = self.port.read(max(1, min(self.port.in_waiting, 1024)))
                if chunk:
                    received.extend(chunk)
                    last_received = monotonic()
                found = [bytes(line.strip()) for line in received.splitlines() if line.strip() in REPLIES]
                # Real ATA-L2B firmware echoes commands, prints diagnostic lines,
                # and can repeat SET ERROR! for a single rejected operation.
                # Collect the whole burst; never treat an early success as final.
                if found and not chunk and monotonic() - last_received >= .15:
                    self.last_reply = bytes(received).decode("ascii", errors="replace")
                    self.log(f"串口原始应答：{bytes(received)!r}")
                    if len(set(found)) != 1:
                        raise CommunicationError("同一指令收到相互矛盾的功放应答，执行结果未知。\n" + self.last_reply)
                    if len(found) > 1:
                        self.log(f"同一条指令重复返回 {len(found)} 次 {found[0].decode('ascii')}，按同一结果处理。")
                    return found[0].decode("ascii")
                if len(received) > 4096:
                    raise CommunicationError("串口应答过长，请检查串口号和通信设置。")
            text = bytes(received).decode("ascii", errors="replace")
            self.last_reply = text
            self.log(f"串口原始应答（未完成）：{bytes(received)!r}")
            raise CommunicationError(f"等待功放应答超时，执行结果未知。\n收到：{text or '无应答'}")
        except CommunicationError:
            self.failed = True
            raise
        except OSError as exc:
            self.failed = True
            raise CommunicationError(f"串口通信中断，执行结果未知。\n{exc}") from exc

    def close(self):
        from .resources import registry
        try: self.port.close()
        finally: registry.remove(self)

    def reopen(self):
        address, log = self.port.port, self.log
        self.close()
        self.__init__(address, log)


class AmplifierSimulator:
    def __init__(self):
        self.remote = False
        self.commands = []
        self.output = False
        self.settings = None
        self.last_reply = ""

    def transact(self, command):
        self.commands.append(command)
        self.last_reply = ""
        if command in {"USARTON", "USARTOFF"}:
            self.remote = command == "USARTON"
            return "SET DONE!"
        if not self.remote:
            return "SET ERROR!"
        if command in {"ATA,OUTPUT,ON;", "ATA,OUTPUT,OFF;"}:
            enabled = command == "ATA,OUTPUT,ON;"
            if enabled == self.output or (enabled and self.settings is None):
                self.last_reply = "SET ERROR!\r\nThis status is not supported!\r\nSET ERROR!\r\n"
                return "SET ERROR!"
            self.output = enabled
            return "SET DONE!"
        match = re.fullmatch(r"ATA,(?:IMP,(\d{2}),)?GAIN,(\d{4});", command)
        if not match:
            return "SET ERROR!"
        if int(match[2]) > 1000:
            return "OVER RANGE ERROR!"
        if match[1] and int(match[1]) not in {1, 2, 3, 4, 9, 10, 11, 12, 17, 18, 19, 20, 25, 26, 27, 28}:
            return "OVER RANGE ERROR!"
        if not match[1] and self.settings is None:
            return "SET ERROR!"
        self.settings = (match[1] if match[1] else self.settings[0], match[2])
        return "SET DONE!"

    def close(self):
        pass


class ATAL2B:
    def __init__(self, transport, log):
        self.transport = transport
        self.log = log
        self.remote = None
        self.settings = None
        self.output = None
        self.output_basis = ""
        self.power_off_confirmed = False
        self.takeover_verified = False
        self.last_failure = ""
        self.closed = False

    def invalidate(self, reason):
        self.remote = None
        self.settings = None
        self.output = None
        self.output_basis = ""
        self.power_off_confirmed = False
        self.takeover_verified = False
        self.last_failure = reason

    def require_link(self):
        if self.closed or not getattr(getattr(self.transport, "port", None), "is_open", True):
            raise CommunicationError("功放串口已关闭，请先连接设备。")
        if getattr(self.transport, "failed", False):
            raise CommunicationError("功放串口会话未同步，后续操作已拦截，请断开后重新连接。")

    def sequence_checks(self):
        """Evidence only: this protocol has no physical POWER OFF query."""
        return (
            ("POWER OFF 自动读取", "手册无查询指令，无法自动确认"),
            ("接管前面板确认", "已人工确认 POWER OFF" if self.power_off_confirmed else "待面板确认 POWER OFF"),
            ("仪器接管应答", "已通过（SET DONE!）" if self.takeover_verified and self.remote is True else "未通过"),
            ("档位初始化与参数", "已完成（仪器成功应答）" if self.settings else "待应用参数"),
            ("输出状态依据", self.output_basis or "未确认，禁止启用"),
            ("异常检查", self.last_failure or "未记录到异常"),
        )

    def execute(self, command):
        self.log(f"→ {command}")
        try:
            self.require_link()
            reply = self.transport.transact(command)
        except Exception as exc:
            self.invalidate(str(exc))
            raise
        self.log(f"← {reply}")
        if reply == "OVER RANGE ERROR!":
            self.invalidate("设置越界，旧确认已清除，请切回面板后重新接管。")
            raise RejectedCommand("功放返回 OVER RANGE ERROR!，设置超出范围。")
        if reply == "SET ERROR!":
            raw = getattr(self.transport, "last_reply", "")
            self.invalidate("仪器拒绝指令，旧确认已清除，请切回面板核对状态。")
            if "This status is not supported!" in raw:
                raise RejectedCommand("功放拒绝操作：当前仪器状态不支持此指令。\n"
                                      "请按 POWER OFF → 接管 → 0% 档位初始化的流程操作；输出已关闭时不要重复发送关闭指令。\n"
                                      "仪器原文：This status is not supported!（SET ERROR!）")
            raise RejectedCommand("功放返回 SET ERROR!，请检查指令和外部控制状态。\n" + raw)
        if reply != "SET DONE!":
            self.invalidate("功放应答无法识别，执行结果未知。")
            raise CommunicationError(f"功放应答无法识别，执行结果未知。\n{reply}")

    def take_control(self, output_off_confirmed=False):
        self.require_link()
        if self.last_failure:
            raise CommunicationError("旧确认已失效，请先切回面板、核对 POWER OFF，再重新接管。")
        if self.remote is True:
            return
        if not output_off_confirmed:
            raise ValueError("接管前请在本体确认 POWER OFF、输出关闭；接管后面板按键会锁定。")
        self.execute("USARTON")
        self.remote = True
        self.output = False
        self.output_basis = "接管前面板确认"
        self.power_off_confirmed = True
        self.takeover_verified = True
        self.last_failure = ""
        self.settings = None

    def local_control(self):
        if self.closed:
            self.require_link()
        if getattr(self.transport, "failed", False):
            reopen = getattr(self.transport, "reopen", None)
            if not callable(reopen):
                self.require_link()
            try:
                self.log("重新打开原串口，仅恢复面板控制，不发送输出或参数指令。")
                reopen()
            except Exception as exc:
                self.invalidate(str(exc))
                raise
        if self.remote is False:
            return
        self.execute("USARTOFF")
        self.remote = False
        self.settings = None
        self.output = None
        self.output_basis = ""
        self.power_off_confirmed = False
        self.takeover_verified = False
        self.last_failure = ""

    def require_remote(self):
        self.require_link()
        if self.remote is not True or not self.takeover_verified or not self.power_off_confirmed:
            raise CommunicationError("请先点击「接管控制」启用外部控制。")

    def enable(self, confirmed, input_check=None, *, external_input=False):
        self.require_remote()
        if not same_settings(self.settings, confirmed):
            raise CommunicationError("输入参数与最后确认设置不一致，请先应用档位与幅度，再启用输出。")
        if external_input is True:
            if input_check is not None:
                raise CommunicationError("外部输入不能同时标为信号发生器校验通过。")
            self.log("用户选择外部信号源：跳过信号发生器回读及输入量程校验，外部输入未校验。")
            self.set_output(True)
            return
        if input_check is None or not same_settings(input_check.settings, confirmed):
            raise CommunicationError("缺少本次信号发生器输入校验，禁止启用输出。")
        if input_check.blockers or not 0 <= monotonic() - input_check.checked_at <= 5:
            raise CommunicationError("输入超范围、无法核验或校验已过期，禁止启用输出。")
        self.set_output(True)

    def set_output(self, enabled):
        self.require_remote()
        if self.output is enabled:
            self.log("输出已处于最后确认的目标状态，未重复发送开关指令。")
            return
        if enabled and self.settings is None:
            raise CommunicationError("请先应用档位及幅度设置，再启用输出。")
        if enabled and self.output is not False:
            raise CommunicationError("输出状态未知，请先关闭输出或切回面板确认 POWER OFF 后重新接管。")
        try:
            self.execute(f"ATA,OUTPUT,{'ON' if enabled else 'OFF'};")
        except Exception:
            self.output = None
            self.output_basis = ""
            raise
        self.output = enabled
        self.output_basis = "开关指令成功应答"

    def apply(self, settings):
        settings.command()
        self.require_remote()
        if self.output is None:
            raise CommunicationError("输出状态未知，未修改档位。请切回面板确认 POWER OFF 后重新接管。")
        if self.output:
            self.set_output(False)
        self.settings = None
        zero = AmplifierSettings(settings.mode, settings.band, settings.voltage, "0")
        self.execute(zero.command())
        self.settings = zero
        if gain_code(settings.gain) != "0000":
            self.set_gain(settings.gain)

    def set_gain(self, gain, expected=None):
        code = gain_code(gain)
        self.require_remote()
        if self.settings is None:
            raise CommunicationError("请先应用档位设置。")
        if expected is not None and not same_settings(self.settings, expected, include_gain=False):
            raise CommunicationError("工作模式、频段或电压档位已有修改，请先应用完整档位设置。")
        self.execute(f"ATA,GAIN,{code};")
        previous = self.settings
        self.settings = AmplifierSettings(previous.mode, previous.band, previous.voltage, str(Decimal(code) / 10))

    def close(self):
        try:
            self.transport.close()
        finally:
            self.closed = True
            self.invalidate("串口已关闭，旧确认已清除。")
