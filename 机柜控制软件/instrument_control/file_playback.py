"""Timing for one complete imported waveform and internal burst repetition."""

import math


def validate_playback(frequency, period):
    if not math.isfinite(frequency) or frequency <= 0:
        raise ValueError("整段波形频率必须大于 0。")
    duration = 1 / frequency
    if period is not None:
        if not math.isfinite(period) or period < duration + 1e-6:
            raise ValueError(f"播放间隔须至少为 {duration + 1e-6:.10g} s（单次播放时长 + 1 µs）。")
    return duration


def time_text(seconds):
    if seconds < .001:
        return f"{seconds * 1e6:.6g} µs"
    if seconds < 1:
        return f"{seconds * 1000:.6g} ms"
    return f"{seconds:.6g} s"


def playback_text(frequency, period):
    duration = validate_playback(frequency, period)
    if period is None:
        return f"连续循环 · 每段 {time_text(duration)} · 整段频率 {frequency:.8g} Hz"
    return (f"每 {time_text(period)} 开始播放一次 · 单次 {time_text(duration)}"
            f" · 等待 {time_text(period - duration)}")
