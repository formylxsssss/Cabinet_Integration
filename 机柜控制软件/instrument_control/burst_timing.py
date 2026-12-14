"""Timing of a finite N-cycle burst; hardware emits complete carrier cycles."""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class BurstTiming:
    frequency: float
    cycles: int
    duration: float
    period: float | None
    duty: float | None


def positive(value, label):
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{label}须为大于 0 的有限数值。") from None
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{label}须为大于 0 的有限数值。")
    return result


def calculate_burst(frequency, period, source, *, duration_ms=None, cycles=None):
    frequency = positive(frequency, "波形频率")
    if source not in {"INT", "EXT", "MAN"}:
        raise ValueError("请选择有效触发源。")
    if (duration_ms is None) == (cycles is None):
        raise ValueError("请按持续时长或循环数其中一种方式设置。")
    limit = 500000 if source == "INT" else 1000000
    if duration_ms is not None:
        count = positive(duration_ms, "脉冲持续时长") / 1000 * frequency
        if not math.isfinite(count) or count > limit + .5:
            raise ValueError(f"持续时长超出循环数上限 {limit}。")
        if count < 1 and not math.isclose(count, 1, rel_tol=1e-12):
            raise ValueError(f"持续时长不能短于一个完整周期（{1000 / frequency:.10g} ms）。")
        count = math.floor(count + .5)
    else:
        count = positive(cycles, "循环数")
        if not count.is_integer():
            raise ValueError("循环数必须为整数。")
    if not 1 <= count <= limit:
        raise ValueError(f"当前触发源的循环数范围为 1～{limit}。")
    duration = count / frequency
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("持续时长无法可靠换算，请检查波形频率。")
    if source != "INT":
        return BurstTiming(frequency, int(count), duration, None, None)
    period = positive(period, "重复周期")
    minimum = duration + 1e-6
    if period < minimum and not math.isclose(period, minimum, rel_tol=1e-12, abs_tol=1e-15):
        raise ValueError(f"重复周期至少为 {minimum:.12g} s（实际发射时长 + 1 µs），不能小于或等于发射时长。")
    return BurstTiming(frequency, int(count), duration, period, duration / period)
