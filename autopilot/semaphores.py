"""Светофоры и шлагбаумы (плагин ets2la_plugin.dll): где стоят и в каком состоянии.

Local\\ETS2LASemaphore — 40 записей по 48 байт: позиция (3×f32) внутри сектора, номер сектора
(2×i16, мир = позиция + (cx, 0, cz)·512), поворот (4×f32, (w, x, y, z)), тип (i32: 1 светофор,
2 шлагбаум), сколько осталось до смены (f32, с), состояние (i32), id (i32).
Разметка — из открытого кода ETS2LA (ETS2LA.Game/SDK/Semaphores.cs).
"""

from __future__ import annotations

import ctypes
import math
import struct
import time
from dataclasses import dataclass

NAME = "Local\\ETS2LASemaphore"
SIZE = 1920
N = 40

LIGHT, GATE = 1, 2
# светофор: 0 выкл, 1 жёлтый→красный, 2 красный, 4 жёлтый→зелёный, 8 зелёный, 32 спит (мигает)
L_OFF, L_TO_RED, L_RED, L_TO_GREEN, L_GREEN, L_SLEEP = 0, 1, 2, 4, 8, 32
# шлагбаум: 0 закрывается, 1 закрыт, 2 открывается, 3 открыт
G_CLOSING, G_CLOSED, G_OPENING, G_OPEN = 0, 1, 2, 3

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenFileMappingW.restype = ctypes.c_void_p
_k32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]


@dataclass(slots=True)
class Sem:
    id: int
    kind: int
    x: float
    y: float
    z: float
    fx: float           # куда «смотрит» (вперёд по повороту, в плоскости x–z)
    fz: float
    state: int
    left: float         # с до смены состояния

    @property
    def stop(self) -> bool:
        """Стоять перед ним."""
        if self.kind == GATE:
            return self.state in (G_CLOSING, G_CLOSED, G_OPENING)
        return self.state in (L_RED, L_TO_RED, L_TO_GREEN)


class Semaphores:
    def __init__(self):
        self._p = None
        self._t_open = 0.0

    def _open(self) -> bool:
        if self._p:
            return True
        if time.time() - self._t_open < 3.0:
            return False
        self._t_open = time.time()
        h = _k32.OpenFileMappingW(0x0004, False, NAME)
        if not h:
            return False
        p = _k32.MapViewOfFile(h, 0x0004, 0, 0, SIZE)
        if not p:
            return False
        self._p = p
        return True

    def read(self) -> list[Sem]:
        if not self._open():
            return []
        buf = ctypes.string_at(self._p, SIZE)
        out = []
        for i in range(N):
            o = i * 48
            x, y, z = struct.unpack_from("<3f", buf, o)
            cx, cz = struct.unpack_from("<2h", buf, o + 12)
            w, qx, qy, qz = struct.unpack_from("<4f", buf, o + 16)
            kind, = struct.unpack_from("<i", buf, o + 32)
            left, = struct.unpack_from("<f", buf, o + 36)
            state, sid = struct.unpack_from("<2i", buf, o + 40)
            if kind not in (LIGHT, GATE) or not all(math.isfinite(v) for v in (x, y, z)):
                continue
            th = 2.0 * math.atan2(qy, w)
            out.append(Sem(sid, kind, x + cx * 512.0, y, z + cz * 512.0, -math.sin(th), -math.cos(th),
                           state, left))
        return out


def ahead(sems: list[Sem], path, v: float):
    """Что на нашем пути впереди: (Sem, расстояние до стоп-линии, м) или (None, None).
    Шлагбаум — поперёк нашей полосы (до 4 м вбок от пути). Светофор — у дороги (до 9 м вбок),
    смотрит вдоль нашей дороги (не поперечной улицы). Ближайший."""
    import numpy as np
    if path is None or len(path.xz) < 3 or not sems:
        return None, None
    xz = path.xz
    best = None
    for s in sems:
        d2 = (xz[:, 0] - s.x) ** 2 + (xz[:, 1] - s.z) ** 2
        i = int(np.argmin(d2))
        if i == 0 or i >= len(xz) - 1:
            continue
        tx, tz = xz[i + 1] - xz[i - 1]
        n = math.hypot(tx, tz) or 1.0
        tx, tz = tx / n, tz / n
        px, pz = s.x - xz[i][0], s.z - xz[i][1]
        along = float(path.s[i]) + px * tx + pz * tz
        side = px * -tz + pz * tx
        if not (1.0 < along < 160.0):
            continue
        if s.kind == GATE:
            if abs(side) > 4.0:
                continue
            stop_at = along - 4.5             # перед стрелой шлагбаума
        else:
            # наш светофор «смотрит» по нашему ходу (по игре 12.11: +0.83…+0.92); встречный — против,
            # поперечной улицы — поперёк
            if abs(side) > 9.0 or (s.fx * tx + s.fz * tz) < 0.6:
                continue
            stop_at = along - 3.0             # у столба светофора
        if best is None or stop_at < best[1]:
            best = (s, stop_at)
    return best if best is not None else (None, None)
