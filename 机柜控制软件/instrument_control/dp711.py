"""DP711 commands from the RIGOL DP700 Programming Guide."""

from dataclasses import dataclass, fields
from decimal import Decimal
import math
from time import sleep

from .visa_usb import CommunicationError


@dataclass(frozen=True)
class PowerSettings:
    voltage: float
    current: float
    ovp: float
    ocp: float
    ovp_enabled: bool
    ocp_enabled: bool

    def validate(self, hires=False):
        step = Decimal(".001" if hires else ".01")
        for name, value, lower, upper in (("电压", self.voltage, 0, 32), ("限流", self.current, 0, 5.3),
                                          ("过压阈值", self.ovp, float(step), 33),
                                          ("过流阈值", self.ocp, float(step), 5.5)):
            if not math.isfinite(value) or not lower <= value <= upper:
                raise ValueError(f"{name}范围为 {lower:g}～{upper:g}。")
            if Decimal(str(value)) % step:
                raise ValueError(f"当前仪器{name}设置步进为 {step}，请检查小数位数。")
        if self.ovp_enabled and self.ovp <= self.voltage:
            raise ValueError("启用过压保护时，阈值应高于设定电压。")


@dataclass(frozen=True)
class PowerState:
    settings: PowerSettings
    output: bool
    voltage: float
    current: float
    power: float
    mode: str
    ovp_tripped: bool
    ocp_tripped: bool
    timer_on: bool


@dataclass(frozen=True)
class MemorySlot:
    file_type: str
    position: int
    valid: bool
    locked: bool = False

    @property
    def name(self):
        return f"{'State' if self.file_type == 'RSF' else 'Timer'}{self.position}"


@dataclass(frozen=True)
class PowerSystemSettings:
    power_on: str
    beeper: bool
    saver: bool
    brightness: int

    def validate(self):
        if self.power_on not in {"DEFAULT", "LAST"}:
            raise ValueError("开机设置应为恢复默认或恢复上次状态。")
        if type(self.brightness) is not int or not 1 <= self.brightness <= 100:
            raise ValueError("屏幕亮度应为 1～100 的整数。")


def numeric(reply):
    try:
        value = float(reply)
    except (ValueError, TypeError) as exc:
        raise CommunicationError(f"DP711 数值应答无法识别：{reply}") from exc
    if not math.isfinite(value):
        raise CommunicationError(f"DP711 返回非有限数值：{reply}")
    return value


def same_settings(actual, expected):
    return all(getattr(actual, field.name) == getattr(expected, field.name) if field.name.endswith("enabled") else
               math.isclose(getattr(actual, field.name), getattr(expected, field.name), abs_tol=1e-7, rel_tol=1e-7)
               for field in fields(PowerSettings))


class DP711:
    def __init__(self, connection, log):
        self.connection = connection
        self.log = log
        self.hires = False
        self.has_timer = False
        self.options = ()
        self.last_command = ""

    def query(self, command):
        if command != ":SYST:ERR?":
            self.last_command = command
        self.log(f"→ {command}")
        reply = self.connection.query(command).strip()
        self.log(f"← {reply}")
        return reply

    def write(self, command):
        self.last_command = command
        self.log(f"→ {command}")
        self.connection.write(command)

    def identify(self):
        reply = self.query("*IDN?")
        parts = [part.strip() for part in reply.split(",")]
        if len(parts) < 4 or "RIGOL" not in parts[0].upper() or parts[1].upper() != "DP711":
            raise CommunicationError(f"所选串口不是 RIGOL DP711，未修改设备设置。\n{reply}")
        options = self.query("*OPT?").upper().split(",")
        if len(options) != 3:
            raise CommunicationError("DP711 选件应答无法识别。")
        self.options = tuple(option.strip() for option in options)
        self.hires = self.options[2] == "DP7-HIRES"
        self.has_timer = self.options[1] == "DP7-TIMER"
        self.check_errors()
        return parts[2], parts[3]

    def boolean(self, command):
        reply = self.query(command).upper()
        if reply in {"ON", "1", "YES"}:
            return True
        if reply in {"OFF", "0", "NO"}:
            return False
        raise CommunicationError(f"DP711 开关应答无法识别 {command}：{reply}")

    def check_errors(self):
        context = self.last_command
        errors = []
        for _ in range(12):
            reply = self.query(":SYST:ERR?")
            if numeric(reply.partition(",")[0]) == 0:
                break
            errors.append(reply)
        if errors:
            raise CommunicationError(f"DP711 指令 {context} 后返回仪器错误：\n" + "\n".join(errors))

    def sync(self):
        # DP700 documents SYST:ERR? but does not document *OPC?.
        # Wait for its error reply, then confirm the setting with its own query.
        self.check_errors()

    def read(self):
        values = self.query(":APPL? CH1").split(",")
        if len(values) != 2:
            raise CommunicationError("DP711 电压/电流设置应答无法识别。")
        settings = PowerSettings(*(numeric(v) for v in values), numeric(self.query(":OUTP:OVP:VAL? CH1")),
                                 numeric(self.query(":OUTP:OCP:VAL? CH1")), self.boolean(":OUTP:OVP? CH1"),
                                 self.boolean(":OUTP:OCP? CH1"))
        measured = self.query(":MEAS:ALL? CH1").split(",")
        if len(measured) != 3:
            raise CommunicationError("DP711 测量应答无法识别。")
        mode = self.query(":OUTP:MODE? CH1").upper()
        if mode not in {"CV", "CC", "UR"}:
            raise CommunicationError(f"DP711 恒压/恒流模式无法识别：{mode}")
        state = PowerState(settings, self.boolean(":OUTP? CH1"), *(numeric(v) for v in measured), mode,
                           self.boolean(":OUTP:OVP:ALAR? CH1"), self.boolean(":OUTP:OCP:ALAR? CH1"),
                           self.boolean(":TIME?") if self.has_timer else False)
        self.check_errors()
        return state

    def set_output(self, enabled):
        self.write(f":OUTP CH1,{'ON' if enabled else 'OFF'}")
        self.sync()
        if self.boolean(":OUTP? CH1") != enabled:
            raise CommunicationError("DP711 输出状态与指令不符，请检查保护报警和定时输出。")

    def apply(self, settings):
        settings.validate(self.hires)
        if self.has_timer and self.boolean(":TIME?"):
            raise ValueError("定时输出正在运行，请先停止定时输出。")
        self.set_output(False)
        for command in (f":APPL CH1,{settings.voltage:g},{settings.current:g}",
                        f":OUTP:OVP:VAL CH1,{settings.ovp:g}", f":OUTP:OCP:VAL CH1,{settings.ocp:g}",
                        f":OUTP:OVP CH1,{'ON' if settings.ovp_enabled else 'OFF'}",
                        f":OUTP:OCP CH1,{'ON' if settings.ocp_enabled else 'OFF'}"):
            self.write(command)
            self.sync()
        actual = self.read()
        if actual.output or not same_settings(actual.settings, settings):
            raise CommunicationError("DP711 设置与仪器回读不一致，未启用输出。")
        return actual

    def enable(self, confirmed):
        if confirmed is None or confirmed.output:
            raise ValueError("请先读取并确认输出关闭的电源状态，再启用输出。")
        actual = self.read()
        if (actual.output != confirmed.output or not same_settings(actual.settings, confirmed.settings)
                or actual.ovp_tripped or actual.ocp_tripped or actual.timer_on):
            raise CommunicationError("DP711 设置已变化、保护已触发或定时输出运行中，请重新读取并确认。")
        self.set_output(True)
        return self.read()

    def disable(self):
        if self.has_timer and self.boolean(":TIME?"):
            self.write(":TIME OFF")
            self.sync()
        self.set_output(False)
        return self.read()

    def clear_protection(self):
        self.disable()
        for protection in ("OVP", "OCP"):
            self.write(f":OUTP:{protection}:CLEAR CH1")
            self.sync()
        state = self.read()
        if state.output or state.ovp_tripped or state.ocp_tripped:
            raise CommunicationError("DP711 保护报警尚未清除，请检查负载和保护阈值。")
        return state

    def memory_address(self, file_type, position):
        if file_type not in {"RSF", "RTF"} or type(position) is not int or not 1 <= position <= (10 if file_type == "RSF" else 2):
            raise ValueError("存储位置应为 State1～State10 或 Timer1～Timer2。")
        if file_type == "RTF" and not self.has_timer:
            raise ValueError("未安装 DP7-TIMER 定时选件，不能操作定时参数文件。")
        return f"{file_type},{position}"

    def read_memory_slot(self, file_type, position):
        address = self.memory_address(file_type, position)
        valid = self.boolean(f":MEM:VAL? {address}")
        locked = self.boolean(f":MEM:LOCK? {address}") if valid else False
        self.check_errors()
        return MemorySlot(file_type, position, valid, locked)

    def read_memory(self):
        return [self.read_memory_slot(kind, position)
                for kind, count in (("RSF", 10), ("RTF", 2) if self.has_timer else ("RTF", 0))
                for position in range(1, count + 1)]

    def checked_memory(self, expected, require_file=False, writable=False):
        actual = self.read_memory_slot(expected.file_type, expected.position)
        if actual != expected:
            raise CommunicationError("存储位状态已变化，请刷新存储列表后重新操作。")
        if require_file and not actual.valid:
            raise ValueError("该存储位没有文件。")
        if writable and actual.locked:
            raise ValueError("该存储位已锁定，请先解锁。")
        return f"{actual.file_type},{actual.position}"

    def store_memory(self, expected):
        address = self.checked_memory(expected, writable=True)
        self.write(f":MEM:STOR {address}")
        self.sync()
        actual = self.read_memory_slot(expected.file_type, expected.position)
        if not actual.valid:
            raise CommunicationError("保存后未检测到有效文件。")
        return actual

    def delete_memory(self, expected):
        address = self.checked_memory(expected, require_file=True, writable=True)
        self.write(f":MEM:DEL {address}")
        self.sync()
        actual = self.read_memory_slot(expected.file_type, expected.position)
        if actual.valid:
            raise CommunicationError("删除后该存储位仍有有效文件。")
        return actual

    def lock_memory(self, expected, enabled):
        address = self.checked_memory(expected, require_file=True)
        self.write(f":MEM:LOCK {address},{'ON' if enabled else 'OFF'}")
        self.sync()
        actual = self.read_memory_slot(expected.file_type, expected.position)
        if actual.locked != enabled:
            raise CommunicationError("存储位锁定状态与指令不符。")
        return actual

    def load_memory(self, expected):
        address = self.checked_memory(expected, require_file=True)
        self.disable()
        self.write(f":MEM:LOAD {address}")
        # Recall has background work even when the error queue can already
        # answer. Do not enqueue output/timer commands during that transition.
        sleep(1)
        self.sync()
        # A state recall may itself restore output/timer state. The UI must
        # disclose this before recall; disabling afterwards cannot prevent a pulse.
        if self.has_timer:
            self.write(":TIME OFF")
            self.sync()
        self.write(":OUTP CH1,OFF")
        self.sync()
        state = self.read()
        if state.output or state.timer_on:
            raise CommunicationError("调用后输出未确认关闭，请检查电源面板。")
        return state

    def read_system(self):
        power_on = self.query(":SYST:POWE?").upper()
        if power_on not in {"DEFAULT", "LAST"}:
            raise CommunicationError(f"开机设置应答无法识别：{power_on}")
        brightness = numeric(self.query(":SYST:BRIG?"))
        if brightness != int(brightness) or not 1 <= brightness <= 100:
            raise CommunicationError("屏幕亮度应答超出范围。")
        settings = PowerSystemSettings(power_on, self.boolean(":SYST:BEEP?"),
                                       self.boolean(":SYST:SAV?"), int(brightness))
        self.check_errors()
        return settings

    def apply_system(self, settings):
        settings.validate()
        for command in (f":SYST:POWE {settings.power_on}",
                        f":SYST:BEEP {'ON' if settings.beeper else 'OFF'}",
                        f":SYST:SAV {'ON' if settings.saver else 'OFF'}",
                        f":SYST:BRIG {settings.brightness}"):
            self.write(command)
            self.sync()
        actual = self.read_system()
        if actual != settings:
            raise CommunicationError("系统设置与仪器回读不一致。")
        return actual

    def close(self):
        try:
            self.write(":SYST:LOC")
        finally:
            self.connection.close()
