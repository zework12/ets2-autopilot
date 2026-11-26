"""Описание префаба (.ppd, версия 25): узлы и траектории полос (nav curves) в своих координатах."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

_HDR = struct.Struct("<I11I12I")
_NODE = struct.Struct("<4I3f3f8i8i")
_CURVE = struct.Struct("<QI4B3f3f4f4ff4i4iIIiQI")
_TRIG = struct.Struct("<IQfffI3f2i")
_TOKEN_CHARS = "\0" + "0123456789abcdefghijklmnopqrstuvwxyz_"


def _token(v: int) -> str:
    s = ""
    while v:
        s += _TOKEN_CHARS[v % 38]
        v //= 38
    return s


@dataclass(slots=True)
class PpdNode:
    x: float
    y: float
    z: float
    dx: float
    dz: float
    inputs: list     # индексы кривых, въезжающих в префаб через этот узел
    outputs: list    # индексы кривых, выезжающих через этот узел


@dataclass(slots=True)
class PpdCurve:
    flags: int
    start: tuple     # (x, y, z)
    end: tuple
    start_dir: tuple # единичный вектор (x, z)
    end_dir: tuple
    length: float
    next: list
    prev: list
    semaphore: int
    traffic_rule: int


@dataclass(slots=True)
class Ppd:
    nodes: list
    curves: list
    parking: list = None   # зоны отдыха: [[(x, z), ...] многоугольник] в координатах префаба


def _quat_forward(w, x, y, z):
    # поворот вектора (0, 0, -1) кватернионом; нужна только плоскость x/z
    fx = -2.0 * (x * z + w * y)
    fz = -(1.0 - 2.0 * (x * x + y * y))
    n = math.hypot(fx, fz) or 1.0
    return fx / n, fz / n


def parse_ppd(data: bytes) -> Ppd:
    h = _HDR.unpack_from(data, 0)
    if h[0] != 25:
        raise ValueError(f"версия ppd {h[0]}, ожидалась 25")
    n_nodes, n_curves = h[1], h[2]
    off_nodes, off_curves = h[12], h[13]

    nodes = []
    for i in range(n_nodes):
        v = _NODE.unpack_from(data, off_nodes + i * _NODE.size)
        px, py, pz, dx, _dy, dz = v[4:10]
        n = math.hypot(dx, dz) or 1.0
        nodes.append(PpdNode(px, py, pz, dx / n, dz / n,
                             [c for c in v[10:18] if c >= 0], [c for c in v[18:26] if c >= 0]))

    curves = []
    for i in range(n_curves):
        v = _CURVE.unpack_from(data, off_curves + i * _CURVE.size)
        flags = v[1]
        sp, ep = v[6:9], v[9:12]
        sr, er = v[12:16], v[16:20]
        length = v[20]
        nxt = [c for c in v[21:25] if c >= 0][: v[29]]
        prv = [c for c in v[25:29] if c >= 0][: v[30]]
        curves.append(PpdCurve(flags, sp, ep, _quat_forward(*sr), _quat_forward(*er), length,
                               nxt, prv, v[31], v[32]))
    # триггеры «hud_parking» — зоны, где можно спать; точки связаны соседями в многоугольник
    n_tr, off_tr = h[9], h[12 + 9]
    trig = []
    for i in range(n_tr):
        v = _TRIG.unpack_from(data, off_tr + i * _TRIG.size)
        trig.append((_token(v[1]), v[6], v[8], v[9], v[10]))
    parking, seen = [], set()
    for i, t in enumerate(trig):
        if t[0] != "hud_parking" or i in seen:
            continue
        ring, j = [], i
        while j >= 0 and j < len(trig) and j not in seen:
            seen.add(j)
            ring.append((trig[j][1], trig[j][2]))
            nb = [k for k in trig[j][3:5] if k >= 0 and k not in seen]
            j = nb[0] if nb else -1
        if len(ring) >= 3:
            parking.append(ring)
    return Ppd(nodes, curves, parking)
