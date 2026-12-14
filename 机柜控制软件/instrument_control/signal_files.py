"""Decode waveform files and prepare a DG4000 editable waveform."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import struct

from .dg4202 import read_samples


MAX_POINTS = 16384
MAX_FILE_BYTES = 64 * 1024 * 1024
RAW_TYPES = {
    "PCM 16位有符号": (2, "h", 32768, 0),
    "PCM 24位有符号": (3, None, 8388608, 0),
    "PCM 32位有符号": (4, "i", 2147483648, 0),
    "PCM 8位无符号": (1, "B", 128, 128),
    "Float32 (−1～1)": (4, "f", 1, 0),
    "Float64 (−1～1)": (8, "d", 1, 0),
    "DG4000 14位 DAC": (2, "H", 8191.5, 8191.5),
}


@dataclass(frozen=True)
class SignalFile:
    path: str
    points: tuple
    original_points: int
    sample_rate: float | None
    description: str

    @property
    def frequency(self):
        return self.sample_rate / self.original_points if self.sample_rate else None

    @property
    def duration(self):
        return self.original_points / self.sample_rate if self.sample_rate else None


def decode_samples(data, encoding, byte_order, channels, channel):
    size, code, scale, center = RAW_TYPES[encoding]
    if not data or len(data) % (size * channels):
        raise ValueError("数据长度与采样位宽和通道数不匹配，请检查 RAW 参数或文件是否完整。")
    prefix = "<" if byte_order == "little" else ">"
    if size == 3:
        samples = (int.from_bytes(data[index:index + 3], byte_order, signed=True)
                   for index in range((channel - 1) * size, len(data), size * channels))
    else:
        all_samples = struct.iter_unpack(prefix + code, data)
        samples = (value[0] for index, value in enumerate(all_samples) if index % channels == channel - 1)
    points = [(value - center) / scale for value in samples]
    if not all(math.isfinite(point) and -1 <= point <= 1 for point in points):
        raise ValueError("文件含非有限数值或超出编码范围的幅值。RAF 应为 0～16383 的 DAC 值，浮点采样应在 −1～+1 内。")
    return points


def wav_samples(data, channel):
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("请选择 RIFF/WAVE 格式文件。")
    declared = int.from_bytes(data[4:8], "little") + 8
    if declared > len(data):
        raise ValueError("WAV 文件不完整。")
    chunks = {}
    offset = 12
    while offset + 8 <= declared:
        name = data[offset:offset + 4]
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        start = offset + 8
        if start + size > declared:
            raise ValueError("WAV 数据块不完整。")
        chunks.setdefault(name, data[start:start + size])
        offset = start + size + size % 2
    fmt = chunks.get(b"fmt ", b"")
    if len(fmt) < 16 or b"data" not in chunks:
        raise ValueError("WAV 文件缺少格式或采样数据块。")
    tag, channels, rate, _, align, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag == 0xFFFE:
        if len(fmt) < 40 or int.from_bytes(fmt[16:18], "little") < 22:
            raise ValueError("WAV 扩展格式头不完整。")
        guid = fmt[24:40]
        if guid[4:] != bytes.fromhex("00001000800000aa00389b71"):
            raise ValueError("WAV 子格式不支持。")
        tag = int.from_bytes(guid[:4], "little")
        valid_bits = int.from_bytes(fmt[18:20], "little")
        if valid_bits not in {0, bits}:
            raise ValueError("WAV 的有效位数与容器位宽不同，请另存为标准 PCM WAV。")
    if not 1 <= channel <= channels or not rate:
        raise ValueError(f"WAV 共 {channels} 个声道，请选择 1～{channels}。")
    if tag == 1:
        names = {8: "PCM 8位无符号", 16: "PCM 16位有符号", 24: "PCM 24位有符号", 32: "PCM 32位有符号"}
    elif tag == 3:
        names = {32: "Float32 (−1～1)", 64: "Float64 (−1～1)"}
    else:
        raise ValueError("WAV 支持未压缩 PCM 或 IEEE Float。请将压缩音频另存为 PCM WAV。")
    if bits not in names or align != channels * (bits // 8):
        raise ValueError("WAV 采样位宽或声道排列不支持。")
    points = decode_samples(chunks[b"data"], names[bits], "little", channels, channel)
    return points, rate, f"WAV · {bits} 位 · 声道 {channel}/{channels}"


def prepare_points(points, resample):
    if len(points) < 2:
        raise ValueError("文件至少需要两个采样点。")
    if len(points) <= MAX_POINTS:
        return tuple(points)
    if not resample:
        raise ValueError(f"文件有 {len(points):,} 点，超出 16,384 点。可勾选重采样后重新预览。")
    # Preserve the complete interval and its repetition rate.
    result = []
    for index in range(MAX_POINTS):
        position = index * len(points) / MAX_POINTS
        before = int(position)
        weight = position - before
        after = min(before + 1, len(points) - 1)
        result.append(points[before] * (1 - weight) + points[after] * weight)
    return tuple(result)


def load_signal(path, *, encoding="PCM 16位有符号", byte_order="little", sample_rate=48000,
                channels=1, channel=1, resample=True):
    file = Path(path)
    if not 0 < file.stat().st_size <= MAX_FILE_BYTES:
        raise ValueError("请选择大小在 1 字节至 64 MB 之间的信号文件。")
    extension = file.suffix.lower()
    rate = None
    if extension in {".csv", ".txt"}:
        points = read_samples(path, max_points=None)
        description = f"{extension[1:].upper()} · 归一化幅值"
    elif extension == ".wav":
        points, rate, description = wav_samples(file.read_bytes(), channel)
    elif extension == ".raf":
        data = file.read_bytes()
        if len(data) >= 56 and data[4:6] == b"\x01\x00" and int.from_bytes(data[:4], "little") * 2 + 56 == len(data):
            raise ValueError("检测到其他 RIGOL 系列的带头 RAF。请转换为 DG4000 的无头 14位 DAC RAF 或 WAV。")
        points = decode_samples(data, "DG4000 14位 DAC", byte_order, 1, 1)
        if not 2 <= len(points) <= MAX_POINTS:
            raise ValueError("DG4000 RAF 应包含 2～16,384 个 14位 DAC 采样点，请检查文件来自的仪器系列。")
        description = "RAF · DG4000 无文件头 · 14位 DAC"
    elif extension == ".raw":
        if encoding not in RAW_TYPES or byte_order not in {"little", "big"}:
            raise ValueError("请选择 RAW 编码和字节序。")
        if not 1 <= channel <= channels <= 32:
            raise ValueError("RAW 通道数范围为 1～32，所选通道须在此范围内。")
        if not math.isfinite(sample_rate) or sample_rate <= 0:
            raise ValueError("RAW 采样率必须大于 0。")
        points = decode_samples(file.read_bytes(), encoding, byte_order, channels, channel)
        rate = sample_rate
        description = f"RAW · {encoding} · 通道 {channel}/{channels}"
    else:
        raise ValueError("请选择 RAW、RAF、WAV、CSV 或 TXT 文件。")
    prepared = prepare_points(points, resample)
    return SignalFile(str(file), prepared, len(points), rate, description)
