"""DHO4204 acquisition, edge trigger and screen waveform control over SCPI."""

from dataclasses import dataclass
from io import BytesIO
from itertools import zip_longest
import csv
import math
from pathlib import Path
from time import monotonic, sleep

from PIL import Image

from .visa_usb import CommunicationError


CHANNELS = (1, 2, 3, 4)
USB_PRODUCT_ID = 0x0610
PROBES = (.001, .002, .005, .01, .02, .05, .1, .2, .5, 1, 2, 5, 10, 20, 50, 100, 200,
          500, 1000, 2000, 5000, 10000, 20000, 50000)
TRIGGER_SOURCES = {"CH1": "CHAN1", "CH2": "CHAN2", "CH3": "CHAN3", "CH4": "CHAN4",
                   "外部": "EXT", "市电": "ACL"}
SLOPES = {"上升沿": "POS", "下降沿": "NEG", "任意边沿": "RFAL"}
SWEEPS = {"自动": "AUTO", "普通": "NORM", "单次": "SING"}
ACQUISITION_COMMANDS = {"运行": ":RUN", "停止": ":STOP", "单次": ":SING", "自动设置": ":AUTOSET"}
AUTO_ROLL_TIMEBASE = .05
METRICS = {"VPP": ("峰峰值", "V"), "FREQ": ("频率", "Hz"), "VRMS": ("有效值", "V"),
           "VAVG": ("平均值", "V"), "PDUT": ("正占空比", "%")}


@dataclass(frozen=True)
class Channel:
    displayed: bool
    scale: float
    offset: float
    coupling: str
    probe: float


@dataclass(frozen=True)
class Trigger:
    mode: str
    source: str
    slope: str
    level: float
    sweep: str


@dataclass(frozen=True)
class ScopeState:
    channels: dict
    timebase: float
    trigger: Trigger
    status: str


@dataclass(frozen=True)
class Trace:
    channel: int
    times: tuple
    values: tuple


@dataclass(frozen=True)
class MemoryChunk:
    channel: int
    start: int
    total: int
    increment: float
    origin: float
    reference: float
    values: tuple


class CaptureCancelled(Exception):
    pass


def ascii_values(reply):
    if reply.startswith("#"):
        if not reply[1:2].isdigit() or reply[1:2] == "0":
            raise CommunicationError("波形 ASCII 数据块头无效。")
        digits = int(reply[1])
        length = reply[2:2 + digits]
        start = 2 + digits
        if len(length) != digits or not length.isdigit() or len(reply) - start < int(length):
            raise CommunicationError("波形 ASCII 数据块不完整。")
        reply = reply[start:start + int(length)].strip()
    return tuple(number(value) for value in reply.strip().rstrip(",").split(","))


def number(reply):
    try:
        result = float(reply)
    except ValueError as exc:
        raise CommunicationError(f"仪器返回无效数值：{reply}") from exc
    if not math.isfinite(result):
        raise CommunicationError(f"仪器返回非有限数值：{reply}")
    return result


def export_csv(path, traces):
    # Each channel keeps its own timebase and point count in the export.
    headers = [name for trace in traces for name in (f"CH{trace.channel}_Time_s", f"CH{trace.channel}_Voltage_V")]
    columns = [column for trace in traces for column in (trace.times, trace.values)]
    with Path(path).open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(zip_longest(*columns, fillvalue=""))


class DHO4204:
    def __init__(self, connection, log):
        self.connection = connection
        self.log = log

    def query(self, command):
        self.log(f"→ {command}")
        reply = self.connection.query(command)
        self.log(f"← {reply}" if len(reply) < 180 else f"← {len(reply)} 字符")
        return reply

    def write(self, command):
        self.log(f"→ {command}")
        self.connection.write(command)

    def identify(self):
        reply = self.query("*IDN?")
        identity = [part.strip() for part in reply.split(",")]
        if len(identity) < 4 or "RIGOL" not in identity[0].upper() or identity[1].upper() != "DHO4204":
            raise CommunicationError(f"所选资源不是 RIGOL DHO4204。\n{reply}")
        return identity[2], identity[3]

    def check_errors(self):
        errors = []
        for _ in range(12):
            reply = self.query(":SYST:ERR?")
            if number(reply.partition(",")[0]) == 0:
                break
            errors.append(reply)
        if errors:
            raise CommunicationError("\n".join(errors))

    def status(self):
        return self.query(":TRIG:STAT?").upper()

    def channel_on(self, channel):
        reply = self.query(f":CHAN{channel}:DISP?").upper()
        if reply in {"1", "ON"}:
            return True
        if reply in {"0", "OFF"}:
            return False
        raise CommunicationError(f"CH{channel} 显示状态无法识别：{reply}")

    def read_channel(self, channel):
        prefix = f":CHAN{channel}"
        return Channel(self.channel_on(channel), number(self.query(f"{prefix}:SCAL?")),
                       number(self.query(f"{prefix}:OFFS?")), self.query(f"{prefix}:COUP?").upper(),
                       number(self.query(f"{prefix}:PROB?")))

    def read_trigger(self):
        mode = self.query(":TRIG:MODE?").upper()
        sweep = self.read_sweep()
        if mode != "EDGE":
            return Trigger(mode, "CHAN1", "POS", 0, sweep)
        source = self.query(":TRIG:EDGE:SOUR?").upper()
        slope = self.query(":TRIG:EDGE:SLOP?").upper()
        level = 0 if source == "ACL" else number(self.query(":TRIG:EDGE:LEV?"))
        return Trigger(mode, source, slope, level, sweep)

    def read_sweep(self):
        return self.query(":TRIG:SWE?").upper()

    def prepare_single(self, scale):
        if self.query(":REC:WREC:ENAB?").upper() in {"1", "ON"}:
            raise CommunicationError("示波器的波形录制或回放功能已开启。请在仪器上退出录制/回放，再设置单次触发。")
        if scale >= AUTO_ROLL_TIMEBASE and self.query(":TIM:ROLL?").upper() in {"1", "ON"}:
            # MAIN exits auto-Roll without changing the horizontal scale on the DHO4204.
            self.write(":TIM:MODE MAIN")
            self.wait_for_setting(":TIM:ROLL?", {"0", "OFF"}, "示波器仍处于自动滚动模式，无法设置单次触发")
            self.check_errors()
            self.log("已切换普通 YT 时基，保留水平档位。")

    def arm_single(self):
        self.write(ACQUISITION_COMMANDS["单次"])
        self.wait_for_setting(":TRIG:SWE?", {"SING"}, "示波器未进入单次触发")
        self.check_errors()
        return self.status()

    def wait_for_setting(self, command, expected, description):
        deadline = monotonic() + 1.2
        while True:
            actual = self.query(command).upper()
            if actual in expected:
                return
            if monotonic() >= deadline:
                self.check_errors()
                raise CommunicationError(f"{description}。仪器回读：{actual}。")
            sleep(.05)

    def read_settings(self):
        channels = {channel: self.read_channel(channel) for channel in CHANNELS}
        return ScopeState(channels, number(self.query(":TIM:MAIN:SCAL?")), self.read_trigger(), self.status())

    def set_channel(self, channel, settings):
        if (channel not in CHANNELS or settings.probe not in PROBES or settings.coupling not in {"AC", "DC", "GND"}
                or not math.isfinite(settings.scale) or settings.scale <= 0 or not math.isfinite(settings.offset)):
            raise ValueError("请检查通道、垂直档位、偏移和探头倍率。")
        prefix = f":CHAN{channel}"
        previous = self.read_channel(channel)
        fields = {
            "COUP": (previous.coupling, settings.coupling),
            "PROB": (previous.probe, settings.probe),
            "SCAL": (previous.scale, settings.scale),
            "OFFS": (previous.offset, settings.offset),
            "DISP": (int(previous.displayed), int(settings.displayed)),
        }
        for key, (old, new) in fields.items():
            if old != new or key in {"SCAL", "OFFS"} and previous.probe != settings.probe:
                self.write(f"{prefix}:{key} {new}")
        self.check_errors()
        actual = self.read_channel(channel)
        if (actual.displayed != settings.displayed or actual.coupling != settings.coupling
                or not math.isclose(actual.probe, settings.probe, rel_tol=1e-6, abs_tol=1e-9)
                or not math.isclose(actual.scale, settings.scale, rel_tol=1e-6, abs_tol=1e-12)
                or not math.isclose(actual.offset, settings.offset, rel_tol=1e-6, abs_tol=1e-6)):
            raise CommunicationError(f"CH{channel} 设置与仪器回读不一致，请重新读取并核对。")
        return actual

    def set_time_trigger(self, scale, trigger):
        if (scale <= 0 or not math.isfinite(scale) or trigger.source not in TRIGGER_SOURCES.values()
                or trigger.slope not in SLOPES.values() or trigger.sweep not in SWEEPS.values()
                or not math.isfinite(trigger.level)):
            raise ValueError("请检查时基和边沿触发参数。")
        if trigger.sweep == "SING":
            previous_scale = number(self.query(":TIM:MAIN:SCAL?"))
            self.prepare_single(max(scale, previous_scale))
        self.write(f":TIM:MAIN:SCAL {scale}")
        self.write(":TRIG:MODE EDGE")
        self.write(f":TRIG:EDGE:SOUR {trigger.source}")
        self.write(f":TRIG:EDGE:SLOP {trigger.slope}")
        if trigger.source != "ACL":
            self.write(f":TRIG:EDGE:LEV {trigger.level}")
        self.check_errors()
        actual_scale = number(self.query(":TIM:MAIN:SCAL?"))
        actual_trigger = self.read_trigger()
        if (not math.isclose(actual_scale, scale, rel_tol=1e-6, abs_tol=1e-12)
                or actual_trigger.mode != "EDGE" or actual_trigger.source != trigger.source
                or actual_trigger.slope != trigger.slope
                or (trigger.source != "ACL" and not math.isclose(actual_trigger.level, trigger.level, rel_tol=1e-6, abs_tol=1e-6))):
            raise CommunicationError("时基/边沿触发设置与回读不一致，未继续启动单次触发。")
        if trigger.sweep == "SING":
            self.arm_single()
        else:
            self.write(f":TRIG:SWE {trigger.sweep}")
            self.check_errors()
        return self.read_settings()

    def verify_settings(self, expected):
        if expected is None:
            raise CommunicationError("示波器设置尚未确认，请先读取仪器参数。")
        actual = self.read_settings()
        if actual.channels != expected.channels or actual.timebase != expected.timebase or actual.trigger != expected.trigger:
            raise CommunicationError("示波器本体设置已变化，请重新读取并确认，再开始采集。")
        return actual

    def command(self, action, expected=None):
        if expected is not None and action in {"运行", "单次"}:
            self.verify_settings(expected)
        if action == "单次":
            self.prepare_single(number(self.query(":TIM:MAIN:SCAL?")))
            return self.arm_single()
        self.write(ACQUISITION_COMMANDS[action])
        if action == "自动设置":
            self.query("*OPC?")
        self.check_errors()
        return self.status()

    def screen(self):
        data = self.connection.query_block(":DISP:DATA? JPG")
        try:
            with Image.open(BytesIO(data)) as image:
                picture = image.convert("RGB")
        except OSError as exc:
            raise CommunicationError("示波器屏幕图像无法解码。") from exc
        return picture, self.connection.query(":TRIG:STAT?").upper()

    def capture(self, quiet=False):
        log = self.log
        if quiet:
            self.log = lambda _: None
        try:
            enabled = [channel for channel in CHANNELS if self.channel_on(channel)]
            traces = [self.capture_channel(channel) for channel in enabled]
            return traces, self.status()
        finally:
            self.log = log

    def capture_channel(self, channel):
        self.write(f":WAV:SOUR CHAN{channel}")
        self.write(":WAV:MODE NORM")
        self.write(":WAV:FORM ASC")
        self.write(":WAV:POIN 1000")
        self.write(":WAV:STAR 1")
        self.write(":WAV:STOP 1000")
        preamble = self.query(":WAV:PRE?").split(",")
        if len(preamble) != 10:
            raise CommunicationError(f"CH{channel} 波形参数格式错误。")
        increment, origin, reference = (number(value) for value in preamble[4:7])
        if increment <= 0:
            raise CommunicationError(f"CH{channel} 波形采样间隔无效。")
        reply = self.query(":WAV:DATA?")
        # Some firmware frames the ASCII values with a definite-length block.
        if reply.startswith("#") and reply[1:2].isdigit():
            digits = int(reply[1])
            length = reply[2:2 + digits]
            start = 2 + digits
            if not length.isdigit() or len(reply) - start < int(length):
                raise CommunicationError(f"CH{channel} 波形数据块不完整。")
            reply = reply[start:start + int(length)].strip()
        values = tuple(number(value) for value in reply.rstrip(",").split(","))
        if not 2 <= len(values) <= 1000:
            raise CommunicationError(f"CH{channel} 屏幕波形返回 {len(values)} 点，无法绘图。")
        times = tuple(origin + (index - reference) * increment for index in range(len(values)))
        return Trace(channel, times, values)

    def memory_chunks(self, cancelled=lambda: False, chunk_points=8192):
        """Stream every stored sample while one acquisition remains frozen."""
        if self.status() != "STOP":
            raise CommunicationError("完整内存波形只能在采集完成并停止后读取。")
        enabled = [channel for channel in CHANNELS if self.channel_on(channel)]
        if not enabled:
            raise CommunicationError("请开启至少一个模拟通道。")
        depth = number(self.query(":ACQ:MDEP?"))
        if not depth.is_integer() or depth < 2:
            raise CommunicationError(f"无法确认完整采集的存储深度：{depth:g}。")
        total = int(depth)
        for channel in enabled:
            if cancelled():
                raise CaptureCancelled()
            self.write(f":WAV:SOUR CHAN{channel}")
            self.write(":WAV:MODE RAW")
            # ASCII returns calibrated voltages without reducing 12/16-bit samples to BYTE.
            self.write(":WAV:FORM ASC")
            self.write(f":WAV:POIN {total}")
            preamble = self.query(":WAV:PRE?").split(",")
            if len(preamble) != 10:
                raise CommunicationError(f"CH{channel} 内存波形参数格式错误。")
            parameters = tuple(number(value) for value in preamble)
            if parameters[:3] != (2, 2, total):
                raise CommunicationError(f"CH{channel} 未确认完整 RAW / ASCII 数据，共需 {total:,} 点。\n{preamble}")
            increment, origin, reference = parameters[4:7]
            if increment <= 0:
                raise CommunicationError(f"CH{channel} 内存采样间隔无效。")
            self.write(":WAV:STAR 1")
            for start in range(1, total + 1, chunk_points):
                if cancelled():
                    raise CaptureCancelled()
                if self.status() != "STOP":
                    raise CommunicationError("读取期间示波器已恢复采集，本次不完整记录将丢弃。")
                end = min(start + chunk_points - 1, total)
                self.write(f":WAV:STOP {end}")
                self.write(f":WAV:STAR {start}")
                if (number(self.query(":WAV:STAR?")) != start or number(self.query(":WAV:STOP?")) != end):
                    raise CommunicationError(f"CH{channel} 读取范围与设置不符，本次记录无法确认完整。")
                values = ascii_values(self.query(":WAV:DATA?"))
                if len(values) != end - start + 1:
                    raise CommunicationError(f"CH{channel} 波形数据不完整：期望 {end-start+1} 点，收到 {len(values)} 点。")
                yield MemoryChunk(channel, start - 1, total, increment, origin, reference, values)
        if self.status() != "STOP":
            raise CommunicationError("采集状态在读取中发生改变，本次记录无法确认完整。")
        self.check_errors()

    def measure(self, channel):
        if not self.channel_on(channel):
            raise CommunicationError(f"请先打开 CH{channel}。")
        values = {}
        for item in METRICS:
            reply = self.query(f":MEAS:ITEM? {item},CHAN{channel}")
            try:
                value = float(reply)
            except ValueError as exc:
                raise CommunicationError(f"CH{channel} 测量值无法识别：{reply}") from exc
            if not math.isfinite(value) or abs(value) >= 1e35:
                values[item] = None
            else:
                # The DHO4204 reports positive duty as a fraction (0.5 = 50%).
                values[item] = value * 100 if item == "PDUT" else value
        return values

    def close(self):
        self.connection.close()
