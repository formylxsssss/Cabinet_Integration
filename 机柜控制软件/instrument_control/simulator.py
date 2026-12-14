"""In-memory SCPI instrument used by the explicit simulation mode."""

import re

from .dg4202 import COUPLED_PARAMETERS, normalize_wave
from .modes import MODES


class Simulator:
    def __init__(self):
        self.channels = {
            channel: {
                "FUNC": "SIN", "FREQ": "1000", "VOLT": "0.1",
                "VOLT:OFFS": "0", "PHAS": "0", "VOLT:UNIT": "VPP",
                "LOAD": "INF", "OUTPUT": "OFF",
                "FUNC:SQU:DCYC": "50", "FUNC:RAMP:SYMM": "50", "PULS:DCYC": "50",
                "PULS:DEL": "0", "MOD:STAT": "OFF", "SWE:STAT": "OFF", "BURS:STAT": "OFF",
                "SYNC": "ON", "SYNC:POL": "POS",
                "MOD:TYPE": "AM", "BURS:MODE": "TRIG", "BURS:NCYC": "3", "BURS:INT:PER": "0.01",
                "BURS:PHAS": "0", "BURS:TDEL": "0",
                "FREQ:STAR": "100", "FREQ:STOP": "1000", "SWE:TIME": "1",
                "MOD:AM:INT:FREQ": "100", "MOD:FM:INT:FREQ": "100", "MOD:AM:DEPT": "50", "MOD:FM:DEV": "100",
            }
            for channel in (1, 2)
        }
        self.active_channel = 1
        self.errors = []
        for state in self.channels.values():
            for _, fields in MODES.values():
                for field in fields:
                    if field.choices:
                        state[field.command] = field.choices[0][0]
        self.base = "CH1"
        self.coupling = {key: {"STAT": "OFF", "DEV": "0"} for key in COUPLED_PARAMETERS}

    def query(self, command):
        if command == "*IDN?":
            return "RIGOL TECHNOLOGIES,DG4202,SIM-ONLY,1.0"
        if command == ":COUP:STAT?":
            return ",".join(f"{'PHASE' if key == 'PHAS' else key}:{item['STAT']}" for key, item in self.coupling.items())
        if command == ":COUPLING:CHANNEL:BASE?":
            return self.base
        if command.startswith(":COUP:"):
            _, _, key, setting = command.rstrip("?").split(":")
            return self.coupling[key][setting]
        if command == ":SYST:ERR?":
            return self.errors.pop(0) if self.errors else '0,"No Error"'
        number, key = self.decode(command.rstrip("?"))
        state = self.channels[number]
        if key == "PULS:WIDT":
            return str(float(state["PULS:DCYC"]) / 100 / float(state["FREQ"]))
        if key == "APPL":
            wave = state["FUNC"]
            frequency = "DEF" if wave == "NOIS" else state["FREQ"]
            phase = "DEF" if wave == "NOIS" else "0" if wave == "PULS" else state["PHAS"]
            return '"' + ",".join((wave, frequency, state["VOLT"], state["VOLT:OFFS"], phase)) + '"'
        return state[key]

    def write(self, command):
        key, _, value = command.partition(" ")
        if key == ":COUPLING:CHANNEL:BASE":
            self.base = value
            return
        if key == ":COUP:STAT":
            for item in self.coupling.values():
                item["STAT"] = value
            return
        if key.startswith(":COUP:"):
            _, _, name, setting = key.split(":")
            self.coupling[name][setting] = value
            self.follow_base(name)
            return
        if key == ":TRAC:DATA":
            self.channels[self.active_channel]["FUNC"] = "CUSTOM"
            return
        number, key = self.decode(key)
        state = self.channels[number]
        if key in state:
            state[key] = normalize_wave(value) if key == "FUNC" else value
            if f"CH{number}" == self.base:
                coupling = {"FREQ": "FREQ", "PHAS": "PHAS", "VOLT": "AMPL"}.get(key)
                if coupling:
                    self.follow_base(coupling)
        elif key not in {"NOIS:STAT", "POL", "FUNC:ARB:STEP", "PHAS:INIT", "BURS:TRIG", "SWE:TRIG"}:
            self.errors.append('-113,"Undefined header"')

    def follow_base(self, name):
        rule = self.coupling[name]
        if rule["STAT"] == "ON":
            key = "VOLT" if name == "AMPL" else name
            base = int(self.base[-1])
            value = float(self.channels[base][key]) + float(rule["DEV"])
            self.channels[3 - base][key] = str(value % 360 if name == "PHAS" else value)

    @staticmethod
    def decode(command):
        match = re.fullmatch(r":(?:SOUR|OUTP)([12])(?::(.+))?", command)
        if match is None:
            raise ValueError(f"不支持的模拟命令 {command}")
        return int(match[1]), match[2] or "OUTPUT"

    def close(self):
        pass
