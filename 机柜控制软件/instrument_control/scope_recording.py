"""Save complete triggered acquisitions; never retain a partial acquisition."""

import codecs
import csv
from datetime import datetime
from io import StringIO
from pathlib import Path
from threading import Event

from .dho4204 import CaptureCancelled, CHANNELS
from .resources import registry


HEADER = "Batch,ReadTime,Channel,SampleIndex,Time_s,Voltage_V,TriggerStatus\r\n"


class ScopeRecording:
    def __init__(self, folder, simulation):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        prefix = "DHO4204_模拟完整波形" if simulation else "DHO4204_完整波形"
        self.path = Path(folder) / f"{prefix}_{stamp}.csv"
        self.batches = 0
        self.samples = 0
        self.stop_requested = Event()
        self.closed = False
        self.driver = None
        self.original_sweep = None
        self.progress = "准备自动完整保存"
        self.cleanup_error = None
        self.stream = self.path.open("xb", buffering=0)
        try:
            self.append_bytes(codecs.BOM_UTF8 + HEADER.encode("ascii"))
            registry.add(self.stream)
        except OSError:
            self.stream.close()
            raise

    def append_bytes(self, content):
        offset = self.stream.tell()
        try:
            if self.stream.write(content) != len(content):
                raise OSError("未能写入完整的一批数据，可能是磁盘空间不足。")
        except OSError:
            # Preserve completed batches if an interrupted write left a partial row.
            self.stream.truncate(offset)
            raise

    def begin(self, driver):
        if not any(driver.channel_on(channel) for channel in CHANNELS):
            raise ValueError("请先开启至少一个模拟通道。")
        self.original_sweep = driver.read_sweep()
        if self.original_sweep not in {"AUTO", "NORM", "SING"}:
            raise ValueError("无法确认当前触发方式，请重新读取示波器参数。")
        self.driver = driver
        driver.command("单次")
        self.progress = "等待触发完成"

    def request_stop(self):
        self.stop_requested.set()

    def sample(self, driver):
        if self.stop_requested.is_set():
            self.close()
            return self.batches, self.samples, 0
        offset = self.stream.tell()
        committed = False
        try:
            if driver.status() != "STOP":
                self.progress = "等待触发完成"
                return self.batches, self.samples, 0
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            batch = self.batches + 1
            count = 0
            for chunk in driver.memory_chunks(self.stop_requested.is_set):
                self.progress = f"保存第 {batch} 次 · CH{chunk.channel} · {chunk.start + len(chunk.values):,}/{chunk.total:,} 点"
                rows = StringIO(newline="")
                writer = csv.writer(rows)
                writer.writerows((batch, stamp, f"CH{chunk.channel}", chunk.start + index,
                                  chunk.origin + (chunk.start + index - chunk.reference) * chunk.increment,
                                  volts, "STOP") for index, volts in enumerate(chunk.values))
                self.append_bytes(rows.getvalue().encode("utf-8"))
                count += len(chunk.values)
            if self.stop_requested.is_set():
                raise CaptureCancelled()
            if not count:
                raise ValueError("未读取到完整内存波形，本次记录未保存。")
            self.batches = batch
            self.samples += count
            committed = True
            self.progress = f"第 {batch} 次完整保存完成，准备下一次"
            if self.stop_requested.is_set():
                self.close()
            else:
                driver.arm_single()
                self.progress = "等待下一次触发完成"
            return self.batches, self.samples, count
        except CaptureCancelled:
            self.stream.truncate(offset)
            self.stream.seek(offset)
            self.close()
            return self.batches, self.samples, 0
        except Exception:
            # Preserve earlier complete acquisitions even on a later channel/block failure.
            if not committed:
                self.stream.truncate(offset)
                self.stream.seek(offset)
            try:
                self.close()
            except Exception as exc:
                self.cleanup_error = str(exc)
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.driver:
                self.driver.command("停止")
                self.driver.write(f":TRIG:SWE {self.original_sweep}")
                self.driver.check_errors()
        finally:
            try: self.stream.close()
            finally: registry.remove(self.stream)
