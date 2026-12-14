"""Identify supported serial SCPI devices using only *IDN?; never take control."""

from dataclasses import dataclass
import os
from pathlib import Path
import sys
from time import monotonic


@dataclass(frozen=True)
class SerialIdentity:
    port: str
    kind: str = ""
    model: str = ""
    baud: int = 0
    parity: str = "N"
    character_echo: bool = False
    reply: str = ""
    note: str = ""


def identify_reply(raw):
    for line in raw.decode("ascii", errors="replace").replace("\r", "\n").splitlines():
        fields = [part.strip() for part in line.split(",")]
        if len(fields) >= 3:
            maker, model = fields[:2]
            if maker.upper() in {"RIGOL", "RIGOL TECHNOLOGIES"} and model.upper() == "DP711" and len(fields) >= 4:
                return "power", model.upper(), line
            if maker.upper() == "TONGHUI" and model.upper() in {"TH9110", "TH9110A"}:
                return "safety", model.upper(), line
    return None


def linux_port_in_use(port):
    if not sys.platform.startswith("linux"):
        return False
    target = os.path.realpath(port)
    for process in Path("/proc").glob("[0-9]*"):
        if process.name == str(os.getpid()):
            continue
        try:
            for descriptor in process.joinpath("fd").iterdir():
                try:
                    if os.path.realpath(descriptor) == target:
                        return True
                except OSError:
                    pass
        except OSError:
            continue
    return False


def probe_idn(connection):
    # Optional per-character echo satisfies TH9110 RS232; ordinary DP711 SCPI
    # accumulates the same query until LF. A cable loopback alone is not an ID.
    received = bytearray()
    echo = True
    for byte in b"*IDN?\n":
        if connection.write(bytes([byte])) != 1:
            raise OSError("型号查询未完整发送。")
        deadline = monotonic() + .07
        echoed = False
        while monotonic() < deadline:
            chunk = connection.read(1)
            if chunk:
                received.extend(chunk)
                if chunk == bytes([byte]):
                    echoed = True
                    break
        echo = echo and echoed
    result = identify_reply(received)
    if result and received.endswith(b"\n"):
        return result, echo
    deadline = monotonic() + 1
    while monotonic() < deadline and len(received) < 4096:
        chunk = connection.read(max(1, min(getattr(connection, "in_waiting", 0), 4096 - len(received))))
        if chunk:
            received.extend(chunk)
            result = identify_reply(received)
            if result and received.endswith(b"\n"):
                return result, echo
    return identify_reply(received), echo


def discover_serial(ports, profiles, excluded=(), serial_factory=None, in_use=linux_port_in_use):
    if serial_factory is None:
        from serial import Serial
        serial_factory = Serial
    excluded = {os.path.realpath(port) for port in excluded}
    results = []
    profiles = tuple(dict.fromkeys((int(baud), parity) for baud, parity in profiles))
    for port in dict.fromkeys(ports):
        if os.path.realpath(port) in excluded or in_use(port):
            results.append(SerialIdentity(port, note="已连接、预留给功放或正在被使用，已跳过。"))
            continue
        matched, last_error = None, "未收到支持设备的型号应答；功放无型号查询，需人工选择。"
        for baud, parity in profiles:
            connection = None
            try:
                options = dict(baudrate=baud, parity=parity, bytesize=8, stopbits=1, timeout=.01,
                               write_timeout=1, xonxoff=False, rtscts=False, dsrdtr=False)
                if sys.platform.startswith("linux"):
                    options["exclusive"] = True
                connection = serial_factory(port, **options)
                if connection.read(1):
                    last_error = "端口已有数据流，未发送查询；请先停止其它程序的串口操作。"
                    break
                identity, echo = probe_idn(connection)
                if identity:
                    kind, model, reply = identity
                    matched = SerialIdentity(port, kind, model, baud, parity, echo, reply, "型号查询匹配；尚未连接。")
                    break
            except (OSError, ValueError) as error:
                last_error = f"无法识别：{error}"
                # Access/permission failure is not fixed by trying other speeds.
                if connection is None:
                    break
            finally:
                if connection is not None:
                    try:
                        connection.close()
                    except OSError as error:
                        matched = None
                        last_error = f"关闭探测会话失败：{error}"
        results.append(matched or SerialIdentity(port, note=last_error))
    return results
