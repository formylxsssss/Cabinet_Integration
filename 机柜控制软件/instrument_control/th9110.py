"""TH9110 existing-step editing and result reception, from manual section 5.2."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
import re
from threading import Event

from .visa_usb import CommunicationError


KINDS = {"AC": "交流耐压 ACW", "DC": "直流耐压 DCW", "IR": "绝缘电阻 IR"}


@dataclass(frozen=True)
class TestField:
    key: str
    label: str
    unit: str
    default: str
    minimum: float
    maximum: float
    step: str
    zero_allowed: bool = False
    choices: tuple = ()


TIME_FIELDS = (
    TestField("TTIM", "测试时间", "s", "1", .3, 999, ".1", True),
    TestField("RTIM", "上升时间", "s", "0.5", 0, 999, ".1"),
    TestField("FTIM", "下降时间", "s", "0.5", 0, 999, ".1"),
)
FIELDS = {
    "AC": (TestField("VOLT", "测试电压", "V", "500", 50, 5000, "1"),
           TestField("UPPC", "电流上限", "mA", "1", .001, 120, ".001"),
           TestField("LOWC", "电流下限（0 关闭）", "mA", "0", 0, 120, ".001"),
           *TIME_FIELDS, TestField("ARC", "电弧上限（0 关闭）", "mA", "0", 1, 20, ".1", True),
           TestField("FREQ", "测试频率", "Hz", "50", 50, 60, "1", choices=((50, "50"), (60, "60")))),
    "DC": (TestField("VOLT", "测试电压", "V", "500", 50, 6000, "1"),
           TestField("UPPC", "电流上限", "mA", "1", .0001, 25, ".0001"),
           TestField("LOWC", "电流下限（0 关闭）", "mA", "0", 0, 25, ".0001"),
           *TIME_FIELDS, TestField("WTIM", "等待时间", "s", "0", 0, 999, ".1"),
           TestField("ARC", "电弧上限（0 关闭）", "mA", "0", 1, 10, ".1", True),
           TestField("RAMPARC", "爬升电弧（0 关闭）", "mA", "0", 1, 10, ".1", True),
           TestField("RAMP", "爬升判断", "", "0", 0, 1, "1", choices=((0, "关闭"), (1, "开启")))),
    "IR": (TestField("VOLT", "测试电压", "V", "500", 50, 5000, "1"),
           TestField("UPPR", "电阻上限（0 关闭）", "MΩ", "0", 0, 50000, ".1"),
           TestField("LOWR", "电阻下限", "MΩ", "1", .1, 50000, ".1"),
           *TIME_FIELDS, TestField("RANG", "电流量程", "", "0", 0, 6, "1", choices=(
               (0, "自动"), (1, "10 mA"), (2, "3 mA"), (3, "300 µA"), (4, "30 µA"), (5, "3 µA"), (6, "300 nA")))),
}


def numeric(reply):
    try:
        value = float(reply)
    except (TypeError, ValueError) as exc:
        raise CommunicationError(f"TH9110 数值应答无法识别：{reply}") from exc
    if not math.isfinite(value):
        raise CommunicationError(f"TH9110 返回非有限数值：{reply}")
    return value


@dataclass(frozen=True)
class StepSettings:
    step: int
    kind: str
    values: dict

    def validate(self):
        if not isinstance(self.step, int) or not 1 <= self.step <= 50 or self.kind not in FIELDS:
            raise ValueError("请选择 1～50 的已有步骤和 AC/DC/IR 参数类别。")
        if set(self.values) != {field.key for field in FIELDS[self.kind]}:
            raise ValueError("步骤参数不完整，请重新读取。")
        for field in FIELDS[self.kind]:
            value = self.values[field.key]
            if (not math.isfinite(value) or not (field.minimum <= value <= field.maximum or field.zero_allowed and value == 0)
                    or Decimal(str(value)) % Decimal(field.step)):
                raise ValueError(f"{field.label}范围 {field.minimum:g}～{field.maximum:g} {field.unit}，步进 {field.step}"
                                 + ("；可填 0 关闭。" if field.zero_allowed else "。"))
            if field.choices and value not in dict(field.choices):
                raise ValueError(f"请选择有效的{field.label}。")
        values = self.values
        if self.kind in {"AC", "DC"}:
            maximum = (120 if values["VOLT"] <= 4000 else 100) if self.kind == "AC" else (25 if values["VOLT"] >= 1500 else 20)
            if not values["LOWC"] <= values["UPPC"] <= maximum:
                raise ValueError(f"当前电压下电流上限不得超过 {maximum:g} mA，下限不得超过上限。")
        elif values["UPPR"] != 0 and values["UPPR"] < values["LOWR"]:
            raise ValueError("电阻上限应为 0（关闭）或不低于电阻下限。")


@dataclass(frozen=True)
class TestResult:
    step: int | None
    kind: str
    voltage_kv: float | None
    measured: str
    conclusion: str
    raw: str

    @property
    def display_measurement(self):
        if self.kind in {"AC", "DC"}:
            try:
                return f"{numeric(self.measured) * 1000:.7g} mA"
            except CommunicationError:
                pass
        return self.measured + "（原始读数）"


def parse_results(line):
    results = []
    for raw in line.replace("；", ";").split(";"):
        raw = raw.strip()
        if not raw:
            continue
        match = re.fullmatch(r"STEP\s+(\d+)\s*:\s*([A-Za-z]+)\s*,\s*([^,]+),\s*([^,]+),\s*([^,]+)", raw)
        if not match:
            raise CommunicationError(f"TH9110 结果格式未识别，未作合格判定：{raw}")
        results.append(TestResult(int(match[1]), match[2].upper(), numeric(match[3]), match[4].strip(),
                                  match[5].strip().upper(), raw))
    return results


class ActionCancelled(Exception):
    pass


class TH9110:
    def __init__(self, connection, log):
        self.connection = connection
        self.log = log
        self.cancel_requested = Event()
        self.active = False
        self.monitor_auto = False
        self.confirmed = None
        from .th9110_program import ProgramControl
        self.program = ProgramControl(self)

    def check_cancel(self):
        if self.cancel_requested.is_set():
            raise ActionCancelled("已取消后续参数操作，等待发送停止指令。")

    def write(self, command):
        if command != "*STOP":
            self.check_cancel()
        self.log(f"→ {command}")
        self.connection.write(command)

    def query(self, command):
        self.check_cancel()
        self.log(f"→ {command}")
        reply = self.connection.query(command).strip()
        self.log(f"← {reply}")
        return reply

    def verify(self, command, expected):
        self.check_cancel()
        self.write(f"{command} {expected}")
        reply = self.query(command + "?")
        if str(expected) in {"ON", "OFF"}:
            actual = reply.upper()
            wanted = {str(expected), "1" if expected == "ON" else "0"}
            matches = actual in wanted
        else:
            matches = math.isclose(numeric(reply), float(expected), rel_tol=1e-8, abs_tol=1e-8)
        if not matches:
            raise CommunicationError(f"TH9110 参数回读不一致：{command}，请求 {expected}，返回 {reply}")

    def identify(self):
        parts = [part.strip() for part in self.query("*IDN?").split(",")]
        if len(parts) < 3 or parts[0].upper() != "TONGHUI" or parts[1].upper() not in {"TH9110", "TH9110A"}:
            raise CommunicationError("此资源不是同惠 TH9110/TH9110A，未发送设置或启动指令。")
        return parts[1], parts[2]

    def initialize(self):
        # Avoid unsolicited automatic results being mistaken for setting replies.
        self.verify("FETC:AUTO", "OFF")
        return int(numeric(self.query("FUNC:MODE?")))

    def require_normal(self):
        if self.active:
            raise ValueError("正在接收测试结果，请先停止本次测试。")
        if numeric(self.query("FUNC:MODE?")) != 0:
            raise ValueError("仪器为击穿模式；本页仅控制普通 AC/DC/IR 方案，请在本体切回普通模式或载入普通方案。")

    def read_step(self, step, kind):
        if kind not in FIELDS or not isinstance(step, int) or not 1 <= step <= 50:
            raise ValueError("请选择 1～50 的已有步骤和有效参数类别。")
        self.require_normal()
        values = {}
        for field in FIELDS[kind]:
            values[field.key] = numeric(self.query(f"FUNC:SOUR:STEP {step}:{kind}:{field.key}?"))
        self.confirmed = StepSettings(step, kind, values)
        return self.confirmed

    def apply(self, settings):
        settings.validate()
        self.require_normal()
        previous = self.read_step(settings.step, settings.kind)
        self.confirmed = None
        self.write("*STOP")
        self.write("DISP:PAGE SETUP")
        if self.query("DISP:PAGE?").upper() != "SETUP":
            raise CommunicationError("TH9110 未确认进入参数设置页面。")
        if settings.kind in {"AC", "DC"}:
            self.verify(f"FUNC:SOUR:STEP {settings.step}:{settings.kind}:LOWC", 0)
            self.verify(f"FUNC:SOUR:STEP {settings.step}:{settings.kind}:UPPC",
                        f"{min(previous.values['UPPC'], settings.values['UPPC']):g}")
        else:
            self.verify(f"FUNC:SOUR:STEP {settings.step}:IR:UPPR", 0)
        keys = [field.key for field in FIELDS[settings.kind]]
        if settings.kind == "IR":
            keys.remove("UPPR")
            keys.append("UPPR")
        for key in keys:
            self.verify(f"FUNC:SOUR:STEP {settings.step}:{settings.kind}:{key}", f"{settings.values[key]:g}")
        actual = self.read_step(settings.step, settings.kind)
        if any(not math.isclose(actual.values[key], settings.values[key], rel_tol=1e-8, abs_tol=1e-8) for key in keys):
            self.confirmed = None
            raise CommunicationError("步骤参数与最终回读不一致。")
        return actual

    def start(self, confirmed):
        self.check_cancel()
        if confirmed is None or self.confirmed is None or self.confirmed != confirmed:
            raise ValueError("请先读取或应用当前步骤，取得有效确认后再启动测试。")
        confirmed.validate()
        actual = self.read_step(confirmed.step, confirmed.kind)
        if actual != confirmed:
            raise ValueError("仪器步骤参数已变化，请重新读取并确认。")
        self.check_cancel()
        self.write("*STOP")
        self.verify("FETC:AUTO", "OFF")
        for line in self.connection.read_results():
            self.log(f"启动前残留回传（未归入本次）：{line}")
        self.verify("SYST:MEA:TRGMODE", 2)
        self.verify("SYST:MEA:MEAMODE", 0)
        self.verify("SYST:MEA:AFTERFAIL", 2)
        self.write("DISP:PAGE TEST")
        if self.query("DISP:PAGE?").upper() != "TEST":
            raise CommunicationError("TH9110 未确认进入测试页面。")
        self.check_cancel()
        # Once START may have been sent, an I/O error must never imply idle/no voltage.
        self.active = True
        self.write("FUNC:START")
        self.write("FETC?")

    def receive(self):
        results = []
        for line in self.connection.read_results():
            # Keep unknown fragments alongside valid records instead of losing the batch.
            for fragment in line.replace("；", ";").split(";"):
                if not fragment.strip():
                    continue
                try:
                    results.extend(parse_results(fragment))
                except CommunicationError as exc:
                    self.log(str(exc))
                    results.append(TestResult(None, "未知", None, fragment, "未解析", fragment))
        return results

    def stop(self):
        self.write("*STOP")
        if self.monitor_auto:
            self.log("→ FETC:AUTO OFF")
            self.connection.write("FETC:AUTO OFF")
            self.log("→ FETC:AUTO?")
            reply = self.connection.query("FETC:AUTO?").strip()
            self.log(f"← {reply}")
            if reply.upper() not in {"OFF", "0"}:
                raise CommunicationError("停止后自动结果回传未确认关闭。")
            self.monitor_auto = False
        self.active = False

    def file_action(self, action, name):
        if action not in {"LOAD", "SAVE"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            raise ValueError("仪器内部文件名请使用英文、数字、下划线或连字符，最多 64 字符。")
        if self.active:
            raise ValueError("请先停止测试，再载入或保存方案。")
        if action == "LOAD":
            self.write("*STOP")
            self.confirmed = None
        if self.query(f"MMEM:{action} {name}").upper() != "OK":
            raise CommunicationError(f"TH9110 方案{action}未成功，需检查仪器内部文件名。")

    def close(self):
        try:
            self.stop()
        finally:
            self.connection.close()
