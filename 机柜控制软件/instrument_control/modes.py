"""DG4202 work modes exposed in the advanced settings dialog."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    command: str
    label: str
    minimum: float = 0
    maximum: float = float("inf")
    choices: tuple = ()


TRIGGERS = (("INT", "内部"), ("EXT", "外部"), ("MAN", "手动"))
SOURCES = TRIGGERS[:2]
MODES = {
    "CW": ("连续波", ()),
    "SWE": ("扫频", (
        Field("FREQ:STAR", "起始频率 (Hz)", 1e-6, 200e6),
        Field("FREQ:STOP", "终止频率 (Hz)", 1e-6, 200e6),
        Field("SWE:SPAC", "扫频方式", choices=(("LIN", "线性"), ("LOG", "对数"), ("STE", "步进"))),
        Field("SWE:TIME", "扫频时间 (s)", .001, 300),
        Field("SWE:TRIG:SOUR", "触发源", choices=TRIGGERS),
    )),
    "BURS": ("N 周期脉冲串", (
        Field("BURS:TRIG:SOUR", "触发源", choices=TRIGGERS),
        Field("BURS:NCYC", "循环数", 1, 1e6),
        Field("BURS:INT:PER", "内部触发周期 (s)", 1e-6),
    )),
    "AM": ("AM 调幅", (
        Field("MOD:AM:SOUR", "调制源", choices=SOURCES),
        Field("MOD:AM:INT:FREQ", "内部调制频率 (Hz)", .002, 50e3),
        Field("MOD:AM:DEPT", "调制深度 (%)", 0, 120),
    )),
    "FM": ("FM 调频", (
        Field("MOD:FM:SOUR", "调制源", choices=SOURCES),
        Field("MOD:FM:INT:FREQ", "内部调制频率 (Hz)", .002, 50e3),
        Field("MOD:FM:DEV", "频偏 (Hz)", 0),
    )),
}
