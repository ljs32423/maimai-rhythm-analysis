"""读取播放器的 PCM / IEEE 浮点键音，写入供 BASS 和 FFmpeg 读取的 16 位音轨。"""
from __future__ import annotations

import os
from pathlib import Path
import struct
import wave

import numpy as np


def read(path: Path | str) -> tuple[int, np.ndarray]:
    # Python 3.12 的 wave 只能读 PCM，部分 BREAK 键音是 44.1 kHz IEEE 浮点。
    # 按 RIFF 块长度定位，允许 fmt 与 data 之间带有 fact、LIST 等附加信息。
    with open(path, "rb") as stream:
        header = stream.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError(f"无法读取 WAV 文件 {path}")
        fmt = None
        while len(chunk := stream.read(8)) == 8:
            key, size = struct.unpack("<4sI", chunk)
            start = stream.tell()
            if key == b"fmt ":
                fmt = stream.read(min(size, 40))
            elif key == b"data" and fmt and len(fmt) >= 16:
                encoding, channels, rate, _, stride, bits = struct.unpack_from("<HHIIHH", fmt)
                if encoding == 0xfffe and len(fmt) >= 40:  # WAVE_FORMAT_EXTENSIBLE
                    encoding = struct.unpack_from("<I", fmt, 24)[0]
                dtype = {(1, 8): "u1", (1, 16): "<i2", (1, 24): "u1", (1, 32): "<i4",
                         (3, 32): "<f4", (3, 64): "<f8"}.get((encoding, bits))
                if (not dtype or not channels or not 0 < rate <= 768000
                        or stride != channels * (bits // 8) or not size or size % stride
                        or size > os.fstat(stream.fileno()).st_size - start):
                    break
                raw = stream.read(size)
                if len(raw) != size:
                    break
                samples = np.frombuffer(raw, dtype=dtype)
                if bits == 24:
                    # 左对齐到 32 位，按 int32 满量程归一化时振幅不变。
                    padded = np.zeros((len(samples) // 3, 4), dtype="u1")
                    padded[:, 1:] = samples.reshape(-1, 3)
                    samples = padded.view("<i4").ravel()
                return rate, samples if channels == 1 else samples.reshape(-1, channels)
            stream.seek(start + size + (size & 1))
    raise ValueError(f"不支持或不完整的 WAV 文件 {path}")


def write(path: Path | str, rate: int, samples: np.ndarray) -> None:
    if samples.dtype != np.int16 or samples.ndim not in (1, 2):
        raise ValueError("需要 16 位整数音频采样")
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1 if samples.ndim == 1 else samples.shape[1])
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(np.ascontiguousarray(samples))
