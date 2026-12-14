"""Local DHO4204 demo used to exercise the full SCPI and UI path."""

import math
import re
from io import BytesIO
from time import monotonic

from PIL import Image, ImageDraw

from .dho4204 import AUTO_ROLL_TIMEBASE, CHANNELS


class ScopeSimulator:
    def __init__(self):
        self.values = {
            ":TIM:MAIN:SCAL": ".0002", ":TRIG:MODE": "EDGE", ":TRIG:SWE": "AUTO",
            ":TIM:ROLL": "1", ":REC:WREC:ENAB": "0",
            ":TRIG:EDGE:SOUR": "CHAN1", ":TRIG:EDGE:SLOP": "POS", ":TRIG:EDGE:LEV": "0",
            ":WAV:SOUR": "CHAN1", ":WAV:MODE": "NORM", ":WAV:FORM": "ASC", ":WAV:POIN": "1000",
            ":WAV:STAR": "1", ":WAV:STOP": "1000", ":ACQ:MDEP": "20000",
        }
        for ch in CHANNELS:
            prefix = f":CHAN{ch}"
            self.values.update({f"{prefix}:DISP": str(int(ch <= 2)), f"{prefix}:SCAL": ".2",
                                f"{prefix}:OFFS": "0", f"{prefix}:COUP": "DC", f"{prefix}:PROB": "1"})
        self.state = "RUN"

    def query(self, command):
        if command == "*IDN?":
            return "RIGOL TECHNOLOGIES,DHO4204,SIM-DHO4204,1.0"
        if command == "*OPC?":
            return "1"
        if command == ":SYST:ERR?":
            return '0,"No error"'
        if command == ":TRIG:STAT?":
            state = self.state
            if state == "WAIT":
                self.state = "STOP"
            return state
        if command == ":WAV:PRE?":
            raw = self.values[":WAV:MODE"] == "RAW"
            points = int(self.values[":WAV:POIN"]) if raw else 1000
            step = float(self.values[":TIM:MAIN:SCAL"]) * 10 / points
            return f"2,{2 if raw else 0},{points},1,{step},{-points / 2 * step},0,1,0,0"
        if command == ":WAV:DATA?":
            raw = self.values[":WAV:MODE"] == "RAW"
            points = int(self.values[":WAV:POIN"]) if raw else 1000
            step = float(self.values[":TIM:MAIN:SCAL"]) * 10 / points
            ch = int(self.values[":WAV:SOUR"][-1])
            phase = (ch - 1) * math.pi / 4
            amplitude = .6 - ch * .1
            start = int(self.values[":WAV:STAR"]) - 1 if raw else 0
            end = int(self.values[":WAV:STOP"]) if raw else 1000
            return ",".join(f"{amplitude * math.sin(2 * math.pi * 1000 * (i - points / 2) * step + phase):.7g}"
                            for i in range(start, end))
        if match := re.fullmatch(r":MEAS:ITEM\? (\w+),CHAN([1-4])", command):
            peak = .6 - int(match[2]) * .1
            metrics = {"VPP": 2 * peak, "FREQ": 1000, "VRMS": peak / math.sqrt(2), "VAVG": 0, "PDUT": .5}
            return str(metrics[match[1]])
        return self.values[command[:-1] if command.endswith("?") else command]

    def write(self, command):
        key, _, argument = command.partition(" ")
        acquisition = {":RUN": "RUN", ":STOP": "STOP", ":AUTOSET": "AUTO"}
        if key == ":SING":
            roll = self.values[":TIM:ROLL"] == "1" and float(self.values[":TIM:MAIN:SCAL"]) >= AUTO_ROLL_TIMEBASE
            if not roll and self.values[":REC:WREC:ENAB"] == "0":
                self.values[":TRIG:SWE"] = "SING"
                self.state = "WAIT"
        elif key == ":TIM:MODE" and argument == "MAIN":
            self.values[":TIM:ROLL"] = "0"
        elif key in acquisition:
            self.state = acquisition[key]
        elif key in self.values:
            self.values[key] = argument
        else:
            raise ValueError(f"模拟模式不支持的命令：{command}")

    def query_block(self, command):
        if command != ":DISP:DATA? JPG":
            raise ValueError(f"模拟模式不支持的命令：{command}")
        image = Image.new("RGB", (1280, 800), "#101a26")
        draw = ImageDraw.Draw(image)
        draw.text((40, 24), "DHO4204   SIMULATION", fill="#c7d8e7")
        draw.text((1030, 24), self.state, fill="#a9e179")
        for column in range(11):
            x = 40 + 120 * column
            draw.line((x, 70, x, 730), fill="#334d63")
        for row in range(9):
            y = 70 + 82 * row
            draw.line((40, y, 1240, y), fill="#334d63")
        now = monotonic() if self.state != "STOP" else 0
        colors = ("#fbd55c", "#64e3f0", "#e69df9", "#88e794")
        for channel, color in zip(CHANNELS, colors):
            if self.values[f":CHAN{channel}:DISP"] != "1":
                continue
            phase = now * .6 + channel
            points = [(x, 400 + (channel - 1) * 82 - 105 * math.sin(x * .016 + phase))
                      for x in range(41, 1240, 2)]
            draw.line(points, fill=color, width=3)
        data = BytesIO()
        image.save(data, "JPEG", quality=90)
        return data.getvalue()

    def close(self):
        pass
