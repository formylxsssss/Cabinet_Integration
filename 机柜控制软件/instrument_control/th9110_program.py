"""TH9110 complete programs and documented system controls (manual chapter 5)."""

from dataclasses import dataclass
from datetime import datetime, date, time
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
from types import MappingProxyType

from .th9110 import ActionCancelled, FIELDS, numeric
from .visa_usb import CommunicationError


KIND_NAMES = {"AC": "交流耐压 ACW", "DC": "直流耐压 DCW", "IR": "绝缘电阻 IR",
              "PA": "暂停 PA", "OS": "开短路 OSC"}


@dataclass(frozen=True)
class Parameter:
    key: str
    label: str
    unit: str = ""
    default: object = 0
    minimum: float = 0
    maximum: float = 1
    step: str = "1"
    zero_allowed: bool = False
    choices: tuple = ()
    text: bool = False
    keyword: str = ""

    def decode(self, value):
        """Decode readback without applying write limits to an uninitialized step."""
        if self.text:
            value = str(value)
            if not value or len(value) > 64 or not value.isascii() or any(ord(c) < 32 or c == ";" for c in value):
                raise ValueError(f"{self.label}请输入 1～64 个 ASCII 字符，不含换行或分号。")
            return value
        text = str(value).strip().upper()
        if self.keyword and text == self.keyword:
            return text
        if self.choices:
            aliases = {"OFF": 0, "ON": 1, "FLOAT": 2}
            value = aliases[text] if text in aliases else value
        return numeric(value)

    def parse(self, value):
        number = self.decode(value)
        if isinstance(number, str):
            return number
        if (not self.minimum <= number <= self.maximum and not (self.zero_allowed and number == 0)
                or Decimal(str(number)) % Decimal(self.step)):
            raise ValueError(f"{self.label}范围 {self.minimum:g}～{self.maximum:g} {self.unit}，步进 {self.step}；当前输入 {number:g}"
                             + ("；可设为 0。" if self.zero_allowed else "。"))
        if self.choices and number not in dict(self.choices):
            raise ValueError(f"请选择有效的{self.label}。")
        return number

    def format(self, value):
        value = self.parse(value)
        return value if isinstance(value, str) else f"{value:g}"


STEP_FIELDS = {kind: tuple(Parameter(**vars(field)) for field in fields) for kind, fields in FIELDS.items()}
STEP_FIELDS.update({
    "PA": (Parameter("MESSAGE", "暂停提示", default="READY", text=True),
           Parameter("TIME", "暂停时间（0 等待按键）", "s", 1, .3, 999, ".1", True)),
    "OS": (Parameter("OPEN", "开路判定比例", "%", 50, 10, 100, "10"),
           Parameter("SHOT", "短路判定比例（0 关闭）", "%", 200, 100, 500, "10", True),
           Parameter("STAND", "标准电容", "nF", 1, .001, 40, ".001")),
})

ON_OFF = ((0, "关闭"), (1, "开启"))
TEST_FIELDS = (
    Parameter("TRGMODE", "触发方式", choices=((0, "本体按键"), (1, "外部触发"), (2, "电脑 / 总线")), maximum=2),
    Parameter("TRGDLY", "触发延时", "s", 0, 0, 99.9, ".1"),
    Parameter("MEAMODE", "执行方式", choices=((0, "普通（一次）"), (1, "重复"), (2, "连续循环")), maximum=2),
    Parameter("RPTCNT", "重复次数", "次", 1, 0, 999),
    Parameter("RPTINT", "测试间隔", "s", 0, 0, 99.9, ".1"),
    Parameter("AFTERFAIL", "失败后的处理", default=2, choices=((0, "继续后续步骤"), (1, "重新测试"), (2, "停止")), maximum=2),
    Parameter("PASSHOLD", "合格提示时长", "s", .5, .2, 99.9, ".1"),
    Parameter("STEPHOLD", "步骤间保持（或 KEY）", "s", .2, .1, 99.9, ".1", keyword="KEY"),
    Parameter("HARDAGC", "硬件补偿", default=1, choices=ON_OFF),
    Parameter("SOFTAGC", "软件补偿", default=1, choices=ON_OFF),
    Parameter("AUTORANGE", "耐压自动量程", choices=ON_OFF),
    Parameter("GFI", "触电保护", default=1, choices=((0, "关闭"), (1, "开启"), (2, "浮地")), maximum=2),
    Parameter("BOXNUM", "外接扫描盒个数", default=0, maximum=8),
)
ENV_FIELDS = (
    Parameter("KEYVOL", "按键声音", default=1, choices=ON_OFF),
    Parameter("BEEPVOL", "蜂鸣器音量", default=2, maximum=3, choices=((0, "关闭"), (1, "低"), (2, "中"), (3, "高"))),
    Parameter("PASSVOL", "合格声音", default=1, choices=ON_OFF),
    Parameter("FAILVOL", "不合格声音", default=1, choices=ON_OFF),
    Parameter("LANG", "显示语言", choices=((0, "中文"), (1, "English"))),
    Parameter("KEYLOCK", "按键锁定控制方式", choices=((0, "手动"), (1, "总线"))),
    Parameter("BRI", "背光亮度", "档", 5, 1, 10),
)
BREAK_FIELDS = (
    Parameter("STEPMODE", "步进方式", choices=((0, "按步骤数"), (1, "按电压步进"))),
    Parameter("STEP", "步进步骤数", "步", 2, 2, 999),
    Parameter("STEPVOLT", "步进电压", "V", 50, 5, 500),
    Parameter("MODE", "测试电压类型", choices=((0, "交流 AC"), (1, "直流 DC"))),
    Parameter("VOLTS", "起始电压", "V", 50, 50, 5000),
    Parameter("VOLTE", "终止电压", "V", 100, 50, 5000),
    Parameter("UPPC", "电流上限", "mA", 1, .0001, 100, ".0001"),
    Parameter("LOWC", "电流下限（0 关闭）", "mA", 0, 0, 100, ".0001"),
    Parameter("TTIM", "每步测试时间（0 关闭）", "s", 1, .3, 999, ".1", True),
    Parameter("RTIM", "上升时间", "s", 0, 0, 999, ".1"),
    Parameter("WTIM", "等待时间", "s", 0, 0, 999, ".1"),
    Parameter("ARC", "电弧限值（0 关闭）", "mA", 0, 1, 20, ".1", True),
    Parameter("CONT", "完成后持续测试", choices=ON_OFF),
)


@dataclass(frozen=True)
class ProgramStep:
    kind: str
    values: object

    def __post_init__(self):
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))

    def validate(self):
        if self.kind not in STEP_FIELDS or set(self.values) != {field.key for field in STEP_FIELDS[self.kind]}:
            raise ValueError("步骤类型或参数不完整。")
        for field in STEP_FIELDS[self.kind]: field.parse(self.values[field.key])
        values = self.values
        if self.kind in {"AC", "DC"}:
            ceiling = (120 if values["VOLT"] <= 4000 else 100) if self.kind == "AC" else (20 if values["VOLT"] < 1500 else 25)
            if values["UPPC"] > ceiling or values["LOWC"] > values["UPPC"]:
                raise ValueError(f"电流上下限不正确；此电压下电流上限最多 {ceiling:g} mA。")
        if self.kind == "IR" and values["UPPR"] and values["LOWR"] > values["UPPR"]:
            raise ValueError("绝缘电阻下限不能大于上限。")
        return self

    def summary(self):
        if self.kind in {"AC", "DC", "IR"}:
            key = "UPPC" if self.kind in {"AC", "DC"} else "LOWR"
            unit = "mA" if key == "UPPC" else "MΩ"
            return f"{self.values['VOLT']:g} V · {self.values[key]:g} {unit} · {self.values['TTIM']:g} s"
        if self.kind == "PA": return f"{self.values['MESSAGE']} · {self.values['TIME']:g} s"
        return f"{self.values['STAND']:g} nF · 开路 {self.values['OPEN']:g}% · 短路 {self.values['SHOT']:g}%"


def default_step(kind="AC"):
    if kind not in STEP_FIELDS: raise ValueError("步骤类型无效。")
    values = {field.key: field.default if field.text else float(field.default) for field in STEP_FIELDS[kind]}
    if kind in {"AC", "DC", "IR"}: values["VOLT"] = 50.0
    return ProgramStep(kind, values).validate()


@dataclass(frozen=True)
class Program:
    steps: tuple

    def __post_init__(self): object.__setattr__(self, "steps", tuple(self.steps))

    def validate(self):
        if not 1 <= len(self.steps) <= 50: raise ValueError("一套普通方案应包含 1～50 个步骤。")
        for index, step in enumerate(self.steps, 1):
            try: step.validate()
            except ValueError as error: raise ValueError(f"STEP {index}：{error}") from error
        return self

    def to_dict(self):
        return {"format": "td-th9110-program", "version": 1,
                "steps": [{"kind": step.kind, "values": dict(step.values)} for step in self.steps]}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("format") != "td-th9110-program" or data.get("version") != 1:
            raise ValueError("文件不是支持的 TH9110 方案格式。")
        rows = data.get("steps")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 50: raise ValueError("方案步骤数应为 1～50。")
        steps = []
        for row in rows:
            if not isinstance(row, dict) or row.get("kind") not in STEP_FIELDS or not isinstance(row.get("values"), dict):
                raise ValueError("方案文件含无效步骤。")
            fields = STEP_FIELDS[row["kind"]]
            if set(row["values"]) != {field.key for field in fields}: raise ValueError("方案文件参数不完整。")
            steps.append(ProgramStep(row["kind"], {field.key: field.parse(row["values"][field.key]) for field in fields}))
        return cls(tuple(steps)).validate()

    def save(self, path):
        path = Path(path)
        content = json.dumps(self.to_dict(), ensure_ascii=False, indent=2, allow_nan=False)
        temporary = path.with_name(path.name + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as output:
                output.write(content + "\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(str(temporary), str(path))
        finally:
            if temporary.exists(): temporary.unlink()

    @classmethod
    def load(cls, path):
        if Path(path).stat().st_size > 1024 * 1024: raise ValueError("方案文件超过 1 MiB。")
        with open(path, encoding="utf-8-sig") as source: return cls.from_dict(json.load(source))


def backup_folder():
    base = (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) if sys.platform == "win32" else
            Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")))
    return base / "td-cabinet/th9110-backups"


class ProgramControl:
    def __init__(self, driver):
        self.driver = driver
        self.confirmed = None
        self.last_backup = None

    def idle(self):
        self.driver.check_cancel()
        if self.driver.active: raise ValueError("请先停止 / 结束本次，再修改方案或设置。")

    def read_step(self, number, kind, first=None, first_key=None):
        values = {}
        first_key = first_key or STEP_FIELDS[kind][0].key
        for index, field in enumerate(STEP_FIELDS[kind]):
            raw = first if field.key == first_key and first is not None else self.driver.query(f"FUNC:SOUR:STEP {number}:{kind}:{field.key}?")
            try:
                values[field.key] = field.decode(raw)
            except (ValueError, CommunicationError) as error:
                raise CommunicationError(f"读取 STEP {number} 的{field.label}失败，返回 {raw!r}：{error}") from error
        return ProgramStep(kind, values)

    def read_program(self):
        self.idle()
        self.confirmed = None
        self.driver.require_normal()
        steps = []
        for number in range(1, 51):
            found = False
            for kind, fields in STEP_FIELDS.items():
                # A pause message can legitimately equal "ERROR4" or "ERROR5".
                # Probe its numeric time instead of interpreting user text.
                probe = fields[1] if kind == "PA" else fields[0]
                raw = self.driver.query(f"FUNC:SOUR:STEP {number}:{kind}:{probe.key}?")
                # Ver 1.43: wrong type = ERROR4; nonexistent index = ERROR5.
                # Stop only on these explicit replies, never on timeout/empty data.
                if raw.upper() == "ERROR5":
                    if kind != "AC": raise CommunicationError("步骤探测结果矛盾，未确认整套方案。")
                    self.confirmed = Program(tuple(steps))
                    return self.confirmed
                if raw.upper() == "ERROR4": continue
                if raw.upper().startswith("ERROR"):
                    raise CommunicationError(f"STEP {number} 返回 {raw}，未把它当作方案结束。")
                step = self.read_step(number, kind, first=raw, first_key=probe.key)
                steps.append(step)
                self.driver.log(f"已读取 STEP {number} · {KIND_NAMES[kind]}")
                found = True
                break
            if not found: raise CommunicationError(f"STEP {number} 的类型无法识别，未确认整套方案。")
        self.confirmed = Program(tuple(steps))
        return self.confirmed

    def backup(self, program, folder=None):
        folder = Path(folder) if folder else backup_folder()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"TH9110_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
        program.save(path)
        self.last_backup = path
        self.driver.log(f"写入前方案备份：{path}")
        return path

    def read_all(self):
        """Read independent sections separately; a plan error must not lock settings."""
        self.idle()
        result = dict(mode=None, program=None, breakdown=None, test=None, env=None, errors={})
        def read(section, operation):
            if getattr(self.driver.connection, "failed", False):
                result["errors"][section] = "通信已失步，请断开后重新连接。"
                return
            try:
                result[section] = operation()
            except ActionCancelled:
                raise
            except Exception as error:
                result["errors"][section] = str(error)
                self.driver.log(f"读取{section}未完成：{error}")
        def mode():
            value = numeric(self.driver.query("FUNC:MODE?"))
            if value not in (0, 1): raise CommunicationError(f"工作模式无效：{value:g}")
            return int(value)
        read("mode", mode)
        if result["mode"] == 0: read("program", self.read_program)
        elif result["mode"] == 1: read("breakdown", self.read_breakdown)
        read("test", lambda: self.read_group("SYST:MEA", TEST_FIELDS))
        read("env", lambda: self.read_group("SYST:ENV", ENV_FIELDS))
        return result

    def prepare(self, page="SETUP"):
        self.idle()
        self.driver.write("*STOP")
        self.driver.write(f"DISP:PAGE {page}")
        actual = self.driver.query("DISP:PAGE?").upper()
        accepted = {"SYST", "SYSTEM"} if page in {"SYST", "SYSTEM"} else {page}
        if actual not in accepted:
            raise CommunicationError(f"未确认进入仪器 {page} 页面，仪器返回 {actual}。")

    def check_expected(self, expected):
        if expected is None: raise ValueError("请先读取整套仪器方案。")
        actual = self.read_program()
        if actual != expected:
            self.confirmed = None
            raise CommunicationError("仪器整套方案已改变，请重新读取并确认后再操作。")
        return actual

    def write_step(self, number, step, current_kind=None):
        self.idle()
        step.validate()
        prefix = f"FUNC:SOUR:STEP {number}:{step.kind}:"
        if current_kind is None:
            existing = self.read_program()
            if not 1 <= number <= len(existing.steps): raise ValueError("步骤不存在。")
            current_kind = existing.steps[number - 1].kind
        if current_kind != step.kind:
            # The manual's CAL example contains 19 positional tokens (including
            # its fixed zero before OSC capacitance). Keep that published shape;
            # use conservative staging values, then set every active field by
            # its named command. Never infer an applied type from a write alone.
            tokens = [str(tuple(KIND_NAMES).index(step.kind)), "50", "0", ".001", "0", "0", "0", "1", "0",
                      "0", "0", "0", "1", "0", "50", "200", "READY", "0", "1"]
            self.driver.write(f"FUNC:SOUR:STEP {number}:CAL " + " ".join(tokens))
            first = STEP_FIELDS[step.kind][0]
            reply = self.driver.query(prefix + first.key + "?")
            if reply.upper().startswith("ERROR"):
                raise CommunicationError(f"仪器未确认 STEP {number} 类型已切换为 {KIND_NAMES[step.kind]}：{reply}")
            first.parse(reply)
        fields = STEP_FIELDS[step.kind]
        if step.kind in {"AC", "DC", "IR"}:
            current_voltage = numeric(self.driver.query(prefix + "VOLT?"))
            if current_voltage == 0:
                # Native NEW/INS may create a 0 V placeholder. Initialize it
                # while stopped in SETUP, then apply the requested parameters.
                self.driver.verify(prefix + "VOLT", 50)
        if step.kind in {"AC", "DC"}:
            self.driver.verify(prefix + "LOWC", 0)
            current_limit = numeric(self.driver.query(prefix + "UPPC?"))
            # Keep an already accepted limit where possible. A fixed high
            # current range on Ver 1.43 rejects the model-wide minimum (.001).
            staging = min(current_limit, step.values["UPPC"]) if current_limit > 0 else step.values["UPPC"]
            self.driver.verify(prefix + "UPPC", f"{staging:g}")
            self.driver.verify(prefix + "VOLT", fields[0].format(step.values["VOLT"]))
        elif step.kind == "IR":
            self.driver.verify(prefix + "UPPR", 0)
            self.driver.verify(prefix + "VOLT", f"{step.values['VOLT']:g}")
        ordered = list(fields)
        if step.kind == "IR": ordered.sort(key=lambda field: field.key == "UPPR")
        for field in ordered:
            command = prefix + field.key
            text = field.format(step.values[field.key])
            if field.text:
                self.driver.write(command + " " + text)
                if self.driver.query(command + "?") != text:
                    raise CommunicationError(f"STEP {number} 的{field.label}回读不一致。")
            else:
                self.driver.write(command + " " + text)
                if field.parse(self.driver.query(command + "?")) != field.parse(step.values[field.key]):
                    raise CommunicationError(f"STEP {number} 的{field.label}回读不一致。")
        actual = self.read_step(number, step.kind)
        if actual != step: raise CommunicationError(f"STEP {number} 最终回读不一致。")

    def apply_program(self, program, expected, folder=None):
        program.validate()
        previous = self.check_expected(expected)
        self.backup(previous, folder)
        self.confirmed = None
        try:
            self.prepare()
            self.driver.write("FUNC:SOUR:STEP 1:NEW")
            fresh = self.read_program()
            if len(fresh.steps) != 1: raise CommunicationError("仪器新建后未返回唯一的 STEP 1，已停止写入。")
            for number, step in enumerate(program.steps, 1):
                if number > 1:
                    self.driver.write(f"FUNC:SOUR:STEP {number - 1}:INS")
                    fresh = self.read_program()
                    count = len(fresh.steps)
                    if count != number: raise CommunicationError("插入后的步骤数不符合预期，已停止写入。")
                self.write_step(number, step, current_kind=fresh.steps[number - 1].kind)
            actual = self.read_program()
            if actual != program: raise CommunicationError("整套方案回读不一致，禁止启动。")
            return actual
        except Exception:
            self.confirmed = None
            self.driver.confirmed = None
            raise

    def apply_step(self, number, step, expected, folder=None):
        step.validate()
        previous = self.check_expected(expected)
        if not 1 <= number <= len(previous.steps): raise ValueError("请先插入或新增该步骤，再写入整套方案。")
        self.backup(previous, folder)
        self.confirmed = None
        try:
            self.prepare()
            self.write_step(number, step, current_kind=previous.steps[number - 1].kind)
            desired = list(previous.steps)
            desired[number - 1] = step
            actual = self.read_program()
            if actual != Program(tuple(desired)): raise CommunicationError("写入步骤后整套方案不一致，禁止启动。")
            return actual
        except Exception:
            self.confirmed = None
            raise

    def delete_step(self, number, expected, folder=None):
        previous = self.check_expected(expected)
        if not 1 <= number <= len(previous.steps) or len(previous.steps) <= 1:
            raise ValueError("请保留至少一个步骤，并选择有效的 STEP。")
        self.backup(previous, folder)
        self.confirmed = None
        try:
            self.prepare()
            self.driver.write(f"FUNC:SOUR:STEP {number}:DEL")
            actual = self.read_program()
            if actual != Program(previous.steps[:number - 1] + previous.steps[number:]):
                raise CommunicationError("删除后方案回读不一致。")
            return actual
        except Exception:
            self.confirmed = None
            raise

    def read_group(self, prefix, fields):
        self.idle()
        values = {}
        for field in fields:
            raw = self.driver.query(f"{prefix}:{field.key}?")
            if raw.upper() == "ERROR2":
                values[field.key] = None
                self.driver.log(f"本设备未提供{field.label}查询，保留仪器当前设置。")
            else:
                values[field.key] = field.decode(raw)
        return values

    def apply_group(self, prefix, fields, requested, expected):
        self.idle()
        if set(requested) != {field.key for field in fields}: raise ValueError("设置参数不完整。")
        current = self.read_group(prefix, fields)
        if expected is None or current != expected: raise CommunicationError("仪器设置已改变，请重新读取。")
        values = {}
        for field in fields:
            if current[field.key] is None:
                if requested[field.key] is not None: raise ValueError(f"本设备未提供{field.label}，未写入。")
                values[field.key] = None
            else:
                values[field.key] = field.parse(requested[field.key])
        self.prepare("SYST")
        for field in fields:
            if current[field.key] == values[field.key]: continue
            command = f"{prefix}:{field.key}"
            value = field.format(values[field.key])
            self.driver.write(f"{command} {value}")
            actual = field.parse(self.driver.query(command + "?"))
            if actual != values[field.key]: raise CommunicationError(f"{field.label}回读不一致，已停止后续写入。")
        return self.read_group(prefix, fields)

    def read_breakdown(self):
        return self.read_group("FUNC:BREAK", BREAK_FIELDS)

    def validate_breakdown(self, values):
        parsed = {field.key: field.parse(values[field.key]) for field in BREAK_FIELDS}
        if parsed["VOLTE"] < parsed["VOLTS"]: raise ValueError("终止电压不能低于起始电压。")
        dc = parsed["MODE"] == 1
        maximum = (20 if parsed["VOLTS"] < 1500 else 25) if dc else 100
        precision = Decimal(".0001" if dc else ".001")
        if not 0 < parsed["UPPC"] <= maximum or parsed["LOWC"] > parsed["UPPC"]:
            raise ValueError(f"电流上下限不正确；此模式和电压范围内上限最多 {maximum:g} mA。")
        if any(Decimal(str(parsed[key])) % precision for key in ("UPPC", "LOWC")):
            raise ValueError("电流设置精度不符合当前 AC / DC 模式。")
        if parsed["ARC"] > (10 if dc else 20): raise ValueError("电弧限值超出当前模式范围。")
        return parsed

    def apply_breakdown(self, values, expected):
        parsed = self.validate_breakdown(values)
        current = self.read_breakdown()
        if expected is None or current != expected: raise CommunicationError("击穿参数已改变，请重新读取。")
        self.prepare()
        # Lower the current limits before changing AC/DC type or voltage range.
        self.driver.verify("FUNC:BREAK:LOWC", 0)
        staging = min(current["UPPC"], parsed["UPPC"]) if current["UPPC"] > 0 else parsed["UPPC"]
        self.driver.verify("FUNC:BREAK:UPPC", f"{staging:g}")
        keys = [field.key for field in BREAK_FIELDS]
        keys.remove("LOWC")
        keys.append("LOWC")
        if parsed["VOLTS"] > current["VOLTE"]:
            keys.remove("VOLTE")
            keys.insert(keys.index("VOLTS"), "VOLTE")
        for key in keys:
            field = next(field for field in BREAK_FIELDS if field.key == key)
            self.driver.write(f"FUNC:BREAK:{key} {field.format(parsed[key])}")
            if field.parse(self.driver.query(f"FUNC:BREAK:{key}?")) != parsed[key]:
                raise CommunicationError(f"击穿测试的{field.label}回读不一致。")
        actual = self.read_breakdown()
        if actual != parsed: raise CommunicationError("击穿参数最终回读不一致。")
        self.driver.write("FUNC:BREAK:SAVE")
        return actual

    def switch_mode(self, mode):
        if mode not in (0, 1): raise ValueError("工作模式无效。")
        self.prepare()
        self.confirmed = None
        self.driver.confirmed = None
        self.driver.verify("FUNC:MODE", mode)
        return int(numeric(self.driver.query("FUNC:MODE?")))

    def start(self, expected_program=None, expected_breakdown=None, expected_test=None, software_start=True):
        self.idle()
        mode = int(numeric(self.driver.query("FUNC:MODE?")))
        if mode == 0:
            if expected_program is None: raise ValueError("请先读取或写入整套方案。")
            expected_program.validate()
            self.check_expected(expected_program)
        elif mode == 1:
            if expected_breakdown is None: raise ValueError("请先读取或应用击穿参数。")
            self.validate_breakdown(expected_breakdown)
            if self.read_breakdown() != expected_breakdown: raise CommunicationError("击穿参数已改变，请重新读取。")
        else: raise CommunicationError("仪器工作模式无法识别，未启动。")
        current = self.read_group("SYST:MEA", TEST_FIELDS)
        if expected_test is None or current != expected_test: raise CommunicationError("测试设置已改变，请先读取测试设置。")
        for field in TEST_FIELDS:
            if current[field.key] is not None: field.parse(current[field.key])
        if software_start and current["TRGMODE"] != 2: raise ValueError("电脑启动需要在测试设置中选择“电脑 / 总线”触发并应用。")
        if not software_start and current["TRGMODE"] not in (0, 1): raise ValueError("本体 / 外部接收需选择本体按键或外部触发。")
        self.driver.write("*STOP")
        self.driver.verify("FETC:AUTO", "OFF")
        for line in self.driver.connection.read_results(): self.driver.log(f"启动前历史回传：{line}")
        if not software_start:
            self.driver.write("DISP:PAGE SETUP")
            if self.driver.query("DISP:PAGE?").upper() != "SETUP": raise CommunicationError("未确认进入准备页面。")
            self.driver.monitor_auto = True
            self.driver.active = True
            self.driver.verify("FETC:AUTO", "ON")
        self.driver.write("DISP:PAGE TEST")
        if self.driver.query("DISP:PAGE?").upper() != "TEST": raise CommunicationError("未确认进入测试页面。")
        self.driver.check_cancel()
        self.driver.active = True
        if software_start:
            self.driver.write("FUNC:START")
            self.driver.write("FETC?")

    def file_action(self, storage, action, name):
        self.idle()
        if storage not in {"MMEM", "USB"} or action not in {"LOAD", "SAVE", "DEL", "COPY"}:
            raise ValueError("文件操作无效。")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name): raise ValueError("仪器文件名请输入 1～64 个英文、数字、下划线或连字符。")
        self.driver.write("*STOP")
        if action == "LOAD": self.confirmed = self.driver.confirmed = None
        reply = self.driver.query(f"{storage}:{action} {name}")
        if reply.upper() != "OK": raise CommunicationError(f"仪器文件操作未成功：{reply}")
        if action == "LOAD":
            self.driver.write("*STOP")
            self.driver.write("DISP:PAGE SETUP")
        return reply

    def sample_os(self, number, expected):
        previous = self.check_expected(expected)
        if not 1 <= number <= len(previous.steps) or previous.steps[number - 1].kind != "OS":
            raise ValueError("请先将当前步骤的开短路 OSC 参数写入仪器。")
        self.backup(previous)
        self.prepare()
        self.confirmed = None
        self.driver.write(f"FUNC:SOUR:STEP {number}:OS:GET")
        return self.read_program()

    def clock(self, values=None):
        self.idle()
        if values is not None:
            day, moment = values
            if (not isinstance(day, date) or not isinstance(moment, time) or day.year < 2017
                    or moment.tzinfo is not None or moment.microsecond):
                raise ValueError("日期/时间无效，年份须为 2017～9999。")
            self.prepare("SYST")
            self.driver.write(f"SYST:ENV:DATE {day.year} {day.month} {day.day}")
            self.driver.write(f"SYST:ENV:TIME {moment.hour} {moment.minute} {moment.second}")
        result = []
        for command, cls in (("DATE", date), ("TIME", time)):
            raw = self.driver.query("SYST:ENV:" + command + "?")
            try: result.append(cls(*(int(part) for part in re.split(r"[,\s]+", raw.strip()))))
            except (ValueError, TypeError): raise CommunicationError(f"仪器{command}返回无效：{raw}")
        return tuple(result)
