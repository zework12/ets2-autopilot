"""Маршрут навигатора игры (плагин ets2la_plugin.dll): узлы карты по порядку до конца пути.

Local\\ETS2LARoute — до 6000 записей по 16 байт: uid узла (u64), расстояние до конца (f32),
время до конца (f32). Разметка — из открытого кода ETS2LA (ETS2LA.Game/SDK/Navigation.cs).
Так автопилот едет туда же, куда ведёт навигатор игры: к заказу, в мастерскую, на заправку,
в точку, которую поставил сам водитель.
"""

from __future__ import annotations

import ctypes
import struct
import time

NAME = "Local\\ETS2LARoute"
SIZE = 96000
N = 6000

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenFileMappingW.restype = ctypes.c_void_p
_k32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]


class NavRoute:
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

    def read(self) -> list[tuple[int, float]]:
        """[(uid узла, метров до конца)] по порядку от начала пути; [] — пути нет."""
        if not self._open():
            return []
        buf = ctypes.string_at(self._p, SIZE)
        out = []
        for i in range(N):
            uid, dist, _t = struct.unpack_from("<Qff", buf, i * 16)
            if uid == 0:
                break
            out.append((uid, dist))
        return out
