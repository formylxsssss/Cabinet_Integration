"""Conservative setting-based estimates; never presented as measurements."""

from __future__ import annotations

from dataclasses import dataclass
import math
from time import monotonic

from .ata_l2b import gain_code


@dataclass(frozen=True)
class InputEstimate:
    settings: object
    checked_at: float
    input_vpp: float | None
    input_rms: float | None
    voltage_gain: float
    output_vpp: float | None
    output_rms: float | None
    monitor_vpp: float | None
    monitor_rms: float | None
    burst_seconds: float | None
    period: float | None
    duty: float | None
    blockers: tuple
    notes: tuple


def estimate_input(state, settings):
    settings.command()
    gain = settings.voltage * int(gain_code(settings.gain)) / 1000
    issues, notes = [], []
    vpp = rms = duration = period = duty = None
    try:
        amplitude, offset, frequency = float(state.amplitude), float(state.offset), float(state.frequency)
        if not all(math.isfinite(v) for v in (amplitude, offset, frequency)) or frequency <= 0:
            raise ValueError("无效数值")
        if state.load != "10000":
            issues.append("信号发生器负载显示必须为 10000 Ω，与功放输入匹配；否则回读幅度不代表此端接下的输入。")
        factors = {"SIN": 2 * math.sqrt(2), "SQU": 2, "RAMP": 2 * math.sqrt(3)}
        factor = factors.get(state.wave)
        if state.wave == "SQU" and (state.shape_percent is None or not math.isclose(float(state.shape_percent), 50)):
            factor = None
        if state.unit == "VPP":
            vpp = amplitude
            rms = vpp / factor if factor else None
        elif state.unit == "VRMS":
            rms = amplitude if factor else None
            vpp = amplitude * factor if factor else None
        elif state.unit == "DBM" and state.load == "10000" and factor:
            rms = math.sqrt(.001 * 10 ** (amplitude / 10) * 10000)
            vpp = rms * factor
        else:
            issues.append("当前幅度单位或负载不能可靠换算。")
        if factor is None:
            issues.append("此波形不能仅从设置可靠确定有效值/峰值及频谱，禁止启用；文件波形不能套用正弦波公式。")
        if offset != 0:
            issues.append("输入存在直流偏置；当前模型只核验零偏置交流信号，不能视为通过。")
        if state.mode not in {"CW", "BURS"}:
            issues.append("调制、扫频或门控模式不能按固定频率和幅度完成本次校验。")
        if rms is not None and (not math.isfinite(rms) or rms <= 0):
            raise ValueError("无效有效值")
        if vpp is not None and (not math.isfinite(vpp) or vpp <= 0):
            raise ValueError("无效峰峰值")
        if rms is not None and rms > 1 + 1e-9:
            issues.append(f"输入 {rms:.6g} Vrms 超过 1 Vrms 满幅参考，可能过驱动。")
        if vpp is not None and abs(offset) + vpp / 2 > math.sqrt(2) + 1e-9:
            issues.append("输入峰值超过正弦满幅参考 ±1.414 V，不能保证不削顶。")
        if factor:
            lo, hi = (40, 20000) if settings.band.startswith("低频") else (10000, 150000)
            if not lo <= frequency <= hi:
                issues.append(f"信号频率不在所选功放频段 {lo:g}～{hi:g} Hz 内。")
        if state.wave != "SIN":
            notes.append("非正弦波含谐波，理想线性估算不保证实际波形保真。")
        if state.mode == "BURS" and state.burst_source == "INT":
            cycles, period = float(state.burst_cycles), float(state.burst_period)
            if not all(math.isfinite(v) and v > 0 for v in (cycles, period)) or not cycles.is_integer():
                raise ValueError("脉冲串时序无效")
            duration = cycles / frequency
            duty = duration / period
            if duration > period + 1e-9:
                issues.append("脉冲串持续时间超过重复周期。")
        if settings.mode == "脉冲":
            if state.mode != "BURS" or state.burst_source != "INT" or duration is None:
                issues.append("功放脉冲模式要求可核验的内部触发 N 周期脉冲串；连续、外部/手动触发不能确认工作占空比。")
            elif state.wave != "SIN" or state.burst_phase is None or not math.isclose(float(state.burst_phase) % 360, 0, abs_tol=1e-6):
                issues.append("脉冲工况目前仅核验零偏置、零起始相位的正弦脉冲串，其他波形间歇电平未知。")
            elif duration > .1 + 1e-9 or period < 1 - 1e-9 or duty > .1 + 1e-9:
                issues.append("超出保守脉冲准入条件：单段≤100 ms、重复周期≥1 s、占空比≤10%。")
        if not state.enabled:
            notes.append("信号发生器当前输出关闭；以下为开启后的配置理想值，非当前实测值。")
        notes.append("Vrms 指发射段内有效值，不是含停顿的整周期平均。1 Vrms 是满幅参考，不是已核实的绝对损坏阈值。")
    except (ValueError, TypeError, OverflowError) as error:
        vpp = rms = duration = period = duty = None
        issues.append(f"参数不完整或无法换算：{error}")
    out_pp = vpp * gain if vpp is not None else None
    out_rms = rms * gain if rms is not None else None
    if out_rms is not None and out_rms > settings.voltage + 1e-8:
        issues.append("理想输出有效值超过所选电压档位；该数值只是线性外推，不能当作实际可输出值。")
    return InputEstimate(settings, monotonic(), vpp, rms, gain, out_pp, out_rms,
                         out_pp * .01 if out_pp is not None else None,
                         out_rms * .01 if out_rms is not None else None,
                         duration, period, duty, tuple(issues), tuple(notes))
