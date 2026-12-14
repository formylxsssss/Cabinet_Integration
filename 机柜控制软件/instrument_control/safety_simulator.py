"""TH9110 protocol demo, no physical outputs."""

from copy import deepcopy
import re

from .th9110 import FIELDS
from .th9110_program import BREAK_FIELDS, ENV_FIELDS, TEST_FIELDS, default_step


class SafetySimulator:
    @staticmethod
    def blank_step():
        # Captured from native TH9110 Ver 1.43 after STEP 1:NEW.
        return dict(default_step("AC").values, VOLT=0.0, UPPC=.5, LOWC=0.0, TTIM=3.0, RTIM=0.0, FTIM=0.0, ARC=0.0)

    def __init__(self):
        self.values = {"FUNC:MODE": "0", "DISP:PAGE": "TEST", "FETC:AUTO": "ON",
                       "SYST:MEA:TRGMODE": "0", "SYST:MEA:MEAMODE": "0", "SYST:MEA:AFTERFAIL": "2"}
        for prefix, fields in (("SYST:MEA", TEST_FIELDS), ("SYST:ENV", ENV_FIELDS), ("FUNC:BREAK", BREAK_FIELDS)):
            for field in fields:
                self.values.setdefault(prefix + ":" + field.key, str(field.default))
        self.values.update({"DISP:MODE": "0", "SYST:ENV:DATE": "2026,11,30", "SYST:ENV:TIME": "12,0,0"})
        self.steps = {(index, kind): {field.key: float(field.default) for field in FIELDS[kind]}
                      for index, kind in enumerate(("AC", "DC", "IR"), 1)}
        self.files = {"DEMO_" + kind: {(1, kind): {field.key: float(field.default) for field in FIELDS[kind]}}
                      for kind in FIELDS}
        self.commands = []
        self.external_files = {}
        self.file_states = {}
        self.running = False
        self.streaming = False
        self.cycle_mode = False
        self.result_template = []
        self.results = []
        self.closed = False

    def query(self, command):
        self.commands.append(command)
        if command == "*IDN?":
            return "Tonghui,TH9110,VerSIM1.0"
        if match := re.fullmatch(r"(MMEM|USB):(LOAD|SAVE|DEL|COPY) ([A-Za-z0-9_-]+)", command):
            storage, action, name = match.groups()
            files = self.files if storage == "MMEM" else self.external_files
            if action == "SAVE":
                files[name] = deepcopy(self.steps)
                self.file_states[(storage, name)] = deepcopy(self.values)
            elif name not in files:
                return "ERROR"
            elif action == "LOAD":
                self.steps = deepcopy(files[name])
                self.values.update(deepcopy(self.file_states.get((storage, name), {"FUNC:MODE": "0"})))
            elif action == "DEL":
                del files[name]
                self.file_states.pop((storage, name), None)
            else:
                target = self.external_files if storage == "MMEM" else self.files
                target[name] = deepcopy(files[name])
                other = "USB" if storage == "MMEM" else "MMEM"
                if (storage, name) in self.file_states:
                    self.file_states[(other, name)] = deepcopy(self.file_states[(storage, name)])
            return "OK"
        if match := re.fullmatch(r"FUNC:SOUR:STEP (\d+):(AC|DC|IR|PA|OS):(\w+)\?", command):
            number, kind, key = int(match[1]), match[2], match[3]
            if not any(index == number for index, _ in self.steps): return "ERROR5"
            values = self.steps.get((number, kind))
            if values is None: return "ERROR4"
            return str(values[key]) if key in values else "ERROR2"
        if command.endswith("?") and command[:-1] in self.values:
            return self.values[command[:-1]]
        raise ValueError(f"模拟 TH9110 不支持此查询：{command}")

    def write(self, command):
        self.commands.append(command)
        if command == "*STOP":
            self.running = False
            self.streaming = False
        elif command == "FUNC:START":
            self.running = True
            if self.values["FUNC:MODE"] == "1":
                count = int(float(self.values["FUNC:BREAK:STEP"]))
                start, end = (float(self.values["FUNC:BREAK:" + key]) for key in ("VOLTS", "VOLTE"))
                kind = "AC" if self.values["FUNC:BREAK:MODE"] == "0" else "DC"
                self.result_template = [f"STEP {i + 1}:{kind},{(start + (end - start) * i / max(1, count - 1))/1000:.3f},1.000e-4,PASS;" for i in range(count)]
            else:
                self.result_template = [f"STEP {step}:{kind},{values.get('VOLT', 0)/1000:.3f},"
                                       + ("1.000e-4" if kind in {"AC", "DC"} else "100.000") + ",PASS;"
                                       for (step, kind), values in sorted(self.steps.items())]
            mode = int(float(self.values["SYST:MEA:MEAMODE"]))
            repeats = max(1, int(float(self.values["SYST:MEA:RPTCNT"]))) if mode == 1 else 1
            self.cycle_mode = mode == 2
            self.results = self.result_template * repeats
        elif command == "FETC?":
            self.streaming = True
        elif match := re.fullmatch(r"FUNC:SOUR:STEP (\d+):(NEW|INS|DEL)", command):
            number, action = int(match[1]), match[2]
            if action == "NEW":
                self.steps = {(1, "AC"): self.blank_step()}
            elif action == "INS":
                if len(self.steps) >= 50 or not any(index == number for index, _ in self.steps):
                    raise ValueError("模拟仪器插入位置或步数错误")
                self.steps = {(index + (index > number), kind): values for (index, kind), values in self.steps.items()}
                self.steps[(number + 1, "AC")] = self.blank_step()
                self.steps = dict(sorted(self.steps.items()))
            elif len(self.steps) > 1:
                self.steps = {(index - (index > number), kind): values for (index, kind), values in self.steps.items() if index != number}
        elif match := re.fullmatch(r"FUNC:SOUR:STEP (\d+):OS:GET", command):
            self.steps[(int(match[1]), "OS")]["STAND"] = 1.234
        elif match := re.fullmatch(r"FUNC:SOUR:STEP (\d+):CAL (.+)", command):
            number, tokens = int(match[1]), match[2].split()
            if len(tokens) != 19: raise ValueError("模拟仪器 CAL 参数数目错误")
            kind = tuple(("AC", "DC", "IR", "PA", "OS"))[int(tokens[0])]
            self.steps = {pair: val for pair, val in self.steps.items() if pair[0] != number}
            self.steps[(number, kind)] = dict(default_step(kind).values)
            self.steps = dict(sorted(self.steps.items()))
        elif match := re.fullmatch(r"FUNC:SOUR:STEP (\d+):(AC|DC|IR|PA|OS):(\w+) (.+)", command):
            number, kind, key, value = int(match[1]), match[2], match[3], match[4]
            if (number, kind) not in self.steps:
                raise ValueError("模拟仪器步骤不存在或类型不匹配")
            self.steps[(number, kind)][key] = value if key == "MESSAGE" else float(value)
        elif command in {"FUNC:BREAK:SAVE", "SYST:ENV:KEYLOCK:UNLOCK"}:
            pass
        else:
            key, _, value = command.partition(" ")
            if key not in self.values:
                raise ValueError(f"模拟 TH9110 不支持此设置：{command}")
            self.values[key] = (value.replace(" ", ",") if key in {"SYST:ENV:DATE", "SYST:ENV:TIME"} else
                                "SYSTEM" if key == "DISP:PAGE" and value == "SYST" else value)
            if key == "FETC:AUTO": self.streaming = value.upper() in {"1", "ON"}

    def read_results(self):
        if self.streaming and self.running and self.cycle_mode and not self.results:
            self.results = list(self.result_template)
        if not self.streaming or not self.results:
            return []
        result = self.results.pop(0)
        if not self.results and not self.cycle_mode:
            self.running = False
        return [result]

    def close(self):
        self.closed = True
