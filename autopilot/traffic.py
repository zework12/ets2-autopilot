"""Машины вокруг — точно, из памяти игры (плагин ets2la_plugin.dll, проект ETS2LA).

Плагин кладёт в общую память Local\\ETS2LATraffic до 39 машин: центр, поворот, размер,
скорость, ускорение, прицепы. Здесь — только чтение и пересчёт в оси нашего пути.
Разметка блока взята из открытого кода ETS2LA (ETS2LA.Game/SDK/Traffic.cs).
"""

from __future__ import annotations

import ctypes
import math
import struct
import time
from dataclasses import dataclass, field

NAME = "Local\\ETS2LATraffic"
SIZE = 6960
N_VEH = 40
VEH = 54 + 3 * 40           # машина + 3 прицепа

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenFileMappingW.restype = ctypes.c_void_p
_k32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
_k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
FILE_MAP_READ = 0x0004


@dataclass(slots=True)
class Car:
    id: int
    x: float
    y: float
    z: float
    q: tuple                 # (w, x, y, z)
    width: float
    height: float
    length: float
    speed: float             # м/с
    acc: float               # м/с²
    trailers: list = field(default_factory=list)   # [(x, z, длина, ширина, fx, fz)]

    @property
    def heading(self):
        """Единичный вектор «вперёд» в плоскости x–z. Кватернион лежит как (w, x, y, z);
        машины поворачиваются вокруг вертикали: угол = 2·atan2(y, w), вперёд = (−sin, −cos).
        Проверено по тому, куда машины реально едут."""
        w, _x, y, _z = self.q
        th = 2.0 * math.atan2(y, w)
        return -math.sin(th), -math.cos(th)


class Traffic:
    def __init__(self):
        self._h = None
        self._p = None
        self._t_open = 0.0
        self.cars: list[Car] = []
        self.t = 0.0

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
        return True

    def close(self):
        if self._p:
            _k32.UnmapViewOfFile(self._p)
        if self._h:
            _k32.CloseHandle(self._h)
        self._h = self._p = None

    def ok(self) -> bool:
        return self._open()

    def read(self) -> list[Car]:
        if not self._open():
            return []
        buf = ctypes.string_at(self._p, SIZE)
        cars = []
        for i in range(N_VEH):
            o = i * VEH
            x, y, z, qx, qy, qz, qw, w, hgt, ln, sp, ac = struct.unpack_from("<12f", buf, o)
            tc, vid = struct.unpack_from("<hh", buf, o + 48)
            if not (w > 0.3 and ln > 0.5) or not all(math.isfinite(v) for v in (x, z, sp)):
                continue
            if x == 0.0 and z == 0.0:
                continue
            c = Car(vid, x, y, z, (qx, qy, qz, qw), w, hgt, ln, sp, ac)
            for j in range(max(0, min(int(tc), 3))):
                to = o + 54 + j * 40
                tx, ty, tz, a, b, cc, d, tw, th, tl = struct.unpack_from("<10f", buf, to)
                if tw > 0.3 and tl > 0.5:
                    tr = Car(-1, tx, ty, tz, (a, b, cc, d), tw, th, tl, 0.0, 0.0)
                    fx, fz = tr.heading
                    c.trailers.append((tx, tz, tl, tw, fx, fz))
            cars.append(c)
        self.cars = cars
        self.t = time.time()
        return cars


# ---------------- машины относительно нашего пути
TRUCK_HALF_W = 1.3          # половина ширины тягача, м
FRONT = 2.0                 # от точки тягача в телеметрии до переднего бампера, м


@dataclass(slots=True)
class Rel:
    """Машина в осях нашего пути."""
    id: int
    s: float                # вдоль пути до её ближнего (заднего) края, м (− сзади нас)
    e: float                # вбок от середины нашего пути, м (+ справа)
    half_w: float
    v_long: float           # её скорость вдоль нашего пути, м/с (− встречная)
    v_lat: float            # боковая, м/с (+ вправо)
    acc: float
    length: float
    dy: float = 0.0         # выше (+) или ниже нас, м
    along: float = 1.0      # косинус угла между ней и нашим путём (1 — едет туда же)
    road_dy: bool = False   # dy считан от высоты нашей дороги в её точке (а не от кабины)


def relate(cars: list[Car], x: float, z: float, fx: float, fz: float, path, y: float = 0.0) -> list[Rel]:
    """Пересчитать машины в оси пути (path.xz, path.s). Сзади и далеко за путём — по прямой."""
    import numpy as np
    out = []
    xz = path.xz if path is not None and len(path.xz) > 2 else None
    for c in cars:
        boxes = [(c.x, c.z, c.length, c.width, *c.heading)] + list(c.trailers)
        best = None
        for (bx, bz, ln, w, hx, hz) in boxes:
            dx, dz = bx - x, bz - z
            fwd = dx * fx + dz * fz
            if fwd < -80 or fwd > 220 or abs(dx * -fz + dz * fx) > 40:
                break
            if xz is not None and fwd > 0:
                d2 = (xz[:, 0] - bx) ** 2 + (xz[:, 1] - bz) ** 2
                i = int(np.argmin(d2))
                j = min(i + 1, len(xz) - 1)
                k = max(j - 1, 0)
                tx, tz = xz[j] - xz[k]
                n = math.hypot(tx, tz) or 1.0
                tx, tz = tx / n, tz / n
                px, pz = bx - xz[i][0], bz - xz[i][1]
                s = float(path.s[i]) + px * tx + pz * tz
                e = px * -tz + pz * tx
                if i == len(xz) - 1 and s > float(path.s[-1]) + 5:
                    s = fwd
                    e = dx * -fz + dz * fx
                    tx, tz = fx, fz
            else:
                s, e, tx, tz = fwd, dx * -fz + dz * fx, fx, fz
            vl = c.speed * (hx * tx + hz * tz)
            vt = c.speed * (hx * -tz + hz * tx)
            # ближний край: если она впереди и едет с нами — её зад; если встречная — её перед
            s_near = s - ln / 2 * (1 if s > 0 else -1)
            # поперёк ширина: машина под углом занимает больше
            cosr = abs(hx * tx + hz * tz)
            half_w = 0.5 * (w * cosr + ln * math.sqrt(max(0.0, 1 - cosr * cosr)))
            r = Rel(c.id, s_near - (FRONT if s > 0 else 0.0), e, half_w, vl, vt, c.acc, ln,
                    c.y - y, hx * tx + hz * tz)
            if best is None or (r.s >= 0 and (best.s < 0 or r.s < best.s)):
                best = r
        if best is not None:
            out.append(best)
    return out


def pick_lead(rels: list[Rel], v: float, lane_dir: int = 0):
    """Машина, за которой ехать, с учётом того, куда она смещается.
    → (Rel, «влезает», «уходит из ряда, можно не тормозить») или (None, …)."""
    best, best_cut, leaving = None, False, []
    for r in rels:
        # чуть позади нашего носа (вровень с кабиной) — только если влезает к нам; иначе это сосед
        if r.s < -4.0 or r.s > 200.0:
            continue
        if r.s < -1.0 and not (r.v_lat * r.e < 0 and abs(r.v_lat) > 0.5):
            continue
        # вровень с нами (нос у нашего носа или позади) и медленнее нас — мы её обгоняем; тормозить
        # перед ней нельзя (12.11 01:01: на 119 км/ч «влезающая» на 89 — тормоз в пол). Влезет — сзади
        if r.s < 3.0 and abs(r.e) > 1.5 and r.v_long < v - 1.0:
            continue
        if r.v_long < -2.0:
            continue                                  # встречная
        # dy уже от высоты нашей дороги в её точке (если карта знает) — тогда допуск маленький
        dy_lim = (2.8 + 0.01 * max(r.s, 0.0)) if getattr(r, "road_dy", False) else 3.5 + 0.03 * max(r.s, 0.0)
        if abs(r.dy) > dy_lim:
            continue                                  # на мосту над нами или под нами
        if abs(r.along) < 0.6 and not (abs(r.dy) < 2.0 and r.s < 25.0):
            continue                                  # едет поперёк (по мосту, по развязке) — не наша
        lim = TRUCK_HALF_W + r.half_w - 0.15          # перекрываемся бортами
        closing = max(v - r.v_long, 0.5)
        t_reach = min(r.s / closing, 4.0)
        horizon = 1.5 if r.s <= 0 else min(1.5, t_reach)   # вровень с нами — смотрим на 1.5 с вперёд
        # боковая скорость считается относительно нашего пути; на перестроении путь идёт наискосок,
        # и соседняя машина «смещается» на 3–4 м/с (12.11 03:09: тормоз в пол на 128 км/ч от машины
        # через ряд). Настоящая машина перестраивается ≈0.5–1.5 м/с — больше не верим
        v_lat_c = max(-1.5, min(1.5, r.v_lat))
        e_pred = r.e + v_lat_c * horizon
        now_in = abs(r.e) < lim
        pred_in = abs(e_pred) < lim
        cut = False
        if now_in:
            # уходит из нашего ряда и успеет уйти, пока мы до неё доедем — не тормозим резко, но и не
            # бросаем: пока она на нашей полосе, держим за ней дистанцию мягко (11.11: на повороте
            # «уходящей» сочли машину, которая просто ехала по изгибу, — догнали её до 17 м)
            if r.v_lat * r.e > 0 and abs(r.v_lat) > 0.4:
                t_out = (lim - abs(r.e)) / abs(r.v_lat)
                if t_out < 0.7 * (r.s / closing) and r.s > 8.0:
                    leaving.append(r)
        elif (pred_in and abs(r.v_lat) > 0.3 and r.v_lat * r.e < 0 and r.along > 0.8 and r.v_long > 2.0
              and abs(r.e) < lim + 3.0):              # влезть может только из соседнего ряда
            # влезает только та, что едет примерно туда же, куда мы (не поперёк — та на развязке)
            cut = True                                # влезает к нам — видим заранее
        else:
            continue
        if best is None or r.s < best.s:
            best, best_cut = r, cut
    # ведущая «уходит» — тормозим перед ней только мягко (как перед влезающей)
    if best is not None and any(lv.id == best.id for lv in leaving):
        best_cut = True
    return best, best_cut, leaving


def side_busy(rels: list[Rel], v: float, side: int, lane_w: float = 3.6) -> str:
    """Можно ли перестроиться: side −1 влево, +1 вправо. '' — свободно."""
    for r in rels:
        e = r.e * side
        if not (lane_w - r.half_w - 1.6 < e < 1.5 * lane_w + r.half_w):
            continue
        if r.v_long < -2.0 or abs(r.dy) > 3.5 + 0.03 * abs(r.s) or abs(r.along) < 0.6:
            continue
        rel = r.v_long - v                            # + она быстрее нас
        if -r.length - 6.0 < r.s < 6.0:
            return "машина рядом"
        if r.s < 0 and rel > 0 and (-r.s) / rel < 3.5:
            return f"догоняет сзади {(-r.s):.0f} м"
        if r.s < 0 and -r.s < 10.0 + max(rel, 0.0) * 2:
            return "машина сзади близко"
        if r.s > 0 and rel < 0 and r.s / -rel < 3.0:
            return f"медленная впереди {r.s:.0f} м"
        if 0 < r.s < 12.0:
            return f"машина впереди {r.s:.0f} м"
    return ""
