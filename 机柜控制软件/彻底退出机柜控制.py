#!/usr/bin/env python3
"""Kylin/Linux: stop this user's cabinet application and its child processes.

Uses only the Python standard library. No sudo, pkill python, fuser or USB reset.
"""

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import sys
import time


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    started: str
    state: str
    args: tuple
    cwd: Path


def read_process(pid, proc=Path("/proc")):
    directory = proc / str(pid)
    if directory.stat().st_uid != os.getuid():
        return None
    stat = directory.joinpath("stat").read_text()
    fields = stat[stat.rfind(")") + 2:].split()
    args = tuple(part.decode("utf-8", "surrogateescape") for part in directory.joinpath("cmdline").read_bytes().split(b"\0") if part)
    try: cwd = directory.joinpath("cwd").resolve(strict=True)
    except OSError: cwd = Path("/")
    return Process(int(pid), int(fields[1]), fields[19], fields[0], args, cwd)


def snapshot():
    result = {}
    for directory in Path("/proc").glob("[0-9]*"):
        try:
            process = read_process(directory.name)
            if process is not None: result[process.pid] = process
        except (OSError, ValueError, IndexError): pass
    return result


def script_path(process):
    if not process.args:
        return None
    executable = Path(process.args[0]).name
    if not executable.startswith("python"):
        return None
    args = iter(process.args[1:])
    for arg in args:
        if arg in ("-c", "-m"): return None
        if arg in ("-X", "-W"):
            next(args, None)
            continue
        if arg.startswith("-"): continue
        path = Path(arg)
        return (process.cwd / path).resolve()
    return None


def matches(process, prefixes):
    path = script_path(process)
    if path is None or path.name not in {"启动器.py", "main.py", "示波器通信进程.py"}:
        return False
    if path.parent in prefixes:
        return True
    # Also find source copies installed/extracted elsewhere, but require the
    # product's own branding signature, not just a generic main.py filename.
    try:
        branding = path.parent / "instrument_control/branding.py"
        if branding.stat().st_size > 65536: return False
        text = branding.read_text(encoding="utf-8")
        return 'APP_ID = "td.cabinet.control"' in text and 'APP_NAME = "机柜控制"' in text
    except (OSError, UnicodeError): return False


def select_processes(processes, prefixes, protected):
    selected = {pid: item for pid, item in processes.items()
                if pid not in protected and item.state != "Z" and matches(item, prefixes)}
    while True:
        children = {pid: item for pid, item in processes.items()
                    if pid not in selected and pid not in protected and item.state != "Z" and item.parent in selected}
        if not children: return selected
        selected.update(children)


def alive(process):
    try:
        current = read_process(process.pid)
        return current is not None and current.started == process.started and current.state != "Z"
    except (OSError, ValueError, IndexError): return False


def signal_process(process, sig):
    # Re-check identity before every signal so a reused PID is not targeted.
    if alive(process):
        try: os.kill(process.pid, sig)
        except ProcessLookupError: pass


def stop(prefixes, list_only=False, grace=10):
    processes = snapshot()
    protected = {os.getpid()}
    parent = os.getppid()
    while parent in processes and parent not in protected:
        protected.add(parent)
        parent = processes[parent].parent
    selected = select_processes(processes, prefixes, protected)
    if not selected:
        print("未发现当前用户的机柜控制进程。")
        return 0
    for item in selected.values():
        print(f"PID {item.pid}: {' '.join(item.args)}")
    if list_only: return 0
    print("正在请求程序退出并释放连接…")
    for item in selected.values(): signal_process(item, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        # Retain known children even after their parent exits/reparents them.
        selected.update(select_processes(snapshot(), prefixes, protected))
        if not any(alive(item) for item in selected.values()): break
        time.sleep(.1)
    for item in selected.values(): signal_process(item, signal.SIGKILL)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and any(alive(item) for item in selected.values()): time.sleep(.05)
    remaining = [str(item.pid) for item in selected.values() if alive(item)]
    if remaining:
        print("仍有进程未退出：" + ", ".join(remaining) + "。可能处于内核等待状态，请保存日志并检查 USB 连接。")
        return 1
    print("机柜控制相关进程已结束，操作系统已回收这些进程持有的串口、USB、文件和管道句柄。")
    print("设备输出和面板远程状态以仪器本体为准；本工具不复位仪器。")
    return 0


def main():
    if not sys.platform.startswith("linux"):
        raise SystemExit("本工具用于麒麟 / Linux。")
    if os.geteuid() == 0:
        raise SystemExit("请用运行机柜控制的桌面用户执行，不要加 sudo。")
    parser = argparse.ArgumentParser(description="彻底退出当前用户的机柜控制及通信子进程")
    parser.add_argument("--prefix", type=Path, action="append", help="其它安装目录，可重复指定")
    parser.add_argument("--list", action="store_true", help="仅列出匹配进程，不结束")
    parser.add_argument("--grace", type=float, default=10, help="强制结束前的等待秒数，默认 10")
    options = parser.parse_args()
    if not 0 <= options.grace <= 60: parser.error("等待时间应为 0～60 秒。")
    prefixes = {path.expanduser().resolve() for path in (options.prefix or [])}
    prefixes.add((Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "td-cabinet").resolve())
    return stop(prefixes, options.list, options.grace)


if __name__ == "__main__":
    raise SystemExit(main())
