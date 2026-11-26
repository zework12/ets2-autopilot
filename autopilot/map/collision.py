"""Статичные препятствия двора из геометрии коллизии игры.

В .pmg (геометрия модели, версия 0x15) у префабов складов и у моделей карты есть части
коллизии — по ним игра считает удары: `collpart1`, `_colwalls`, `coll`… (части `_colslope` —
пол и пандусы, по ним ездят). Берём их треугольники, оставляем то, что торчит над полом двора
на 0.4…4.2 м (выше — навесы, под ними фура проходит), и рисуем «вид сверху» сеткой 0.25 м.
Замкнутые небольшие контуры (контейнер, будка, штабель) заливаем, большие (забор вокруг
всего двора) оставляем линией, иначе весь двор стал бы «занят».

Результат — список (залит?, точки [(x, z)]) в координатах мира.
"""

from __future__ import annotations

import math
import struct

import cv2
import numpy as np

from ..scs.ppd import _token

BAND_LO, BAND_HI = 0.4, 4.2      # высота над полом, м: ниже — бордюр, выше — навес
CELL = 0.25                      # сетка вида сверху, м
FILL_MAX = 400.0                 # заливаем замкнутые контуры до такой площади, м²
MIN_AREA = 0.15                  # мельче (столбик тоньше ~0.4 м) — всё равно оставляем линией


def _is_coll(name: str) -> bool:
    return "col" in name and "slope" not in name


def coll_tris(g: bytes | None) -> np.ndarray | None:
    """Треугольники частей коллизии модели (N, 3, 3) в её координатах; None — не .pmg 0x15/0x16."""
    if g is None or len(g) < 136 or g[0] not in (0x15, 0x16) or g[1:4] != b"gmP":
        return None
    n_piece, n_part = struct.unpack_from("<2i", g, 4)
    hdr = struct.unpack_from("<4i", g, 72)          # скелет, части, локаторы, куски
    out = []
    for i in range(n_part):
        tok, pc, pi = struct.unpack_from("<Q2i", g, hdr[1] + i * 24)
        if not pc or not _is_coll(_token(tok)):
            continue
        for k in range(pi, min(pi + pc, n_piece)):
            v = struct.unpack_from("<25i", g, hdr[3] + k * 100)
            nidx, nv, stride, posoff, idxoff = v[0], v[1], v[15], v[16], v[24]
            if nidx <= 0 or nv <= 0 or stride < 12 or nidx % 3:
                continue
            raw = np.frombuffer(g, np.uint8, stride * nv, posoff).reshape(nv, stride)
            V = raw[:, :12].copy().view(np.float32).reshape(nv, 3)
            I = np.frombuffer(g, np.uint16, nidx, idxoff).reshape(-1, 3)
            if int(I.max()) >= nv:
                continue
            out.append(V[I])
    if not out:
        return np.zeros((0, 3, 3), np.float32)
    return np.concatenate(out).astype(np.float64)


# припаркованные машины и прицепы, которые игра ставит по локаторам модели префаба
# (в коллизии префаба их нет): начало строки хукапа → (длина, ширина), м; точка — середина
PARKED = (("trailer.parked", 14.0, 2.6), ("van.parked", 6.0, 2.2), ("car.", 4.8, 2.0),
          ("truck.parked", 9.0, 2.6), ("bus.parked", 12.5, 2.6))


def parked_boxes(g: bytes | None) -> np.ndarray:
    """Прямоугольники припаркованных машин из локаторов .pmg: (N, 2, 3, 2) — по 2 треугольника
    вида сверху (x, z) в координатах модели."""
    out = []
    if g is None or len(g) < 136 or g[0] not in (0x15, 0x16) or g[1:4] != b"gmP":
        return np.zeros((0, 2, 3, 2))
    n_loc = struct.unpack_from("<i", g, 20)[0]
    hdr = struct.unpack_from("<6i", g, 72)          # …, локаторы, куски, строки, размер строк
    for i in range(n_loc):
        o = hdr[2] + i * 44
        px, _py, pz, _s, w, x, y, z = struct.unpack_from("<8f", g, o + 8)
        so = struct.unpack_from("<i", g, o + 40)[0]
        if not (0 <= so < hdr[5]):
            continue
        end = g.find(b"\0", hdr[4] + so, hdr[4] + hdr[5])
        s = g[hdr[4] + so: end].decode("latin1")
        if "parked" not in s:
            continue
        size = next(((L, W) for pre, L, W in PARKED if s.startswith(pre)), None)
        if size is None:
            continue
        fx, fz = -2.0 * (x * z + w * y), -(1.0 - 2.0 * (x * x + y * y))
        n = math.hypot(fx, fz) or 1.0
        fx, fz = fx / n, fz / n
        L, W = size[0] / 2, size[1] / 2
        c = [(px + fx * a - fz * b, pz + fz * a + fx * b) for a, b in ((L, W), (L, -W), (-L, -W), (-L, W))]
        out.append([[c[0], c[1], c[2]], [c[0], c[2], c[3]]])
    return np.asarray(out, dtype=float).reshape(-1, 2, 3, 2)


def locators(g: bytes | None) -> list[tuple[str, np.ndarray, float, tuple]]:
    """Локаторы .pmg: [(строка хукапа, позиция (3,), масштаб, кватернион (w, x, y, z))]."""
    out = []
    if g is None or len(g) < 136 or g[0] not in (0x15, 0x16) or g[1:4] != b"gmP":
        return out
    n_loc = struct.unpack_from("<i", g, 20)[0]
    hdr = struct.unpack_from("<6i", g, 72)
    for i in range(n_loc):
        o = hdr[2] + i * 44
        px, py, pz, s, w, x, y, z = struct.unpack_from("<8f", g, o + 8)
        so = struct.unpack_from("<i", g, o + 40)[0]
        if not (0 <= so < hdr[5]):
            continue
        end = g.find(b"\0", hdr[4] + so, hdr[4] + hdr[5])
        name = g[hdr[4] + so: end].decode("latin1")
        out.append((name, np.array([px, py, pz]), s or 1.0, (w, x, y, z)))
    return out


_BOX_TRI = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                     [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])


def pmc_tris(g: bytes | None) -> np.ndarray | None:
    """Коллизия .pmc (у моделей, которые префаб ставит по локаторам: контейнеры и т.п.) —
    коробки (тип 1: центр, кватернион (w, x, y, z), полные размеры) → треугольники (N, 3, 3).
    14.11–25.11: контейнеры двора tradeaux (Кассель) стоят по локаторам lod_model.cont_st,
    их коллизия только здесь — в препятствия не попадали. Берём первый вариант (у всех одинаково)."""
    if g is None or len(g) < 48:
        return None
    h = struct.unpack_from("<10i", g, 0)
    if h[0] != 6 or h[2] <= 0 or not (0 < h[8] < len(g)):
        return None
    offs = struct.unpack_from(f"<{h[2]}i", g, h[8])
    p, end = offs[0], (offs[1] if h[2] > 1 else len(g))
    out = []
    while p + 64 <= end:
        t, sz = struct.unpack_from("<2i", g, p)
        if sz <= 0 or p + sz > end:
            break
        if t == 1 and sz >= 64:
            f = struct.unpack_from("<16f", g, p)
            c = np.array(f[6:9])
            R = quat_matrix(f[9:13])
            hx, hy, hz = (abs(v) / 2.0 for v in f[13:16])
            corners = np.array([[-hx, -hy, -hz], [hx, -hy, -hz], [hx, hy, -hz], [-hx, hy, -hz],
                                [-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz]]) @ R.T + c
            out.append(corners[_BOX_TRI])
        p += sz
    if not out:
        return np.zeros((0, 3, 3))
    return np.concatenate(out).astype(np.float64)


def quat_matrix(q) -> np.ndarray:
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def band(tris: np.ndarray) -> np.ndarray:
    """Треугольники (x, h, z), h — высота над полом; оставить торчащие в полосе высот фуры."""
    if not len(tris):
        return tris
    h = tris[:, :, 1]
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ny = np.abs(n[:, 1]) / (np.linalg.norm(n, axis=1) + 1e-12)
    # пологие (земля, пандус, крыша): только если подняты целиком — крыша контейнера, платформа.
    # Иначе край огромного треугольника земли, чуть торчащий над полом, «перечёркивал» двор
    flat = ny > 0.8
    keep = np.where(flat, (h.min(1) > BAND_LO) & (h.max(1) < BAND_HI),
                    (h.max(1) > BAND_LO) & (h.min(1) < BAND_HI))
    return tris[keep]


def outlines(tris_xz: list[np.ndarray]) -> list[tuple[bool, np.ndarray]]:
    """Треугольники вида сверху (N, 3, 2) в мире → контуры препятствий [(залит, точки)]."""
    tris_xz = [t for t in tris_xz if len(t)]
    if not tris_xz:
        return []
    T = np.concatenate(tris_xz)
    lo = T.reshape(-1, 2).min(0) - 2.0
    hi = T.reshape(-1, 2).max(0) + 2.0
    W = int((hi[0] - lo[0]) / CELL) + 1
    H = int((hi[1] - lo[1]) / CELL) + 1
    if W * H > 40_000_000:          # больше ~1.5 км в сторону — что-то не так с данными
        return []
    mask = np.zeros((H, W), np.uint8)
    pix = ((T - lo) / CELL).round().astype(np.int32)          # (N, 3, 2): столбец = x, строка = z
    cv2.fillPoly(mask, list(pix), 255)
    for t in pix:                                             # отвесная стенка — линия в плане
        cv2.polylines(mask, [t], True, 255, 1)
    contours, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    if hier is None:
        return out
    hier = hier[0]
    for i, c in enumerate(contours):
        c = cv2.approxPolyDP(c, 1.2, True)                    # 0.3 м
        pts = c[:, 0, :].astype(np.float64) * CELL + lo
        if len(pts) < 2:
            continue
        outer = hier[i][3] < 0
        area = abs(cv2.contourArea(c)) * CELL * CELL
        # залить: внешний небольшой контур без дыр (контейнер, будка); у большого с дырой
        # (забор вокруг двора) — только линии, дыра (сам двор) свободна
        fill = outer and area <= FILL_MAX
        out.append((bool(fill), pts.astype(np.float32)))
    return out


def rasterize(obst, lo, nx: int, nz: int, cell: float) -> np.ndarray:
    """Маска препятствий (nx, nz) на сетке YardMap (ось 0 — x, ось 1 — z)."""
    mask = np.zeros((nz, nx), np.uint8)
    for fill, pts in obst:
        p = ((np.asarray(pts, dtype=np.float64) - lo) / cell).round().astype(np.int32)
        if fill and len(p) >= 3:
            cv2.fillPoly(mask, [p], 1)
        cv2.polylines(mask, [p], bool(fill) or len(p) > 2, 1, 1)
    return mask.T


def dist_field(mask_xz: np.ndarray, cell: float) -> np.ndarray:
    """Расстояние (м) от каждой клетки до ближайшей занятой; занятые — 0."""
    free = (mask_xz == 0).astype(np.uint8)
    if free.all():
        return np.full(mask_xz.shape, 1e3)
    d = cv2.distanceTransform(free, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return d.astype(np.float64) * cell


def poly_contains(pts: np.ndarray, x: float, z: float) -> bool:
    return cv2.pointPolygonTest(np.asarray(pts, np.float32).reshape(-1, 1, 2), (float(x), float(z)), False) >= 0


def poly_dist(pts: np.ndarray, x: float, z: float) -> float:
    return abs(cv2.pointPolygonTest(np.asarray(pts, np.float32).reshape(-1, 1, 2), (float(x), float(z)), True))


def yaw_of(q) -> float:
    w, x, y, z = q
    fx = -2.0 * (x * z + w * y)
    fz = -(1.0 - 2.0 * (x * x + y * y))
    return math.atan2(fz, fx)
