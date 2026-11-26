"""Глубина кадра от дополнения ReShade (depth/ap_depth.cpp) через общую память Local\\ETS2AP_Depth.

Сырые значения буфера глубины 0..1 переводятся в метры по модели перспективы:
    прямой Z:     z = n·f / (f − d·(f − n))
    обратный Z:   z = n·f / (n + d·(f − n))
n и f подбираются калибровкой (tools/depth_calib.py) и хранятся в config.json.
"""

from __future__ import annotations

import ctypes as C
import mmap

import numpy as np

W, H = 480, 270
MAGIC = 0x50445041


class DepthShared(C.Structure):
    _pack_ = 8
    _fields_ = [("magic", C.c_uint32), ("version", C.c_uint32), ("seq", C.c_uint32),
                ("width", C.c_uint32), ("height", C.c_uint32), ("status", C.c_uint32),
                ("frame", C.c_uint64), ("qpc", C.c_uint64),
                ("backbuffer_w", C.c_uint32), ("backbuffer_h", C.c_uint32), ("_pad", C.c_uint32 * 6),
                ("depth", C.c_float * (W * H))]


class DepthReader:
    def __init__(self):
        self.mm = mmap.mmap(-1, C.sizeof(DepthShared), tagname="Local\\ETS2AP_Depth")
        self.sh = DepthShared.from_buffer(self.mm)
        self.last_frame = -1

    def ok(self) -> bool:
        return self.sh.magic == MAGIC and self.sh.status == 0 and self.sh.frame > 0

    def read(self) -> np.ndarray | None:
        """Сырая глубина (H, W) float32 или None."""
        if self.sh.magic != MAGIC:
            return None
        for _ in range(5):
            s1 = self.sh.seq
            if s1 & 1:
                continue
            a = np.frombuffer(self.sh.depth, dtype=np.float32).reshape(H, W).copy()
            if self.sh.seq == s1:
                self.last_frame = self.sh.frame
                return a
        return None


def to_meters(raw: np.ndarray, near: float, far: float, reversed_z: bool) -> np.ndarray:
    d = np.clip(raw.astype(np.float64), 1e-7, 1.0)
    if reversed_z:
        return near * far / (near + d * (far - near))
    return near * far / (far - d * (far - near))
