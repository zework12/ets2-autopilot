"""Стоянка без дорожек (площадка у дороги, к которой нет полос в карте): заезд и выезд по свободному
месту тем же поиском, что во дворе склада (yard.hybrid_astar), только «двор» — прямоугольник вокруг
площадки и точки дороги с запасом 10 м. Зданий там в данных нет — едем шагом и недалеко (до 45 м).

12.11: у маршрута Вена → Суонси на 22 км обе стоянки оказались такими (у префаба 0 полос).
"""

from __future__ import annotations

import math

import numpy as np

from .yard import (COLOR_AREA, YardMap, densify, hybrid_astar, smooth, trailer_track)

APPROACH_MAX = 45.0      # дальше этого от дороги площадку не берём, м


def _inside(poly, x, z) -> bool:
    n = len(poly)
    ins = False
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        if (z1 > z) != (z2 > z):
            if x < x1 + (z - z1) * (x2 - x1) / (z2 - z1):
                ins = not ins
    return ins


def _edge_dist(poly, x, z) -> float:
    best = 1e9
    n = len(poly)
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        dx, dz = x2 - x1, z2 - z1
        L2 = dx * dx + dz * dz or 1.0
        t = max(0.0, min(1.0, ((x - x1) * dx + (z - z1) * dz) / L2))
        best = min(best, math.hypot(x - (x1 + t * dx), z - (z1 + t * dz)))
    return best


def approaches(m, poly, k: int = 4):
    """Ближайшие к площадке точки полос (по одной на участок, до k штук, ближние первыми):
    [(участок, индекс точки через 2 м, точка, направление, расстояние)]."""
    c = np.mean(np.asarray(poly, dtype=float), 0)
    per = {}
    for s in m.segs_near(float(c[0]), float(c[1]), 70.0):
        s = int(s)
        if m.no_truck[s]:
            continue
        pts, dirs = m.points(s, 2.0)
        for i, (p, d) in enumerate(zip(pts, dirs)):
            if _inside(poly, float(p[0]), float(p[1])):
                continue
            e = _edge_dist(poly, float(p[0]), float(p[1]))
            if e < APPROACH_MAX and (s not in per or e < per[s][4]):
                per[s] = (s, i, np.asarray(p, float), np.asarray(d, float), e)
    return sorted(per.values(), key=lambda a: a[4])[:k]


def approach(m, poly):
    """Ближайшая к площадке точка полосы (или None)."""
    a = approaches(m, poly, 1)
    return a[0] if a else None


def _area_yard(points, margin=10.0) -> dict:
    a = np.asarray(points, dtype=float)
    lo, hi = a.min(0) - margin, a.max(0) + margin
    ring = [(lo[0], lo[1]), (hi[0], lo[1]), (hi[0], hi[1]), (lo[0], hi[1])]
    return {"polys": [(COLOR_AREA << 16, ring)], "spawns": [], "gates": []}


def plan_in(poly, x, z, fx, fz, trailer_xz=None, trailer_len=0.0):
    """Путь от тягача (стоит на дороге у площадки) так, чтобы кабина встала внутри площадки."""
    P = np.asarray(poly, dtype=float)
    c = P.mean(0)
    yard = _area_yard(np.vstack([P, [[x, z]]] + ([np.asarray(trailer_xz)[None]] if trailer_xz is not None else [])))
    ignore = [(x, z)] + ([tuple(trailer_xz)] if trailer_xz is not None else [])
    ymap = YardMap(yard, ignore_xz=ignore, gate_xz=(x, z), gate_free=8.0)
    # длинная ось площадки — встать вдоль неё (любым концом)
    E = [(P[i], P[(i + 1) % len(P)]) for i in range(len(P))]
    a, b = max(E, key=lambda e: float(np.hypot(*(e[1] - e[0]))))
    ax = math.atan2(*(b - a)[::-1])
    start = (x, z, math.atan2(fz, fx))
    for radius, clear in ((10.0, 1.6), (8.0, 1.3)):
        for gh in (None, ax, ax + math.pi):
            raw = hybrid_astar(ymap, start, (float(c[0]), float(c[1]), gh), radius, clear=clear,
                               goal_tol=2.5, goal_ang=math.radians(25), max_iter=8000)
            if raw is None:
                continue
            path = smooth(densify(raw, 1.0), ymap, clear=clear - 0.3)
            if not _inside(poly, float(path[-1][0]), float(path[-1][1])):
                continue
            if len(path) > 90:
                continue                       # слишком далеко кружит — не туда
            return path, f"радиус {radius:.0f} м, путь {len(path)} м"
    return None, "не нашёл заезда на площадку"


def plan_out(poly, x, z, fx, fz, lane_xz, trailer_xz=None, trailer_len=0.0):
    """С площадки обратно на полосу lane_xz (точки полосы по ходу)."""
    P = np.asarray(poly, dtype=float)
    pts = [P, [[x, z]], np.asarray(lane_xz[:20], float)]
    if trailer_xz is not None:
        pts.append(np.asarray(trailer_xz, float)[None])
    yard = _area_yard(np.vstack(pts))
    lane_xz = np.asarray(lane_xz, float)
    ignore = [(x, z)] + ([tuple(trailer_xz)] if trailer_xz is not None else [])
    ymap = YardMap(yard, ignore_xz=ignore, gate_xz=tuple(lane_xz[0]), gate_free=8.0)
    k = min(len(lane_xz) - 2, 12)
    gd = lane_xz[k + 1] - lane_xz[k]
    goal = (float(lane_xz[k][0]), float(lane_xz[k][1]), math.atan2(gd[1], gd[0]))
    start = (x, z, math.atan2(fz, fx))
    for radius, clear in ((10.0, 1.6), (8.0, 1.3)):
        raw = hybrid_astar(ymap, start, goal, radius, clear=clear, max_iter=10000)
        if raw is None:
            continue
        path = smooth(densify(raw, 1.0), ymap, clear=clear - 0.3)
        if trailer_xz is not None and trailer_len > 0:
            tr = trailer_track(path, trailer_xz, trailer_len)
            if min([ymap.clearance(*q) for q in tr[8:]] or [9.9]) < 0.8:
                continue
        return np.concatenate([path, lane_xz[k + 1:]]), f"радиус {radius:.0f} м, путь {len(path)} м"
    return None, "не нашёл выезда с площадки на дорогу"


def lane_ahead(m, seg, i, length=70.0):
    """Точки полосы от точки i участка seg вперёд (через 1 м) на length метров."""
    pts, _ = m.points(seg, 1.0)
    i1 = min(int(i * 2), len(pts) - 1)          # индекс был по точкам через 2 м
    chunks = [pts[i1:]]
    total = len(pts) - i1
    cur = seg
    while total < length:
        su = m.successors(cur)
        if not su:
            break
        cur = su[0]
        p2, _ = m.points(cur, 1.0)
        chunks.append(p2[1:])
        total += len(p2)
    return np.concatenate(chunks)
