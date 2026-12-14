"""DG4202 SCPI commands and channel settings."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path

from .visa_usb import CommunicationError
from .modes import MODES
from .file_playback import validate_playback
from .burst_timing import calculate_burst


WAVES = {
    "SIN": ("正弦波", 200e6),
    "SQU": ("方波", 60e6),
    "RAMP": ("锯齿波", 5e6),
    "PULS": ("脉冲波", 50e6),
    "NOIS": ("噪声", None),
    "CUSTOM": ("文件波形", 50e6),
}
USB_PRODUCT_ID = 0x0641
SHAPE_PARAMETERS = {
    "SQU": ("占空比", "FUNC:SQU:DCYC"),
    "PULS": ("占空比", "PULS:DCYC"),
    "RAMP": ("对称性", "FUNC:RAMP:SYMM"),
}
COUPLED_PARAMETERS = {"FREQ": ("频率差", "Hz", 200e6), "PHAS": ("相位差", "°", 360),
                      "AMPL": ("幅度差", "Vpp", 20)}
WAVE_CODES = {
    "SINE": "SIN", "SINUSOID": "SIN", "SQUARE": "SQU",
    "PULSE": "PULS", "NOISE": "NOIS", "CUST": "CUSTOM",
    "ARB": "CUSTOM", "VOLATILE": "CUSTOM",
}


class InstrumentError(Exception):
    pass


def normalize_wave(wave):
    return WAVE_CODES.get(wave, wave)


def val(text, label):
    try:
        value = float(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}请输入数字。") from exc
    if not math.isfinite(value):
        raise ValueError(f"{label}请输入有限数值。")
    return value


def read_samples(path, max_points=16384):
    points = []
    with Path(path).open(encoding="utf-8-sig", newline="") as file:
        for row_number, row in enumerate(csv.reader(file), 1):
            if not any(cell.strip() for cell in row):
                continue
            if not points and len(row) == 1 and row[0].strip().lower() in {"value", "amplitude", "幅值"}:
                continue
            if len(row) != 1:
                raise ValueError(f"CSV 第 {row_number} 行需要一列幅值。")
            point = val(row[0], f"CSV 第 {row_number} 行")
            if not -1 <= point <= 1:
                raise ValueError(f"CSV 第 {row_number} 行幅值超出 −1 至 +1。")
            points.append(point)
            if max_points is not None and len(points) > max_points:
                raise ValueError(f"CSV 最多支持 {max_points} 个采样点。")
    if len(points) < 2:
        raise ValueError("CSV 至少需要 2 个采样点。")
    return points


@dataclass(frozen=True)
class Settings:
    wave: str
    frequency: float
    amplitude: float
    offset: float
    phase: float
    load: str
    shape_percent: float | None = None
    unit: str = "VPP"

    def validate(self):
        if self.wave not in WAVES:
            raise ValueError("请选择支持的波形。")
        max_hz = WAVES[self.wave][1]
        if max_hz is not None and not 1e-6 <= self.frequency <= max_hz:
            raise ValueError(f"频率范围为 1 µHz 至 {max_hz / 1e6:g} MHz。")
        if self.load != "INF":
            resistance = val(self.load, "负载")
            if not 1 <= resistance <= 10000 or not resistance.is_integer():
                raise ValueError("负载请选择高阻，或填写 1 至 10000 Ω 的整数。")
        limit = 20 if self.load == "INF" else 20 * resistance / (resistance + 50)
        if self.unit not in {"VPP", "VRMS", "DBM"}:
            raise ValueError("请选择幅度单位。")
        if self.unit == "DBM" and self.load == "INF":
            raise ValueError("使用 dBm 时须设置有限负载。")
        if self.unit != "DBM" and self.amplitude <= 0:
            raise ValueError("幅度需大于 0。")
        if self.unit == "VPP" and abs(self.offset) + self.amplitude / 2 > limit / 2 + 1e-9:
            raise ValueError(f"该负载下幅度与偏置叠加后的峰值不得超过 ±{limit / 2:g} V。")
        if self.wave not in {"PULS", "NOIS"} and not 0 <= self.phase <= 360:
            raise ValueError("起始相位范围为 0 至 360°。")
        if self.wave == "PULS" and not 0 <= self.phase <= 1 / self.frequency:
            raise ValueError("脉冲延时需在 0 至一个周期之间。")
        if self.shape_percent is not None:
            lower, upper = 0, 100
            if self.wave == "SQU":
                lower, upper = (20, 80) if self.frequency <= 10e6 else (40, 60) if self.frequency <= 40e6 else (50, 50)
            if not lower <= self.shape_percent <= upper:
                raise ValueError(f"{SHAPE_PARAMETERS[self.wave][0]}范围为 {lower} 至 {upper}%。")


@dataclass(frozen=True)
class ChannelState:
    wave: str
    frequency: str
    amplitude: str
    offset: str
    phase: str
    load: str
    unit: str
    enabled: bool
    shape_percent: str | None = None
    pulse_width: str | None = None
    mode: str = "CW"
    burst_cycles: str | None = None
    burst_period: str | None = None
    burst_source: str | None = None
    burst_phase: str | None = None


@dataclass(frozen=True)
class SyncSettings:
    base: str
    coupling: tuple[tuple[str, bool, float], ...]
    connectors: tuple[tuple[bool, str], ...]


class DG4202:
    def __init__(self, connection, log):
        self.connection = connection
        self.log = log

    def query(self, command):
        self.log(f"→ {command}")
        reply = self.connection.query(command).strip()
        self.log(f"← {reply}")
        return reply

    def write(self, command, description=None):
        self.log(f"→ {description or command}")
        self.connection.write(command)

    def identify(self):
        identity = self.query("*IDN?")
        parts = [part.strip() for part in identity.split(",")]
        if len(parts) < 4 or "RIGOL" not in parts[0].upper() or parts[1].upper() != "DG4202":
            raise InstrumentError(f"当前设备不是 RIGOL DG4202。\n{identity}")
        return parts[2], parts[3]

    def check_errors(self):
        errors = []
        for _ in range(16):
            reply = self.query(":SYST:ERR?")
            try:
                code = int(reply.partition(",")[0])
            except ValueError as exc:
                raise CommunicationError(f"仪器错误队列响应无法识别。\n{reply}") from exc
            if code == 0:
                break
            errors.append(reply)
        if errors:
            raise InstrumentError("\n".join(errors))

    def switch_state(self, command):
        reply = self.query(command).upper()
        if reply in {"ON", "1"}:
            return True
        if reply in {"OFF", "0"}:
            return False
        raise CommunicationError(f"仪器开关状态无法识别 {command}\n{reply}")

    def output(self, channel):
        return self.switch_state(f":OUTP{channel}?")

    def waveform(self, channel):
        reply = self.query(f":SOUR{channel}:APPL?")
        fields = [part.strip() for part in reply.strip('"').split(",")]
        if len(fields) != 5 or not fields[0]:
            raise CommunicationError(f"CH{channel} 波形配置无法识别。\n{reply}")
        fields[0] = normalize_wave(fields[0].upper())
        return fields

    def read(self, channel):
        fields = self.waveform(channel)
        load = self.query(f":OUTP{channel}:LOAD?").upper()
        if load in {"INF", "INFINITY"}:
            load = "INF"
        else:
            try:
                resistance = float(load)
            except ValueError as exc:
                raise CommunicationError(f"CH{channel} 负载响应无法识别。\n{load}") from exc
            # Some VISA instruments report high impedance as a large sentinel.
            load = "INF" if resistance > 10000 else f"{resistance:g}"
        source = f":SOUR{channel}"
        unit = self.query(f"{source}:VOLT:UNIT?").upper()
        percent = self.query(f"{source}:{SHAPE_PARAMETERS[fields[0]][1]}?") if fields[0] in SHAPE_PARAMETERS else None
        width = self.query(f"{source}:PULS:WIDT?") if fields[0] == "PULS" else None
        if width is not None:
            fields[4] = self.query(f"{source}:PULS:DEL?")
        mode = self.work_mode(channel)
        burst = (self.query(f"{source}:BURS:NCYC?"), self.query(f"{source}:BURS:INT:PER?"),
                 self.query(f"{source}:BURS:TRIG:SOUR?"),
                 self.query(f"{source}:BURS:PHAS?") if fields[0] not in {"PULS", "NOIS"} else None) if mode == "BURS" else (None, None, None, None)
        return ChannelState(*fields, load, unit, self.output(channel), percent, width, mode, *burst)

    def read_both(self, quiet=False):
        log = self.log
        if quiet:
            self.log = lambda _: None
        try:
            return {channel: self.read(channel) for channel in (1, 2)}
        finally:
            self.log = log

    def coupled(self):
        states = dict(item.split(":", 1) for item in self.query(":COUP:STAT?").upper().replace(" ", "").split(","))
        if states.keys() != {"FREQ", "PHASE", "AMPL"} or not all(value in {"ON", "OFF"} for value in states.values()):
            raise CommunicationError("仪器的通道耦合状态无法识别。")
        return {key: states["PHASE" if key == "PHAS" else key] == "ON" for key in COUPLED_PARAMETERS}

    def read_sync(self):
        enabled = self.coupled()
        base = self.query(":COUPLING:CHANNEL:BASE?")
        coupling = tuple((key, enabled[key], val(self.query(f":COUP:{key}:DEV?"), key)) for key in COUPLED_PARAMETERS)
        connectors = tuple((self.switch_state(f":OUTP{ch}:SYNC?"), self.query(f":OUTP{ch}:SYNC:POL?").upper())
                           for ch in (1, 2))
        return SyncSettings(base, coupling, connectors)

    def apply_sync(self, settings):
        old = self.read_sync()
        if (old.base, old.coupling) != (settings.base, settings.coupling):
            if self.output(1) or self.output(2):
                raise InstrumentError("更改通道耦合前，请先关闭两路波形输出。")
            self.write(":COUP:STAT OFF")
            self.write(f":COUPLING:CHANNEL:BASE {settings.base}")
            for key, enabled, difference in settings.coupling:
                self.write(f":COUP:{key}:DEV {difference}")
                if enabled:
                    self.write(f":COUP:{key}:STAT ON")
        for ch, ((was_on, old_polarity), (enabled, polarity)) in enumerate(zip(old.connectors, settings.connectors), 1):
            if old_polarity != polarity:
                self.write(f":OUTP{ch}:SYNC:POL {polarity}")
            if was_on != enabled:
                self.write(f":OUTP{ch}:SYNC {'ON' if enabled else 'OFF'}")
        self.check_errors()
        actual = self.read_sync()
        if (actual.base, actual.connectors) != (settings.base, settings.connectors) or any(
            key != target or enabled != wanted or not math.isclose(value, requested, rel_tol=1e-6, abs_tol=1e-9)
            for (key, enabled, value), (target, wanted, requested) in zip(actual.coupling, settings.coupling)
        ):
            raise InstrumentError("同步设置与仪器回读不一致，请重新读取并检查。")
        return actual

    def align_phase(self):
        if any(self.switch_state(f":SOUR{ch}:MOD:STAT?") for ch in (1, 2)):
            raise InstrumentError("同相位操作要求两个通道均退出调制模式。")
        self.write(":SOUR1:PHAS:INIT")
        self.check_errors()
        return self.read_both()

    def work_mode(self, channel):
        source = f":SOUR{channel}"
        for mode in ("MOD", "SWE", "BURS"):
            if self.switch_state(f"{source}:{mode}:STAT?"):
                if mode == "MOD":
                    return self.query(f"{source}:MOD:TYPE?")
                if mode == "BURS":
                    kind = self.query(f"{source}:BURS:MODE?")
                    return mode if kind == "TRIG" else f"BURST {kind}"
                return mode
        return "CW"

    def read_mode_values(self, channel, mode):
        return {field.command: self.query(f":SOUR{channel}:{field.command}?") for field in MODES[mode][1]}

    def apply_mode(self, channel, mode, values, *, expected_frequency=None):
        if self.output(channel):
            raise InstrumentError(f"请先关闭 CH{channel} 波形输出，再切换工作模式。")
        source = f":SOUR{channel}"
        if mode == "BURS":
            frequency = val(self.waveform(channel)[1], "波形频率")
            if expected_frequency is not None and not math.isclose(frequency, val(expected_frequency, "波形频率"), rel_tol=1e-9):
                raise InstrumentError("波形频率已变化，持续时长换算已失效；请重新读取工作模式后设置。")
            calculate_burst(frequency, values["BURS:INT:PER"], values["BURS:TRIG:SOUR"], cycles=values["BURS:NCYC"])
        for feature in ("MOD", "SWE", "BURS"):
            self.write(f"{source}:{feature}:STAT OFF")
        target = "MOD" if mode in {"AM", "FM"} else mode
        if target != "CW":
            if target == "MOD":
                self.write(f"{source}:MOD:TYPE {mode}")
            if mode == "BURS":
                self.write(f"{source}:BURS:MODE TRIG")
            for field in MODES[mode][1]:
                if field.command == "BURS:INT:PER" and values["BURS:TRIG:SOUR"] != "INT":
                    continue
                if field.command.endswith(":INT:FREQ") and values[f"MOD:{mode}:SOUR"] != "INT":
                    continue
                self.write(f"{source}:{field.command} {values[field.command]}")
            self.check_errors()
            self.write(f"{source}:{target}:STAT ON")
        self.check_errors()
        if self.work_mode(channel) != mode:
            raise InstrumentError(f"CH{channel} 的工作模式与设置不一致。")
        actual, states = self.read_mode_values(channel, mode), self.read_both()
        if mode == "BURS":
            state = states[channel]
            valid = (state.mode == "BURS" and float(state.frequency) == frequency
                     and state.burst_source == values["BURS:TRIG:SOUR"]
                     and float(state.burst_cycles) == float(values["BURS:NCYC"]))
            if state.burst_source == "INT":
                valid = valid and math.isclose(float(state.burst_period), float(values["BURS:INT:PER"]), rel_tol=1e-9, abs_tol=1e-12)
            if not valid:
                raise InstrumentError("脉冲串时序与仪器回读不一致，未确认设置；请重新读取。")
        return actual, states

    def trigger(self, channel):
        mode = self.work_mode(channel)
        if mode not in {"SWE", "BURS"} or self.query(f":SOUR{channel}:{mode}:TRIG:SOUR?") != "MAN":
            raise InstrumentError("请先启用扫频或 N 周期脉冲串，并将触发源设为手动。")
        if not self.output(channel):
            raise InstrumentError(f"CH{channel} 输出已关闭。")
        self.write(f":SOUR{channel}:{mode}:TRIG")
        self.check_errors()

    def apply(self, channel, settings, samples=None, playback_period=None):
        settings.validate()
        if playback_period is not None and samples is None:
            raise ValueError("间隔播放需要先导入文件波形。")
        if settings.wave != "CUSTOM" and samples is not None:
            raise ValueError("请先将波形类型设为文件波形。")
        if settings.wave == "CUSTOM":
            validate_playback(settings.frequency, playback_period)
            if samples is None or not 2 <= len(samples) <= 16384:
                raise ValueError("请导入含 2 至 16384 个采样点的信号文件。")
            if not all(-1 <= point <= 1 for point in samples):
                raise ValueError("自定义波形的幅值需在 −1 至 +1 之间。")
            if any([self.output(1), self.output(2)]):
                raise InstrumentError("导入任意波形前，请先关闭两个通道的输出。")

        self.check_errors()
        if any(self.coupled().values()):
            base = self.query(":COUPLING:CHANNEL:BASE?")
            if base != f"CH{channel}":
                raise InstrumentError(f"已启用耦合，请从基准通道 {base} 修改参数。")
            if self.output(1) or self.output(2):
                raise InstrumentError("写入耦合通道前，请先关闭两路输出。")

        source = f":SOUR{channel}"
        output = f":OUTP{channel}"
        self.set_output(channel, False)
        if samples is not None:
            # Upload and set the carrier while previous modulation/burst modes are off.
            for feature in ("MOD", "SWE", "BURS"):
                self.write(f"{source}:{feature}:STAT OFF")
        self.write(f"{output}:LOAD {settings.load}")
        self.write(f"{source}:VOLT:UNIT {settings.unit}")
        self.write(f"{source}:VOLT:OFFS 0")
        self.check_errors()

        if samples is None:
            self.write(f"{source}:FUNC {settings.wave}")
        else:
            # DG4000 TRACE writes to the channel currently selected on its front panel.
            # Check that the requested channel changes from SIN to a volatile waveform.
            self.write(f"{source}:FUNC SIN")
            if self.waveform(channel)[0] != "SIN":
                raise InstrumentError(f"CH{channel} 无法切换到正弦波。请检查仪器状态。")
            data = ",".join(f"{point:.7g}" for point in samples)
            self.write(f":TRAC:DATA VOLATILE,{data}", f":TRAC:DATA VOLATILE, …（{len(samples)} 点）")
            self.check_errors()
            if self.waveform(channel)[0] not in {"CUSTOM", "USER"}:
                raise InstrumentError(f"未在 CH{channel} 确认易失波形。请在仪器前面板选中 CH{channel} 后重试。")
            self.write(f"{source}:FUNC:ARB:STEP OFF")

        if settings.wave != "NOIS":
            self.write(f"{source}:FREQ {settings.frequency}")
        if settings.wave == "PULS":
            self.write(f"{source}:PULS:DEL {settings.phase}")
        elif settings.wave != "NOIS":
            self.write(f"{source}:PHAS {settings.phase}")
        self.write(f"{source}:VOLT {settings.amplitude}")
        self.write(f"{source}:VOLT:OFFS {settings.offset}")
        if settings.shape_percent is not None:
            self.write(f"{source}:{SHAPE_PARAMETERS[settings.wave][1]} {settings.shape_percent}")
        if samples is not None and playback_period is not None:
            self.write(f"{source}:BURS:MODE TRIG")
            self.write(f"{source}:BURS:TRIG:SOUR MAN")
            self.write(f"{source}:BURS:NCYC 1")
            self.write(f"{source}:BURS:PHAS 0")
            self.write(f"{source}:BURS:TDEL 0")
            self.write(f"{source}:BURS:INT:PER {playback_period:.12g}")
            self.write(f"{source}:BURS:TRIG:SOUR INT")
            self.check_errors()
            self.write(f"{source}:BURS:STAT ON")
        self.check_errors()
        state = self.read(channel)
        if state.enabled:
            self.set_output(channel, False)
            raise InstrumentError(f"检测到 CH{channel} 已打开，软件已关闭该输出。请检查面板设置。")
        accepted_waves = {settings.wave, "USER"} if samples is not None else {settings.wave}
        if state.wave not in accepted_waves or state.load != settings.load or state.unit != settings.unit:
            raise InstrumentError(f"CH{channel} 回读的波形、负载或幅度单位与设置不一致。")
        if samples is not None:
            if playback_period is None and state.mode != "CW":
                raise InstrumentError(f"CH{channel} 未确认连续循环播放模式。")
            if playback_period is not None:
                if (state.mode != "BURS" or state.burst_source != "INT"
                        or val(state.burst_cycles, "循环数") != 1
                        or not math.isclose(val(state.burst_period, "播放间隔"), playback_period,
                                            rel_tol=1e-6, abs_tol=1e-9)
                        or val(self.query(f"{source}:BURS:PHAS?"), "脉冲串起始相位") % 360 != 0
                        or val(self.query(f"{source}:BURS:TDEL?"), "脉冲串延时") != 0):
                    raise InstrumentError(f"CH{channel} 间隔播放设置与仪器回读不一致，请检查通信日志。")
        expected = [(state.amplitude, settings.amplitude), (state.offset, settings.offset)]
        if settings.wave != "NOIS":
            expected.append((state.frequency, settings.frequency))
        if settings.wave not in {"PULS", "NOIS"}:
            expected.append((str(val(state.phase, "起始相位") % 360), settings.phase % 360))
        if settings.wave == "PULS":
            expected.append((state.phase, settings.phase))
        if settings.shape_percent is not None:
            expected.append((state.shape_percent, settings.shape_percent))
        if not all(math.isclose(val(actual, "仪器回读"), requested, rel_tol=1e-6, abs_tol=1e-9)
                   for actual, requested in expected):
            raise InstrumentError(f"CH{channel} 参数与回读不一致。"
                                  f"\n回读：{state.frequency} Hz，{state.amplitude} {state.unit}，"
                                  f"偏置 {state.offset} V，相位或延时 {state.phase}。")
        return state

    def set_output(self, channel, enabled):
        self.write(f":OUTP{channel} {'ON' if enabled else 'OFF'}")
        if self.output(channel) != enabled:
            raise InstrumentError(f"CH{channel} 输出状态与指令不一致，请检查仪器面板。")

    def enable(self, channel, confirmed_state):
        if confirmed_state is None or confirmed_state.enabled:
            raise InstrumentError(f"请先读取并确认 CH{channel} 输出关闭，再启用输出。")
        actual = self.read(channel)
        if actual != confirmed_state:
            raise InstrumentError(f"CH{channel} 状态已有变化，请重新读取并确认。")
        self.set_output(channel, True)
        return self.read_both()

    def all_off(self):
        errors = []
        for channel in (1, 2):
            try:
                self.set_output(channel, False)
            except (CommunicationError, InstrumentError) as exc:
                errors.append(str(exc))
        if errors:
            raise CommunicationError("\n".join(errors))
        return self.read_both()

    def close(self):
        self.connection.close()
