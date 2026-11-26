"""Камера игры — из памяти игры (плагин ets2la_plugin.dll, проект ETS2LA). Только чтение.

Плагин каждый кадр кладёт в общую память Local\\ETS2LACameraProps 128 байт:
угол обзора, положение камеры (в секторе карты 512×512 м + номер сектора), поворот
(кватернион w, x, y, z) и матрицу проекции. Разметка блока — из открытого кода ETS2LA
(ETS2LA.Game/SDK/Camera.cs); пересчёт мира на экран здесь свой.

Оси мира игры: x — восток, y — вверх, z — юг. Камера смотрит вдоль своей оси −z,
+x у неё вправо, +y вверх; кватернион поворачивает оси камеры в мир.
"""

from __future__ import annotations

import ctypes
import math
import struct
import time

NAME = "Local\\ETS2LACameraProps"
SIZE = 128
SECTOR = 512.0
REOPEN_S = 5.0              # как часто открывать блок памяти заново
NEAR = 1.0                  # ближе к камере не рисуем: деление на глубину разносит точки по экрану

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenFileMappingW.restype = ctypes.c_void_p
_k32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
_k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
FILE_MAP_READ = 0x0004


def _rotate(q, v):
    """Повернуть вектор v кватернионом q = (w, x, y, z)."""
    w, x, y, z = q
    vx, vy, vz = v
    # t = 2·(q_vec × v);  v' = v + w·t + q_vec × t
    tx, ty, tz = 2 * (y * vz - z * vy), 2 * (z * vx - x * vz), 2 * (x * vy - y * vx)
    return (vx + w * tx + (y * tz - z * ty), vy + w * ty + (z * tx - x * tz), vz + w * tz + (x * ty - y * tx))


class View:
    """Камера одного кадра: переводит точку мира в долю экрана."""
    __slots__ = ("x", "y", "z", "right", "up", "fwd", "px", "py")

    def __init__(self, x, y, z, q, px, py):
        self.x, self.y, self.z = x, y, z
        self.right = _rotate(q, (1.0, 0.0, 0.0))
        self.up = _rotate(q, (0.0, 1.0, 0.0))
        self.fwd = _rotate(q, (0.0, 0.0, -1.0))
        self.px, self.py = px, py          # 1/tg половины угла обзора: по ширине и по высоте

    def project(self, x: float, y: float, z: float):
        """(доля ширины, доля высоты, глубина м) — 0..1 внутри экрана; None — точка за камерой."""
        dx, dy, dz = x - self.x, y - self.y, z - self.z
        f = self.fwd
        depth = dx * f[0] + dy * f[1] + dz * f[2]
        if depth < NEAR:
            return None
        r, u = self.right, self.up
        nx = self.px * (dx * r[0] + dy * r[1] + dz * r[2]) / depth
        ny = self.py * (dx * u[0] + dy * u[1] + dz * u[2]) / depth
        return 0.5 + 0.5 * nx, 0.5 - 0.5 * ny, depth

    def clip_segment(self, a, b):
        """Отрезок мира a–b → два конца на экране (как project); часть за камерой отрезается.
        None — отрезок целиком за камерой."""
        f = self.fwd
        da = (a[0] - self.x) * f[0] + (a[1] - self.y) * f[1] + (a[2] - self.z) * f[2]
        db = (b[0] - self.x) * f[0] + (b[1] - self.y) * f[1] + (b[2] - self.z) * f[2]
        if da < NEAR and db < NEAR:
            return None
        if da < NEAR or db < NEAR:
            t = (NEAR + 1e-3 - da) / (db - da)
            m = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)
            a, b = (m, b) if da < NEAR else (a, m)
        pa, pb = self.project(*a), self.project(*b)
        return (pa, pb) if pa and pb else None


def parse(buf: bytes) -> View | None:
    """128 байт блока → View; None — блок пустой или в нём мусор."""
    v = struct.unpack_from("<4f2h27f", buf)
    px, py, pz = v[1], v[2], v[3]
    cx, cy = v[4], v[5]
    q = v[6:10]                             # w, x, y, z
    m = v[10:26]                            # матрица проекции построчно
    n = math.sqrt(sum(c * c for c in q))
    if not all(math.isfinite(c) for c in v[:26]) or not 0.9 < n < 1.1 or not (0.1 < m[0] < 20 and 0.1 < m[5] < 20):
        return None
    q = tuple(c / n for c in q)
    return View(px + cx * SECTOR, py, pz + cy * SECTOR, q, m[0], m[5])


class Camera:
    def __init__(self):
        self._h = None
        self._p = None
        self._t_open = 0.0
        self._t_fresh = 0.0

    def _open(self) -> bool:
        if self._p:
            return True
        if time.time() - self._t_open < 3.0:
            return False
        self._t_open = time.time()
        h = _k32.OpenFileMappingW(FILE_MAP_READ, False, NAME)
        if not h:
            return False
        p = _k32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, SIZE)
        if not p:
            _k32.CloseHandle(h)
            return False
        self._h, self._p = h, p
        self._t_fresh = time.time()
        return True

    def close(self):
        if self._p:
            _k32.UnmapViewOfFile(self._p)
        if self._h:
            _k32.CloseHandle(self._h)
        self._h = self._p = None

    def read(self) -> View | None:
        # игру могли перезапустить — тогда блок памяти у неё новый, а в старом застыл последний кадр
        if self._p and time.time() - self._t_fresh > REOPEN_S:
            self.close()
            self._t_open = 0.0
        if not self._open():
            return None
        try:
            return parse(ctypes.string_at(self._p, SIZE))
        except Exception:
            return None
