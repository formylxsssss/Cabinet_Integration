"""Explicit DP711 demo. Measurements model a 100-ohm load, not real hardware."""

from .dp711 import PowerSettings, PowerSystemSettings


class PowerSimulator:
    def __init__(self, hires=False, timer=False):
        self.settings = PowerSettings(0, 5, 32, 5.3, False, False)
        self.hires = hires
        self.has_timer = timer
        self.timer_on = False
        self.output = False
        self.ovp_tripped = False
        self.ocp_tripped = False
        self.commands = []
        self.errors = []
        self.closed = False
        self.memory = {}
        self.system = PowerSystemSettings("DEFAULT", True, False, 50)

    def query(self, command):
        self.commands.append(command)
        settings = self.settings
        if command == "*IDN?":
            return "RIGOL TECHNOLOGIES,DP711,SIM-DP711,1.0"
        if command == "*OPT?":
            return f"0,{'DP7-TIMER' if self.has_timer else '0'},{'DP7-HIRES' if self.hires else '0'}"
        if command == ":SYST:ERR?":
            return self.errors.pop(0) if self.errors else '0,"No error"'
        if command == ":APPL? CH1":
            return f"{settings.voltage:g},{settings.current:g}"
        if command.startswith((":MEM:VAL? ", ":MEM:LOCK? ")):
            key, _, address = command.partition(" ")
            item = self.memory.get(address)
            if key == ":MEM:VAL?":
                return "YES" if item else "NO"
            if item is None:
                self.errors.append('-256,"File not found"')
                return "NO"
            return "YES" if item[0] else "NO"
        if command == ":SYST:POWE?":
            return self.system.power_on
        if command == ":SYST:BEEP?":
            return "ON" if self.system.beeper else "OFF"
        if command == ":SYST:SAV?":
            return "ON" if self.system.saver else "OFF"
        if command == ":SYST:BRIG?":
            return str(self.system.brightness)
        if command == ":TIME?":
            if not self.has_timer:
                raise ValueError("未安装定时选件，不应查询定时状态。")
            return "ON" if self.timer_on else "OFF"
        if command == ":MEAS:ALL? CH1":
            current = min(settings.voltage / 100, settings.current) if self.output else 0
            voltage = current * 100 if self.output else 0
            return f"{voltage:g},{current:g},{voltage*current:g}"
        if command == ":OUTP:MODE? CH1":
            return "CC" if self.output and settings.voltage / 100 > settings.current else "CV"
        responses = {":OUTP? CH1": self.output, ":OUTP:OVP? CH1": settings.ovp_enabled,
                     ":OUTP:OCP? CH1": settings.ocp_enabled,
                     ":OUTP:OVP:ALAR? CH1": self.ovp_tripped, ":OUTP:OCP:ALAR? CH1": self.ocp_tripped}
        if command in responses:
            return "ON" if responses[command] else "OFF"
        if command == ":OUTP:OVP:VAL? CH1":
            return str(settings.ovp)
        if command == ":OUTP:OCP:VAL? CH1":
            return str(settings.ocp)
        raise ValueError(f"DP711 模拟设备不支持指令：{command}")

    def write(self, command):
        from dataclasses import replace

        self.commands.append(command)
        key, _, value = command.partition(" ")
        value = value[4:] if value.startswith("CH1,") else value
        if key.startswith(":MEM:"):
            parts = value.split(",")
            address = ",".join(parts[:2])
            item = self.memory.get(address)
            if key == ":MEM:STOR":
                if item and item[0]:
                    self.errors.append('-256,"File locked"')
                else:
                    self.memory[address] = (False, self.settings, self.system, self.output, self.timer_on)
            elif not item:
                self.errors.append('-256,"File not found"')
            elif key == ":MEM:LOCK":
                self.memory[address] = (parts[2] == "ON", *item[1:])
            elif key == ":MEM:DEL":
                if item[0]:
                    self.errors.append('-256,"File locked"')
                else:
                    del self.memory[address]
            elif key == ":MEM:LOAD":
                if parts[0] == "RSF":
                    _, self.settings, self.system, self.output, self.timer_on = item
                # Timer parameter editing is outside this simulator's scope.
            else:
                raise ValueError(f"DP711 模拟设备不支持指令：{command}")
        elif key == ":SYST:POWE":
            self.system = replace(self.system, power_on=value)
        elif key == ":SYST:BEEP":
            self.system = replace(self.system, beeper=value == "ON")
        elif key == ":SYST:SAV":
            self.system = replace(self.system, saver=value == "ON")
        elif key == ":SYST:BRIG":
            self.system = replace(self.system, brightness=int(value))
        elif key == ":APPL":
            voltage, current = (float(item) for item in value.split(","))
            self.settings = replace(self.settings, voltage=voltage, current=current)
        elif key in {":OUTP:OVP:VAL", ":OUTP:OCP:VAL"}:
            self.settings = replace(self.settings, **{"ovp" if "OVP" in key else "ocp": float(value)})
        elif key in {":OUTP:OVP", ":OUTP:OCP"}:
            self.settings = replace(self.settings, **{"ovp_enabled" if "OVP" in key else "ocp_enabled": value == "ON"})
        elif key == ":OUTP":
            self.output = value == "ON" and not (self.ovp_tripped or self.ocp_tripped)
        elif key == ":OUTP:OVP:CLEAR":
            self.ovp_tripped = False
        elif key == ":OUTP:OCP:CLEAR":
            self.ocp_tripped = False
        elif key == ":TIME" and self.has_timer:
            self.timer_on = value == "ON"
        elif key != ":SYST:LOC":
            raise ValueError(f"DP711 模拟设备不支持指令：{command}")

    def close(self):
        self.closed = True
