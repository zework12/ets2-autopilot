"""Двор компании: путь от места, где стоит тягач, к воротам и дальше на полосу дороги.

Дорожек внутри двора в файлах игры нет, поэтому путь ищем сами — гибридным A* (как у
роботакси на парковках): состояние (x, z, курс), ходы — дуги по 3 м с радиусом не меньше,
чем может повернуть фура с прицепом. Препятствия — контуры зданий/площадок с карты префаба
(map points), граница двора — его внешний контур. Задним ходом не ездим.

После поиска прогоняем прицеп по пути (модель «тягач тянет точку сцепки»): прицеп срезает
повороты внутрь, и если он задевает контур — ищем с большим радиусом.
"""

from __future__ import annotations

import heapq
import threading
import time
import math

import numpy as np

COLOR_AREA = 0x2      # цвет контура (биты 16–19 флагов): 2 — площадка двора, 4 — здания и разметка
COLOR_BUILDING = 0x4


def _color(fl: int) -> int:
    return (fl >> 16) & 0xF


def area_colors(yard: dict) -> set:
    """Какими цветами в этом дворе нарисована сама площадка. Обычно 2, но бывает 3 и 0
    (12.11, Вена euroacres: площадка цвета 3 считалась зданием, фура «стояла внутри дома»).
    Площадка — самый большой контур, внутри которого лежат точки двора (места, ворота рядом)."""
    c = yard.get("_area_colors")
    if c is not None:
        return c
    out = {COLOR_AREA}
    pts = [(sp[1], sp[2]) for sp in yard.get("spawns", ())]
    best = None
    for fl, r in yard.get("polys", ()):
        p = np.asarray(r, dtype=float)
        if len(p) < 3 or _color(fl) >= 4:          # 4, 5, 8, 9 — здания и разметка, не площадка
            continue
        a = _area(p)
        inside = sum(point_in_poly(p, x, z) for x, z in pts) if pts else 0
        if pts and inside < 0.6 * len(pts):
            continue
        if best is None or a > best[0]:
            best = (a, _color(fl))
    if best is not None:
        out.add(best[1])
    yard["_area_colors"] = out
    return out


def point_in_poly(poly: np.ndarray, x: float, z: float) -> bool:
    ins = False
    n = len(poly)
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        if (z1 > z) != (z2 > z):
            if x < x1 + (z - z1) * (x2 - x1) / (z2 - z1):
                ins = not ins
    return ins


def dist_to_poly_edge(poly: np.ndarray, x: float, z: float) -> float:
    a = poly
    b = np.roll(poly, -1, axis=0)
    d = b - a
    L2 = (d ** 2).sum(1)
    L2[L2 == 0] = 1.0
    t = np.clip(((x - a[:, 0]) * d[:, 0] + (z - a[:, 1]) * d[:, 1]) / L2, 0, 1)
    px = a[:, 0] + t * d[:, 0]
    pz = a[:, 1] + t * d[:, 1]
    return float(np.min(np.hypot(px - x, pz - z)))


class YardMap:
    """Препятствия двора как сетка «расстояние до ближайшего препятствия» (м)."""

    CELL = 0.5

    def __init__(self, yard: dict, ignore_xz=(), gate_xz=None, gate_free=14.0, free_xz=(), bays=()):
        """bays — карманы мест разгрузки [(T, hd, back, front, half)]: прямоугольник вдоль оси места
        (T — точка места, hd — куда смотрит передок прицепа, back/front — м назад/вперёд от T,
        half — полуширина). У рамп контуры карты (рисунок навигатора) накрывают само место —
        внутри кармана считаем только настоящую коллизию (obst), а за задним бортом ставим стенку."""
        polys = [(fl, np.array(r, dtype=float)) for fl, r in yard["polys"]]
        acol = area_colors(yard)
        # контуры, внутри которых лежат эти точки, не препятствия (разметка своего места разгрузки)
        if len(free_xz):
            polys = [(fl, p) for fl, p in polys
                     if _color(fl) in acol or not any(point_in_poly(p, fx_, fz_) for fx_, fz_ in free_xz)]
        outer = [p for fl, p in polys if _color(fl) in acol]
        self.outer = max(outer, key=lambda p: _area(p)) if outer else None
        obst = []
        self.soft = []      # контуры, в которые мы уже «влезли» (неточность контура): глубже не заезжать
        for fl, p in polys:
            if _color(fl) in acol:
                continue
            inside = [dist_to_poly_edge(p, x, z) for x, z in ignore_xz if point_in_poly(p, x, z)]
            if inside:
                self.soft.append((p, max(inside) + 0.8))   # +0.8: шаг сетки 0.5 м
                continue
            if _area(p) < 4.0:
                continue
            obst.append(p)
        self.obst = obst
        allp = np.concatenate([self.outer] + obst) if self.outer is not None else np.concatenate(obst)
        lo = allp.min(0) - 40.0
        hi = allp.max(0) + 40.0
        self.lo = lo
        self.nx = int((hi[0] - lo[0]) / self.CELL) + 1
        self.nz = int((hi[1] - lo[1]) / self.CELL) + 1
        gx = lo[0] + np.arange(self.nx) * self.CELL
        gz = lo[1] + np.arange(self.nz) * self.CELL
        X, Z = np.meshgrid(gx, gz, indexing="ij")
        pts = np.stack([X.ravel(), Z.ravel()], 1)
        dist = np.full(len(pts), 1e3)
        for p in obst:
            dist = np.minimum(dist, _poly_dist_signed(p, pts, inside_is_zero=True))
        if self.outer is not None:
            d_out = _poly_dist_signed(self.outer, pts, inside_is_zero=False)   # 0 снаружи двора
            if gate_xz is not None:
                # в воротах граница не мешает: выезжаем наружу на дорогу
                gd = np.hypot(pts[:, 0] - gate_xz[0], pts[:, 1] - gate_xz[1])
                d_out = np.where(gd < gate_free, 1e3, d_out)
            dist = np.minimum(dist, d_out)
        for p, depth in self.soft:
            # внутри «своего» контура глубже, чем стоим сейчас, — стена
            d_in = _poly_dist_signed(p, pts, inside_is_zero=False)    # >0 только внутри
            dist = np.where(d_in > depth, 0.0, dist)
        dist = dist.reshape(self.nx, self.nz)
        if bays:
            from .map import collision as C
            import cv2
            mask = (dist <= 0.01).astype(np.uint8)          # (nx, nz): занято контурами/вне двора
            mt = np.ascontiguousarray(mask.T)               # cv2: строки — z, столбцы — x
            for T_, hd_, back, front, half in bays:
                T_ = np.asarray(T_, float)
                hd_ = np.asarray(hd_, float)
                hd_ = hd_ / (np.hypot(*hd_) or 1.0)
                nv = np.array([-hd_[1], hd_[0]])
                corners = [T_ - hd_ * back - nv * half, T_ + hd_ * front - nv * half,
                           T_ + hd_ * front + nv * half, T_ - hd_ * back + nv * half]
                px = ((np.array(corners) - lo) / self.CELL).round().astype(np.int32)
                # рампа (позади места здание/край двора) — за задним бортом стенка;
                # место «насквозь» (позади свободно) — заезжать можно и сзади
                ss = np.arange(0.0, back + 3.0, 0.5)
                qi = ((T_[0] - hd_[0] * ss - lo[0]) / self.CELL).astype(int)
                qj = ((T_[1] - hd_[1] * ss - lo[1]) / self.CELL).astype(int)
                okq = (qi >= 0) & (qj >= 0) & (qi < self.nx) & (qj < self.nz)
                dock = bool(mt[qj[okq], qi[okq]].any()) if okq.any() else False
                cv2.fillPoly(mt, [px], 0)
                if not dock:
                    continue
                wall = [T_ - hd_ * (back + 0.3) - nv * half, T_ - hd_ * (back + 0.3) + nv * half]
                wp = ((np.array(wall) - lo) / self.CELL).round().astype(np.int32)
                cv2.polylines(mt, [wp], False, 1, 1)
            dist = np.minimum(C.dist_field(mt.T, self.CELL), 1e3)
        # статичные предметы из коллизии игры (контейнеры, ящики, ограждения): data/yards.pkl "obst"
        self.n_items = 0
        items = yard.get("obst") or ()
        if items:
            from .map import collision as C
            here = list(ignore_xz) + list(free_xz)
            kept = []
            for fill, p in items:
                # стоим внутри предмета (неточность или разметка места) — его не считаем
                if fill and any(C.poly_contains(p, hx, hz) for hx, hz in here):
                    continue
                kept.append((fill, p))
            self.n_items = len(kept)
            if kept:
                # у ворот исключений нет: в проёме ворот коллизии нет и в игре
                mask = C.rasterize(kept, lo, self.nx, self.nz, self.CELL)
                dist = np.minimum(dist, C.dist_field(mask, self.CELL))
        # препятствия, которые видит камера (глубина кадра, depthmap.py): столбы, контейнеры вне файлов игры
        dyn = yard.get("dyn")
        self.n_dyn = 0
        if dyn is not None and len(dyn):
            from .map import collision as C
            dyn = np.asarray(dyn, dtype=float)
            ii = ((dyn[:, 0] - lo[0]) / self.CELL).astype(int)
            jj = ((dyn[:, 1] - lo[1]) / self.CELL).astype(int)
            ok = (ii >= 0) & (jj >= 0) & (ii < self.nx) & (jj < self.nz)
            here = list(ignore_xz) + list(free_xz)
            for hx, hz in here:              # где стоим сами — не препятствие (неточность глубины)
                ok &= np.hypot(dyn[:, 0] - hx, dyn[:, 1] - hz) > 2.0
            if ok.any():
                mask = np.zeros((self.nx, self.nz), bool)
                mask[ii[ok], jj[ok]] = True
                self.n_dyn = int(ok.sum())
                dist = np.minimum(dist, C.dist_field(mask, self.CELL))
        self.dist = dist

    def clearance(self, x, z) -> float:
        i = int((x - self.lo[0]) / self.CELL)
        j = int((z - self.lo[1]) / self.CELL)
        if i < 0 or j < 0 or i >= self.nx or j >= self.nz:
            return 1e3
        return float(self.dist[i, j])


def _area(p: np.ndarray) -> float:
    x, z = p[:, 0], p[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(z, -1)) - np.dot(z, np.roll(x, -1))))


def _poly_dist_signed(poly, pts, inside_is_zero: bool) -> np.ndarray:
    """Расстояние от точек до края контура; inside_is_zero — внутри контура 0 (препятствие),
    иначе 0 снаружи (граница двора)."""
    a = poly
    b = np.roll(poly, -1, axis=0)
    best = np.full(len(pts), 1e9)
    ins = np.zeros(len(pts), dtype=bool)
    for (x1, z1), (x2, z2) in zip(a, b):
        dx, dz = x2 - x1, z2 - z1
        L2 = dx * dx + dz * dz or 1.0
        t = np.clip(((pts[:, 0] - x1) * dx + (pts[:, 1] - z1) * dz) / L2, 0, 1)
        best = np.minimum(best, np.hypot(pts[:, 0] - (x1 + t * dx), pts[:, 1] - (z1 + t * dz)))
        cross = (z1 > pts[:, 1]) != (z2 > pts[:, 1])
        with np.errstate(divide="ignore", invalid="ignore"):
            xi = x1 + (pts[:, 1] - z1) * dx / (dz if dz else 1e-9)
        ins ^= cross & (pts[:, 0] < xi)
    if inside_is_zero:
        return np.where(ins, 0.0, best)
    return np.where(ins, best, 0.0)


# ---------------------------------------------------------------- поиск пути

def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def hybrid_astar(ymap: YardMap, start, goal, radius: float, clear: float = 2.6,
                 step: float = 2.0, max_iter: int = 60000, goal_tol: float = 2.5,
                 goal_ang: float = math.radians(20)):
    """start/goal — (x, z, курс), курс = atan2(fz, fx). Вернёт массив точек пути или None."""
    curvs = [0.0, 1.0 / radius, -1.0 / radius, 0.6 / radius, -0.6 / radius]
    NB = 72
    cell = 1.0

    def key(x, z, th):
        return (int(math.floor(x / cell)), int(math.floor(z / cell)), int(round(th / (2 * math.pi / NB))) % NB)

    gx, gz, gth = goal

    def h(x, z, th):
        d = math.hypot(gx - x, gz - z)
        if gth is None:
            return d
        # нельзя развернуться на месте: штраф за курс не туда, пока далеко
        return d + radius * 0.5 * abs(_wrap(th - gth)) * min(1.0, d / (2 * radius) + 0.3)

    sx, sz, sth = start
    c0 = ymap.clearance(sx, sz)

    def need(cx, cz):
        # у старта тягач уже стоит вплотную к зданию: разрешаем ту же тесноту, но с каждым
        # метром от старта запас должен расти (уходим от стены, а не вдоль неё)
        d = math.hypot(cx - sx, cz - sz)
        return min(clear, max(0.0, c0 - 0.4) + 0.25 * d)

    open_ = [(h(sx, sz, sth), 0.0, sx, sz, sth, None, 0.0)]
    parent = {}
    best = {}
    it = 0
    nodes = []
    while open_ and it < max_iter:
        it += 1
        f, g, x, z, th, par, k_prev = heapq.heappop(open_)
        kk = key(x, z, th)
        if kk in best and best[kk] <= g - 1e-6:
            continue
        best[kk] = g
        idx = len(nodes)
        nodes.append((x, z, th, par))
        if math.hypot(gx - x, gz - z) < goal_tol and (gth is None or abs(_wrap(th - gth)) < goal_ang):
            out = []
            i = idx
            while i is not None:
                out.append(nodes[i][:2])
                i = nodes[i][3]
            return np.array(out[::-1])
        for k in curvs:
            # дуга по шагам 0.5 м с проверкой
            ok = True
            cx, cz, cth = x, z, th
            n = int(step / 0.5)
            pen = 0.0
            for _ in range(n):
                cth2 = cth + k * 0.5
                cx += math.cos((cth + cth2) / 2) * 0.5
                cz += math.sin((cth + cth2) / 2) * 0.5
                cth = cth2
                c = ymap.clearance(cx, cz)
                if c < need(cx, cz):
                    ok = False
                    break
                if c < clear + 2.0:
                    pen += (clear + 2.0 - c) * 0.3
            if not ok:
                continue
            ng = g + step + pen + 1.5 * abs(k - k_prev) * radius + (0.3 if k else 0.0)
            k2 = key(cx, cz, _wrap(cth))
            if k2 in best and best[k2] <= ng:
                continue
            heapq.heappush(open_, (ng + h(cx, cz, cth), ng, cx, cz, _wrap(cth), idx, k))
    return None


def densify(xz: np.ndarray, step: float = 1.0) -> np.ndarray:
    d = np.hypot(*np.diff(xz, axis=0).T)
    s = np.concatenate([[0], np.cumsum(d)])
    t = np.arange(0, s[-1], step)
    return np.stack([np.interp(t, s, xz[:, 0]), np.interp(t, s, xz[:, 1])], 1)


def smooth(xz: np.ndarray, ymap: YardMap | None = None, clear: float = 2.4, iters: int = 60) -> np.ndarray:
    """Сгладить зубцы сетки (концы на месте), не подходя к препятствиям ближе, чем было/clear."""
    p = xz.copy()
    base = [min(clear, ymap.clearance(*pt)) for pt in p] if ymap is not None else None
    for _ in range(iters):
        q = p.copy()
        q[1:-1] = p[1:-1] + 0.4 * (0.5 * (p[:-2] + p[2:]) - p[1:-1])
        if ymap is not None:
            for i in range(1, len(q) - 1):
                if ymap.clearance(*q[i]) < base[i]:
                    q[i] = p[i]
        p = q
    return p


def trailer_track(xz: np.ndarray, start_trailer_xz, length: float) -> np.ndarray:
    """Где пройдёт ось прицепа, если сцепка идёт по пути xz (трактриса)."""
    t = np.array(start_trailer_xz, dtype=float)
    out = []
    for p in xz:
        d = t - p
        n = math.hypot(*d) or 1.0
        t = p + d / n * length
        out.append(t.copy())
    return np.array(out)


def plan_exit(yard: dict, x, z, fx, fz, lane_xz: np.ndarray, trailer_xz=None, trailer_len=0.0,
              gate_xz=None):
    """Путь от тягача до полосы lane_xz (точки полосы от ворот наружу). Вернёт (xz, info) или (None, why)."""
    ignore = [(x, z)]
    if trailer_xz is not None:
        ignore.append(tuple(trailer_xz))
    ymap = YardMap(yard, ignore_xz=ignore, gate_xz=gate_xz if gate_xz is not None else lane_xz[0])
    # цель: точка на полосе в ~6 м за воротами, по её курсу
    k = min(len(lane_xz) - 2, 6)
    gd = lane_xz[k + 1] - lane_xz[k]
    goal = (float(lane_xz[k][0]), float(lane_xz[k][1]), math.atan2(gd[1], gd[0]))
    start = (x, z, math.atan2(fz, fx))
    for radius, clear in ((12.0, 2.6), (14.0, 2.4), (11.0, 2.2), (10.0, 2.0), (9.0, 1.8), (8.0, 1.6)):
        raw = hybrid_astar(ymap, start, goal, radius, clear=clear)
        if raw is None:
            continue
        path = smooth(densify(raw, 1.0), ymap, clear=clear - 0.3)
        if trailer_xz is not None and trailer_len > 0:
            tr = trailer_track(path, trailer_xz, trailer_len)
            # прицеп: от старта тоже вплотную — проверяем после первых 10 м
            worst = min([ymap.clearance(*p) for p in tr[10: max(11, len(tr) - 10)]] or [9.9])
            if worst < 1.0:
                continue
        else:
            worst = 9.9
        full = np.concatenate([path, lane_xz[k + 1:]])
        return full, f"радиус {radius:.0f} м, запас {clear:.1f} м, прицеп {worst:.1f} м, путь {len(path)} м"
    return None, "не нашёл проезда между зданиями"


def plan_enter(yard: dict, x, z, fx, fz, goal_xz, gate_xz, trailer_xz=None, trailer_len=0.0, approach_xz=None):
    """Путь с дороги через ворота к месту разгрузки goal_xz (встать рядом, курс любой).
    approach_xz — точки полосы до ворот (по ним подъехать, если ворота ещё далеко)."""
    ignore = [(x, z)]
    if trailer_xz is not None:
        ignore.append(tuple(trailer_xz))
    ymap = YardMap(yard, ignore_xz=ignore, gate_xz=gate_xz, gate_free=max(18.0, math.hypot(x - gate_xz[0], z - gate_xz[1]) + 6.0))
    start = (x, z, math.atan2(fz, fx))
    # само место разгрузки нарисовано контуром (разметка) — встаём у него, а не на нём
    goal = (float(goal_xz[0]), float(goal_xz[1]), None)
    for radius, clear, tol in ((12.0, 2.4, 9.0), (10.0, 2.0, 10.0), (9.0, 1.8, 12.0), (8.0, 1.6, 14.0)):
        raw = hybrid_astar(ymap, start, goal, radius, clear=clear, goal_tol=tol, max_iter=40000)
        if raw is None:
            continue
        path = smooth(densify(raw, 1.0), ymap, clear=clear - 0.3)
        if len(path) < 3:
            continue                         # уже стоим у места: пути нет (раньше падало на path[-1])
        worst = 9.9
        if trailer_xz is not None and trailer_len > 0:
            tr = trailer_track(path, trailer_xz, trailer_len)
            worst = min([ymap.clearance(*p) for p in tr[10: max(11, len(tr) - 3)]] or [9.9])
            if worst < 0.8:
                continue
        return path, (f"радиус {radius:.0f} м, запас {clear:.1f} м, прицеп {worst:.1f} м, путь {len(path)} м, "
                      f"до места {math.hypot(*(path[-1] - np.asarray(goal_xz))):.0f} м")
    return None, "не нашёл проезда к месту разгрузки"


# ---------------------------------------------------------------- клавиши игры (нет в плагине)

HOOK_TRUCK = 1.57      # сцепка позади точки тягача, м (телеметрия, Scania R)
HOOK_TRAILER = 5.49    # середина прицепа (его точка в игре) позади шкворня, м


def _straight_clear(ymap, a, b, need) -> bool:
    n = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / 0.5))
    return all(ymap.clearance(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) >= need
               for t in np.linspace(0, 1, n))


def plan_park(yard: dict, x, z, fx, fz, spot, gate_xz, trailer_xz, trailer_len,
              hook_truck=HOOK_TRUCK, hook_trailer=HOOK_TRAILER):
    """Поставить прицеп на место разгрузки передним ходом: путь тягача кончается прямой вдоль места
    длиной ~2 прицепа, чтобы прицеп выпрямился ровно на разметке.
    spot = (тип, x, z, fx, fz) — точка и курс прицепа. Вернёт (путь, индекс остановки, info) или (None, None, why)."""
    if trailer_xz is None or trailer_len < 2.0:
        return None, None, "нет прицепа"
    T = np.array(spot[1:3], dtype=float)
    sd = np.array(spot[3:5], dtype=float)
    sd /= (np.hypot(*sd) or 1.0)
    ignore = [(x, z), tuple(trailer_xz)]
    L = float(trailer_len)
    start = (x, z, math.atan2(fz, fx))
    fwd0 = np.array([fx, fz])
    K0 = np.array([x, z]) - fwd0 * hook_truck
    O0 = np.array(trailer_xz, dtype=float)
    dko = O0 - K0
    A0 = K0 + dko / (np.hypot(*dko) or 1.0) * L          # ось прицепа сейчас
    tried = []
    for sign in (1.0, -1.0):
        h = sd * sign
        K = T + h * hook_trailer
        C = K + h * hook_truck                           # где встанет тягач
        free = [tuple(T), tuple(K), tuple(T - h * (L - hook_trailer) * 0.8)]
        ymap = YardMap(yard, ignore_xz=ignore, gate_xz=gate_xz,
                       gate_free=max(18.0, math.hypot(x - gate_xz[0], z - gate_xz[1]) + 6.0), free_xz=free)
        if not _straight_clear(ymap, C - h * 6.0, C + h * 3.0, 1.4):
            tried.append(f"{'вперёд' if sign > 0 else 'назад'}: у места тесно")
            continue
        # прямая перед местом: чем длиннее, тем ровнее встанет прицеп (≈ e^(−S/L))
        Ss = [S_ for S_ in (3.0 * L, 2.4 * L, 1.8 * L) if _straight_clear(ymap, C - h * S_, C, 1.4)]
        if not Ss:
            tried.append(f"{'вперёд' if sign > 0 else 'назад'}: прямая к месту занята")
            continue
        for S, (radius, clear, tol, ga) in [(S_, r_) for S_ in Ss[:2] for r_ in
                                             ((12.0, 2.2, 1.0, 5), (10.0, 1.9, 1.0, 5), (9.0, 1.7, 1.2, 6),
                                              (8.0, 1.6, 1.2, 6))]:
            P = C - h * S                                # отсюда — по прямой
            raw = hybrid_astar(ymap, start, (float(P[0]), float(P[1]), math.atan2(h[1], h[0])), radius,
                               clear=clear, goal_tol=tol, goal_ang=math.radians(ga), max_iter=40000)
            if raw is None:
                continue
            path = smooth(densify(raw, 1.0), ymap, clear=clear - 0.3)
            run = P + h * np.arange(1.0, S + 0.01, 1.0)[:, None]
            full = np.concatenate([path, run])
            stop_i = len(full) - 1
            # прицеп: шкворень идёт за тягачом на hook_truck, ось — трактриса
            d = np.gradient(full, axis=0)
            d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
            Kp = full - d * hook_truck
            Ap = trailer_track(Kp, A0, L)
            Op = Kp + (Ap - Kp) * (hook_trailer / L)
            miss = float(np.hypot(*(Op[-1] - T)))
            ang = abs(_wrap(math.atan2(*(Kp[-1] - Ap[-1])[::-1]) - math.atan2(h[1], h[0])))
            worst = min([ymap.clearance(*q) for q in Ap[10:-int(S * 0.6)]] or [9.9])
            if miss > 1.2 or ang > math.radians(8):
                tried.append(f"радиус {radius:.0f}: прицеп мимо на {miss:.1f} м / {math.degrees(ang):.0f}°")
                continue
            if worst < 0.6:
                tried.append(f"радиус {radius:.0f}: прицеп задевает ({worst:.1f} м)")
                continue
            return full, stop_i, (f"{'вперёд' if sign > 0 else 'обратным курсом'}, радиус {radius:.0f} м, "
                                  f"прицеп встанет в {miss:.1f} м / {math.degrees(ang):.0f}° от места, "
                                  f"запас прицепа {worst:.1f} м, путь {len(full)} м")
    return None, None, "; ".join(tried) or "не нашёл заезда на место"


def tap_key(vk: int, hold: float = 0.08) -> bool:
    """Нажать клавишу в игре сканкодом (так игра её берёт). Только если игра в фокусе."""
    import ctypes
    import time as _t
    from ctypes import wintypes
    u = ctypes.windll.user32
    gh = u.FindWindowW(None, "Euro Truck Simulator 2")
    if not gh or u.GetForegroundWindow() != gh:
        return False

    class KI(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class U(ctypes.Union):
        _fields_ = [("ki", KI), ("pad", ctypes.c_byte * 32)]

    class INP(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", U)]

    scan = u.MapVirtualKeyW(vk, 0)
    down = INP(1, U(ki=KI(0, scan, 0x8, 0, 0)))
    up = INP(1, U(ki=KI(0, scan, 0x8 | 0x2, 0, 0)))
    u.SendInput(1, ctypes.byref(down), ctypes.sizeof(INP))
    _t.sleep(hold)
    u.SendInput(1, ctypes.byref(up), ctypes.sizeof(INP))
    return True


VK_E, VK_Q = 0x45, 0x51
SP_UNLOAD_ORDER = [2, 19, 20]       # места разгрузки: лёгкое, среднее, трудное


# ---------------------------------------------------------------- выезд со двора

class YardManager:
    """Стоим во дворе компании (не на дороге) — прокладываем путь к воротам по навигатору игры
    и отдаём его планировщику как «свой путь» (planner.fixed_xz). На полосе за воротами —
    снимаем, дальше обычный автопилот по маршруту."""

    NEAR = 160.0

    def __init__(self, app):
        self.app = app
        self.state = None          # None | "planning" | "exit"
        self.msg = ""
        self._yards = None
        self.fail_t = 0.0
        self.gate_idx = 0
        self.exit_seg = -1
        self.plan_xy = None        # где стоял тягач, когда проложили
        self.parking = False       # заезжаем прицепом на само место (а не «встать рядом»)
        # план вперёд-назад (yard_rs): куски, едем сами (руль и педали), не через ctl
        self.rs = None             # yard_rs.Plan
        self.rs_i = 0              # текущий кусок
        self.rs_rig = None
        self.rs_lane = None        # выезд: полоса за воротами — продолжение последнего куска
        self.rs_redo = None        # как проложить заново с того места, где стоим: f(ts) → (plan, info)
        self.rs_replans = 0
        self.rs_reversing = False  # для app: сейчас сдаём назад — «D» не включать

    @property
    def yards(self):
        if self._yards is None:
            from .map import yards as Y
            self._yards = Y.load()
        return self._yards

    def active(self) -> bool:
        return self.state is not None

    def _leads_along(self, seg: int, nav_set: set, reach: float = 400.0) -> bool:
        """С полосы seg за reach метров доезжаем до узла маршрута навигатора?"""
        m = self.app.map
        stack, seen = [(seg, 0.0)], {seg}
        while stack:
            s, d = stack.pop()
            a, b = int(m.nodes[s, 0]), int(m.nodes[s, 1])
            if (b and b in nav_set) or (s != seg and a and a in nav_set):
                return True
            d2 = d + float(m.length[s])
            if d2 > reach:
                continue
            for nx in m.successors(s):
                if nx not in seen:
                    seen.add(nx)
                    stack.append((nx, d2))
        return False

    def yard_here(self, x, z):
        """Двор, внутри контура которого стоим (или None)."""
        t = time.time()
        c = getattr(self, "_here_cache", None)
        if c is not None and t - c[0] < 1.0 and math.hypot(c[1] - x, c[2] - z) < 2.0:
            return c[3]
        from .map import yards as Y
        y = Y.nearest(self.yards, x, z, self.NEAR)
        res = None
        if y is not None:
            acol = area_colors(y)
            outer = [np.array(r) for fl, r in y["polys"] if _color(fl) in acol]
            if outer:
                res = y if any(point_in_poly(p, x, z) for p in outer) else None
            elif math.hypot(*(np.mean([g[1:3] for g in y["gates"]], 0) - (x, z))) < 60:
                res = y
        self._here_cache = (t, x, z, res)
        return res

    def _progress(self, ts) -> tuple[int, float]:
        xz = self.app.planner.fixed_xz
        d = np.hypot(xz[:, 0] - ts.x, xz[:, 1] - ts.z)
        i = int(np.argmin(d))
        return i, float(d[i])

    # ---------------- план вперёд-назад (yard_rs): езда по кускам
    def _rig(self, ts):
        from . import yard_rs as RS
        tel = self.app.bridge.tel
        r = RS.Rig.from_game(ts, tel)
        if r.trailer and tel.trailer_wheel_count:
            zs = [float(tel.trailer_wheel_pos[i][2]) for i in range(min(tel.trailer_wheel_count, 16))]
            # задний борт: за последней осью ~2 м (точного размера телеметрия не даёт)
            r.tr_back = max(r.hook_tr + max(zs) + 2.0, r.L1 + 2.0)
        return r

    def _trailer_xz(self, ts):
        tel = self.app.bridge.tel
        return (tel.trailer_pos[0], tel.trailer_pos[2]) if ts.trailer else None

    def rs_driving(self) -> bool:
        return self.rs is not None and self.state in ("exit", "enter")

    def _rs_start(self, plan, rig, kind: str, lane=None, redo=None):
        self.rs, self.rs_rig, self.rs_i = plan, rig, 0
        self.rs_lane = lane
        if redo is not None:
            self.rs_redo = redo
        self.rs_kind = kind
        self._rs_load(0)
        try:
            np.save(str(__import__('autopilot.paths', fromlist=['LOGS']).LOGS / "yard_rs.npy"),
                    np.concatenate([np.c_[s.st, np.full(len(s.st), s.dir)] for s in plan.segs]))
        except Exception:
            pass

    def _rs_load(self, i: int):
        pl = self.app.planner
        seg = self.rs.segs[i]
        self.rs_i = i
        xz = seg.O
        last = i == len(self.rs.segs) - 1
        if last and self.rs_lane is not None and seg.dir > 0:
            xz = np.concatenate([xz, self.rs_lane])
            gi = int(np.argmin(np.hypot(xz[:, 0] - self.rs_gate[0], xz[:, 1] - self.rs_gate[1])))
            self.gate_idx = gi
        else:
            self.gate_idx = 10 ** 9            # выезд засчитываем только на последнем куске
        pl.fixed_xz, pl.fixed_stop_s = xz, 1e9
        self.rs_ref = seg.ref()
        if last and self.rs_lane is not None and seg.dir > 0:
            r = self.rs_rig
            d = np.gradient(self.rs_lane, axis=0)
            d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
            self.rs_ref = np.concatenate([self.rs_ref, self.rs_lane - d * r.rear])   # задняя ось по полосе
        self.rs_hint = 0
        self.rs_stop = None if (last and self.rs_lane is not None) else __import__(
            "autopilot.yard_rs", fromlist=["seg_stop"]).seg_stop(seg)
        prev = self.rs.segs[i - 1].dir if i > 0 else 0
        self.rs_presteer = (i == 0) or seg.dir != prev
        self.rs_t = time.time()
        self.rs_done_t = None
        self.rs_bad = ""
        self.rs_brk_i = 0.0
        self.rs_stall_t = 0.0
        self.rs_reversing = seg.dir < 0
        self.app.ctl.reset(None)
        word = "назад" if seg.dir < 0 else "вперёд"
        self.app.status.route = f"двор: приём {i + 1} из {len(self.rs.segs)} — {word}"
        self.app._event(f"двор: приём {i + 1}/{len(self.rs.segs)} {word}, {seg.length:.0f} м")

    def _rs_finish(self, ts):
        """Последний кусок пройден."""
        pl, app = self.app.planner, self.app
        self.rs_reversing = False
        kind = getattr(self, "rs_kind", "")
        self.rs = None
        app.ctl.reset(ts)
        if kind in ("park", "enter"):
            self.state = "unload"
            self.t_state = time.time()
            self.q_tries = 0
            self.parking = kind == "park"
            self.q_t = time.time() + (1.0 if self.parking else -3.0)
            tr = self._trailer_xz(ts)
            g = getattr(self, "goal", (ts.x, ts.z))
            what = (f"прицеп в {math.hypot(tr[0] - g[0], tr[1] - g[1]):.1f} м от цели" if (self.parking and tr)
                    else f"{math.hypot(ts.x - g[0], ts.z - g[1]):.0f} м от места")
            app._event(f"приезд: встал ({what}) — {'жду, засчитает ли игра' if self.parking else 'жму Enter'}")
        else:
            pl.fixed_xz = None
            self.state = None

    def _rs_fail(self, ts, why: str):
        """Ушли с плана: стоя проложить заново от текущего места (до 2 раз), иначе — как раньше."""
        app, pl = self.app, self.app.planner
        self.rs_reversing = False
        redo = self.rs_redo
        self.rs = None
        app._event(f"двор: {why}")
        if redo is None or self.rs_replans >= 2:
            pl.fixed_xz = None
            kind = getattr(self, "rs_kind", "")
            if kind in ("park", "enter"):
                # как раньше: встать и «пропустить парковку»
                self.state = "unload"
                self.t_state = time.time()
                self.q_tries = 0
                self.parking = False
                self.q_t = time.time() - 3.0
                app._event("приезд: план не удался — жму «пропустить парковку» (Enter)")
            else:
                self.state = None
                self.fail_t = time.time()
                app.status.route = f"со двора: {why} — выведи сам"
            return
        self.rs_replans += 1
        self.state = "planning"
        app.status.route = "двор: прокладываю заново от того места, где стою…"
        x, z = ts.x, ts.z
        fx, fz = ts.heading_vec
        tr = self._trailer_xz(ts)

        def work():
            try:
                plan, info = redo(x, z, fx, fz, tr)
                if plan is None:
                    self.rs_redo = None
                    self._rs_fail(ts, f"заново не проложил — {info}")
                    return
                app._event(f"двор: заново — {info}")
                self.state = "enter" if self.rs_kind in ("park", "enter") else "exit"
                self._rs_start(plan, self.rs_rig, self.rs_kind, self.rs_lane)
            except Exception as exc:
                self.state = None
                self.fail_t = time.time()
                pl.fixed_xz = None
                import traceback
                tb = traceback.extract_tb(exc.__traceback__)[-1]
                app._event(f"двор: ошибка перепрокладки: {exc!r} ({tb.filename.split(chr(92))[-1]}:{tb.lineno})")
        threading.Thread(target=work, daemon=True).start()

    def rs_command(self, ts, dt, cmd):
        """Руль и педали на куске плана. cmd — то, что посчитал обычный регулятор (для «машины
        впереди» и т.п.); возвращаем свой."""
        from . import yard_rs as RS
        app, ctl = self.app, self.app.ctl
        seg = self.rs.segs[self.rs_i]
        r = self.rs_rig
        fx, fz = ts.heading_vec
        x, z, a, b = r.state_from_game(ts.x, ts.z, fx, fz, self._trailer_xz(ts))
        v = ts.speed
        # ---- руль
        if seg.dir > 0:
            k, self.rs_hint, e = RS.fwd_kappa(r, x, z, a, self.rs_ref, self.rs_hint)
            phi_d = None
        else:
            k, self.rs_hint, e, phi_d = RS.rev_kappa(r, x, z, a, b, self.rs_ref, self.rs_hint)
        delta_left = math.atan(-k * r.wb)                     # + влево, как у руля игры
        u_game = max(-1.0, min(1.0, ctl._band_gain(abs(v)) * delta_left))
        ctl.steer_ff = 0.0
        steer = ctl._steer_command(u_game, ts, dt)
        # ---- сторожа: отклонение ведомой точки от плана (не от опорной линии регулятора)
        phi = RS.wrap(a - b) if r.trailer else 0.0
        trk_ = seg.tracked() if self.rs_stop is not None else self.rs_ref    # выезд: план + полоса
        pp = np.array(r.trailer_axle(x, z, a, b)) if (seg.dir < 0 and r.trailer) else np.array([x, z])
        jn = int(np.argmin(np.hypot(trk_[:, 0] - pp[0], trk_[:, 1] - pp[1])))
        e_plan = abs(RS._cross_track(trk_, jn, pp[0], pp[1]))     # вбок от плана (перекат за конец — не уход)
        if not self.rs_bad:
            if e_plan > (1.6 if seg.dir < 0 else 2.2):
                self.rs_bad = f"ушёл с плана на {e_plan:.1f} м"
            elif r.trailer and seg.dir < 0 and abs(phi) > RS.PHI_REV + math.radians(6):
                self.rs_bad = f"прицеп складывается ({math.degrees(abs(phi)):.0f}°)"
        # ---- сколько осталось
        trk = seg.tracked()
        p = np.array(r.trailer_axle(x, z, a, b)) if (seg.dir < 0 and r.trailer) else np.array([x, z])
        dd = np.hypot(trk[:, 0] - p[0], trk[:, 1] - p[1])
        j = int(np.argmin(dd))
        rem = float(np.sum(np.hypot(*np.diff(trk[j:], axis=0).T))) if j < len(trk) - 1 else 0.0
        done = self.rs_stop is not None and self.rs_stop(x, z, a, b, 0.0)
        last_exit = self.rs_stop is None
        # ---- скорость
        vmax = RS.V_FWD if seg.dir > 0 else RS.V_REV
        if last_exit:
            # по самому плану — шагом, на полосе за воротами — как раньше («выезд к дороге»)
            on_plan = self.rs_hint < len(seg.tracked()) - 2
            v_t = min(cmd.target_speed, vmax if on_plan else 2.2)
        else:
            v_t = min(vmax, math.sqrt(2.0 * 0.35 * max(rem - 0.15, 0.0)) + (0.12 if rem > 0.3 else 0.0))
            if seg.dir > 0:
                v_t = min(v_t, cmd.target_speed)
        if done or self.rs_bad:
            v_t = 0.0
        presteering = False
        if self.rs_presteer:
            # стоя довернуть руль под начало куска: на ходу игра крутит его медленно
            if abs(ts.steer_eff - u_game) > 0.08 and time.time() - self.rs_t < 6.0 and abs(v) < 0.3:
                v_t, presteering = 0.0, True
            else:
                self.rs_presteer = False
        # ---- педали
        moving_back = -v
        if seg.dir > 0:
            if ts.speed < -0.2:                       # ещё катимся назад после прошлого куска
                throttle, brake = 0.0, 0.0
            else:
                throttle, brake = ctl._pedals(ts, v_t, dt)
        else:
            in_r = app.bridge.tel.displayed_gear < 0
            throttle = brake = 0.0
            if v_t > 0.05:
                if not in_r:
                    if abs(v) < 0.15:
                        brake = 0.4                   # простой автомат: тормоз стоя включает R
                    else:
                        brake = 0.3                   # катимся вперёд — сначала встать
                else:
                    err = v_t - moving_back
                    self.rs_brk_i = max(-0.1, min(0.3, self.rs_brk_i + err * dt * 0.15))
                    brake = max(0.0, min(0.6, 0.2 + 0.3 * err + self.rs_brk_i))
                    if moving_back > v_t + 0.35:
                        brake = 0.0
                    if moving_back > v_t + 0.8:
                        throttle = 0.3                # в R газ — это тормоз
            else:
                self.rs_brk_i = 0.0
                if in_r and moving_back > 0.08:
                    throttle = 0.35                   # встать (в R газ тормозит)
            # «упёрся» задним ходом: давим, а не едем
            if in_r and brake >= 0.45 and abs(v) < 0.05 and ts.engine_on:
                self.rs_stall_t += dt
            else:
                self.rs_stall_t = 0.0
        cmd.steering, cmd.steer_game = steer, u_game
        cmd.throttle, cmd.brake, cmd.target_speed = throttle, brake, v_t
        if cmd.debug is None:
            cmd.debug = {}
        cmd.debug["why"] = ("двор: руль стоя" if presteering else
                            f"двор: {'назад' if seg.dir < 0 else 'вперёд'} {self.rs_i + 1}/{len(self.rs.segs)}, "
                            f"осталось {rem:.1f} м" + (f", складывание {math.degrees(phi):.0f}°" if r.trailer else ""))
        # ---- переходы (стоя)
        stopped = abs(v) < 0.12
        if self.rs_stall_t > 4.0:
            if seg.final and self.rs_i == len(self.rs.segs) - 1:
                app._event("приезд: упёрся задним ходом у места (рампа?) — считаю, что встал")
                self._rs_finish(ts)
            else:
                self._rs_fail(ts, "упёрся задним ходом")
            return cmd
        if self.rs_bad and stopped:
            self._rs_fail(ts, self.rs_bad)
            return cmd
        if (done or (not last_exit and rem < 0.25)) and stopped:
            if self.rs_done_t is None:
                self.rs_done_t = time.time()
            elif time.time() - self.rs_done_t > 0.6:
                if self.rs_i + 1 < len(self.rs.segs):
                    self._rs_load(self.rs_i + 1)
                else:
                    self._rs_finish(ts)
        return cmd

    def _with_depth(self, yard: dict, x: float, z: float) -> dict:
        """Двор + препятствия, которые сейчас видит камера (если глубина работает)."""
        dm = getattr(self.app, "depthmap", None)
        if dm is None or not dm.ok:
            return yard
        pts = dm.points(x, z, 90.0)
        if len(pts):
            self.app._event(f"двор: камера видит {len(pts)} клеток препятствий рядом")
        return dict(yard, dyn=pts)

    def _depth_guard(self, ts) -> bool:
        """На пути по двору выросло препятствие (камера увидела то, чего нет в файлах игры) —
        встать перед ним, а стоя проложить путь заново. True — шаг обработан здесь."""
        dm = getattr(self.app, "depthmap", None)
        pl = self.app.planner
        if dm is None or not dm.ok or pl.fixed_xz is None:
            return False
        now = time.time()
        if getattr(self, "blocked", False):
            if abs(ts.speed) < 0.3:
                self.blocked = False
                pl.fixed_xz = None
                self.state = None
                self.fail_t = 0.0                   # сразу заново, уже с новым препятствием
                self.app._event("двор: стою перед препятствием — прокладываю путь заново")
                return True
            return False
        if now - getattr(self, "_guard_t", 0.0) < 0.3:
            return False
        self._guard_t = now
        i, _ = self._progress(ts)
        xz = pl.fixed_xz
        ahead = xz[i + 3: i + 45]
        k = dm.near_path(ahead, 1.4)
        if k is None:
            return False
        s_all = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xz, axis=0).T))])
        s_hit = float(s_all[i + 3 + k])
        pl.fixed_stop_s = min(pl.fixed_stop_s, max(s_all[i] + 0.5, s_hit - 4.0))
        self.blocked = True
        self.app._event(f"двор: камера видит препятствие на пути через {s_hit - s_all[i]:.0f} м — останавливаюсь")
        self.app.status.route = "на пути препятствие — встаю и ищу объезд"
        return False

    def cancel(self, why: str):
        pl = self.app.planner
        if self.state == "exit" or self.rs is not None:
            pl.fixed_xz = None
        self.rs = None
        self.rs_reversing = False
        self.state = None
        self.fail_t = time.time()
        self.app._event(f"двор: {why}")

    def update(self, ts):
        app, pl = self.app, self.app.planner
        if self.state == "planning":
            return
        if self.state == "exit":
            if pl.fixed_xz is None:
                self.state = None
                return
            if self._depth_guard(ts):
                return
            i, off = self._progress(ts)
            if off > 9.0:
                self.cancel(f"ушёл с пути со двора на {off:.0f} м — снимаю путь")
                return
            if i >= self.gate_idx + 4 and pl.seg >= 0:
                pl.fixed_xz = None
                self.state = None
                if self.rs is not None:
                    self.rs = None
                    self.rs_reversing = False
                    app.ctl.reset(ts)
                app.job_seq = -1                    # путь к заказу — заново, уже от дороги
                app._event("двор: выехал за ворота, дальше по маршруту")
                app.show_banner("Выехал со двора")
            return
        if self.state in ("enter", "unload"):
            self._arrive_step(ts)
            return
        if self.state is None and self._maybe_arrive(ts):
            return
        # стоим во дворе компании (внутри его контура) — даже если рядом за забором есть дорога
        rest = getattr(app, "rest", None)
        if (pl.fixed_xz is not None or abs(ts.speed) > 0.5
                or (rest is not None and rest.active()) or time.time() - self.fail_t < 20.0):
            return
        yard = self.yard_here(ts.x, ts.z)
        if yard is None:
            return
        m = app.map
        nav = app._read_nav()
        nav_uids = [u for u, _ in nav[:12]]
        gates = []
        nav_set = set(u for u, _ in nav[:40])
        for uid, gx, gz, _dx, _dz in yard["gates"]:
            segs = np.nonzero(m.nodes[:, 0] == np.uint64(uid))[0]
            for s in segs:
                rank = nav_uids.index(uid) if uid in nav_uids else 99
                # из ворот может выходить несколько полос — та, что ведёт по навигатору (её конец — узел пути)
                along = 0 if self._leads_along(int(s), nav_set - {uid}) else 1
                gates.append((rank, along, math.hypot(gx - ts.x, gz - ts.z), int(s), (gx, gz)))
        if not gates:
            self.fail_t = time.time()
            app._event(f"двор {yard['company']} ({yard['city']}): у ворот нет полосы наружу")
            return
        gates.sort()
        _, _, _, seg, gate_xz = gates[0]
        # полоса от ворот наружу ~80 м
        parts = [m.points(seg, 1.0)[0]]
        cur, total = seg, len(parts[0])
        while total < 80:
            su = m.successors(cur)
            if not su:
                break
            cur = su[0]
            p2 = m.points(cur, 1.0)[0][1:]
            parts.append(p2)
            total += len(p2)
        lane = np.concatenate(parts)
        tel = app.bridge.tel
        trailer_xz = (tel.trailer_pos[0], tel.trailer_pos[2]) if ts.trailer else None
        fx, fz = ts.heading_vec
        x, z = ts.x, ts.z
        yard_d = self._with_depth(yard, ts.x, ts.z)
        self.state = "planning"
        self.msg = "Прокладываю путь со двора…"
        app.status.route = self.msg

        def work():
            try:
                t0 = time.time()
                path, info = plan_exit(yard_d, x, z, fx, fz, lane, trailer_xz, ts.trailer_length if ts.trailer else 0.0,
                                       gate_xz=gate_xz)
                if path is None:
                    # вперёд не выехать — манёвр в несколько приёмов, вперёд-назад (yard_rs)
                    from . import yard_rs as RS
                    rig = self._rig(ts)
                    plan, info2 = RS.plan_exit(yard_d, x, z, fx, fz, lane, gate_xz, trailer_xz, rig, time_limit=15.0)
                    if plan is not None:
                        k = int(plan.extra.get("lane_from", 7))

                        def redo(x_, z_, fx_, fz_, tr_):
                            return RS.plan_exit(yard_d, x_, z_, fx_, fz_, lane, gate_xz, tr_, rig, time_limit=15.0)
                        self.exit_seg = seg
                        pl.approach_seg = seg
                        pl.fixed_anchor = seg
                        self.rs_gate = gate_xz
                        self.rs_replans = 0
                        self.state = "exit"
                        self.plan_xy = (x, z)
                        self._rs_start(plan, rig, "exit", lane=lane[k:], redo=redo)
                        app._event(f"двор {yard['company']} ({yard['city']}): вперёд не выехать ({info}) — "
                                   f"манёвр: {info2}, {time.time() - t0:.1f} с")
                        app.status.route = f"выезд со двора в {len(plan.segs)} приёма — F8, поеду шагом"
                        return
                    info = f"{info}; манёвром тоже: {info2}"
                    self.state = None
                    self.fail_t = time.time()
                    app._event(f"двор {yard['company']} ({yard['city']}): {info}")
                    app.status.route = f"со двора пути не нашёл: {info} — выведи сам"
                    return
                gi = int(np.argmin(np.hypot(path[:, 0] - gate_xz[0], path[:, 1] - gate_xz[1])))
                self.gate_idx = gi
                self.exit_seg = seg
                pl.fixed_xz, pl.fixed_stop_s = path, 1e9
                pl.approach_seg = seg
                pl.fixed_anchor = seg
                self.state = "exit"
                self.plan_xy = (x, z)
                app.status.route = "путь со двора проложен — F8, поеду шагом"
                app._event(f"двор {yard['company']} ({yard['city']}): путь к воротам {gi} м, {info}, "
                           f"{time.time() - t0:.1f} с")
                try:
                    np.save(str(__import__('autopilot.paths', fromlist=['LOGS']).LOGS / "yard_path.npy"), path)
                except Exception:
                    pass
            except Exception as exc:
                self.state = None
                self.fail_t = time.time()
                app._event(f"двор: ошибка поиска пути: {exc!r}")

        threading.Thread(target=work, daemon=True).start()


    # ---------------- приезд: заехать во двор к месту разгрузки и сдать груз («пропустить парковку»)
    def _maybe_arrive(self, ts) -> bool:
        app, pl = self.app, self.app.planner
        tel = app.bridge.tel
        if (not tel.job_active or not ts.dest_city or abs(ts.speed) > 0.5 or pl.fixed_xz is not None
                or time.time() - self.fail_t < 20.0 or tel.nav_distance > 900.0):
            return False
        from .map import yards as Y
        cands = [y for y in self.yards if y["city"] == ts.dest_city and y["company"] == ts.dest_company]
        if not cands:
            return False
        yard = Y.nearest(cands, ts.x, ts.z, 400.0)
        if yard is None:
            return False
        # место разгрузки: лёгкое → среднее → трудное; иначе центр двора
        spots = [sp for sp in yard["spawns"] if sp[0] in SP_UNLOAD_ORDER]
        spots.sort(key=lambda sp: (SP_UNLOAD_ORDER.index(sp[0]), math.hypot(sp[1] - ts.x, sp[2] - ts.z)))
        if spots:
            goal = (spots[0][1], spots[0][2])
            kind = {2: "лёгкое", 19: "среднее", 20: "трудное"}[spots[0][0]]
        else:
            pts = np.array([(sx, sz) for _t, sx, sz, _a, _b in yard["spawns"]] or [g[1:3] for g in yard["gates"]])
            goal = tuple(pts.mean(0))
            kind = "центр двора"
        gate = min(yard["gates"], key=lambda g: math.hypot(g[1] - ts.x, g[2] - ts.z))
        if math.hypot(gate[1] - ts.x, gate[2] - ts.z) > 45.0:
            return False                         # ещё не у ворот (пробка рядом со складом)
        trailer_xz = (tel.trailer_pos[0], tel.trailer_pos[2]) if ts.trailer else None
        fx, fz = ts.heading_vec
        x, z = ts.x, ts.z
        self.state = "planning"
        app.status.route = "приехал — прокладываю заезд к месту разгрузки…"
        app._event(f"приезд: {yard['company']} ({yard['city']}), место «{kind}», ворота в "
                   f"{math.hypot(gate[1] - x, gate[2] - z):.0f} м, навигатор {tel.nav_distance:.0f} м")

        park_spots = spots[:2] if trailer_xz is not None else []
        hook_truck = float(tel.hook_pos[2]) if abs(tel.hook_pos[2]) > 0.3 else HOOK_TRUCK
        hook_trailer = float(-tel.trailer_hook[2]) if tel.trailer_hook[2] < -0.5 else HOOK_TRAILER
        L_tr = ts.trailer_length if ts.trailer else 0.0

        yard = self._with_depth(yard, x, z)
        rig = self._rig(ts)
        gate_xy = (gate[1], gate[2])

        def work():
            try:
                t0 = time.time()
                # 1) прицеп на само место — вперёд или задним ходом, в несколько приёмов (yard_rs)
                from . import yard_rs as RS
                for sp in park_spots:
                    plan, rinfo = RS.plan_park(yard, x, z, fx, fz, sp, gate_xy, trailer_xz, rig, time_limit=6.0)
                    if plan is None:
                        app._event(f"приезд: на место {sp[0]} не поставить — {rinfo}")
                        continue

                    def redo(x_, z_, fx_, fz_, tr_, sp=sp):
                        return RS.plan_park(yard, x_, z_, fx_, fz_, sp, gate_xy, tr_, rig, time_limit=6.0)
                    self.goal = tuple(plan.extra["target"])
                    self.parking = True
                    self.t_state = time.time()
                    self.rs_replans = 0
                    pl.fixed_anchor = pl.seg
                    self.state = "enter"
                    self._rs_start(plan, rig, "park", redo=redo)
                    app._event(f"приезд: ставлю прицеп на место {sp[0]} — {rinfo}, {time.time() - t0:.1f} с")
                    if app.mode == "выкл":
                        app.mode_request = "полный"
                    return
                # 2) как раньше: передним ходом по старому плану
                for sp in park_spots:
                    full, stop_i, pinfo = plan_park(yard, x, z, fx, fz, sp, (gate[1], gate[2]), trailer_xz, L_tr,
                                                    hook_truck, hook_trailer)
                    if full is None:
                        app._event(f"приезд: на место {sp[0]} передним ходом не встать — {pinfo}")
                        continue
                    hx_, hz_ = full[-1] - full[-2]
                    n_ = math.hypot(hx_, hz_) or 1.0
                    tail = full[-1] + np.array([hx_ / n_, hz_ / n_]) * np.arange(1, 12)[:, None]
                    path2 = np.concatenate([full, tail])
                    s_ = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(path2, axis=0).T))])
                    pl.fixed_xz, pl.fixed_stop_s = path2, float(s_[stop_i])
                    pl.fixed_anchor = pl.seg
                    self.goal = (sp[1], sp[2])
                    self.parking = True
                    self.state = "enter"
                    self.t_state = time.time()
                    app._event(f"приезд: паркуюсь на место — {pinfo}, {time.time() - t0:.1f} с")
                    app.status.route = "паркую прицеп на место разгрузки"
                    try:
                        np.save(str(__import__('autopilot.paths', fromlist=['LOGS']).LOGS / "yard_park.npy"), path2)
                    except Exception:
                        pass
                    if app.mode == "выкл":
                        app.mode_request = "полный"
                    return
                self.parking = False
                path, info = plan_enter(yard, x, z, fx, fz, goal, (gate[1], gate[2]), trailer_xz,
                                        ts.trailer_length if ts.trailer else 0.0)
                if path is None:
                    plan, info2 = RS.plan_enter(yard, x, z, fx, fz, goal, gate_xy, trailer_xz, rig, time_limit=6.0)
                    if plan is not None:
                        def redo(x_, z_, fx_, fz_, tr_):
                            return RS.plan_enter(yard, x_, z_, fx_, fz_, goal, gate_xy, tr_, rig, time_limit=6.0)
                        self.goal = goal
                        self.parking = False
                        self.t_state = time.time()
                        self.rs_replans = 0
                        pl.fixed_anchor = pl.seg
                        self.state = "enter"
                        self._rs_start(plan, rig, "enter", redo=redo)
                        app._event(f"приезд: к месту манёвром — {info2}, {time.time() - t0:.1f} с")
                        if app.mode == "выкл":
                            app.mode_request = "полный"
                        return
                    info = f"{info}; манёвром тоже: {info2}"
                    self.state = None
                    self.fail_t = time.time() + 600       # не долбить каждые 20 с
                    app._event(f"приезд: {info}")
                    app.status.route = f"к месту разгрузки пути не нашёл — заезжай сам ({info})"
                    return
                tail = path[-1] + (path[-1] - path[-2]) / max(np.hypot(*(path[-1] - path[-2])), 1e-6) * np.arange(1, 15)[:, None]
                full = np.concatenate([path, tail])
                s_ = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(full, axis=0).T))])
                pl.fixed_xz, pl.fixed_stop_s = full, float(s_[len(path) - 1])
                pl.fixed_anchor = pl.seg
                self.goal = goal
                self.state = "enter"
                self.t_state = time.time()
                app._event(f"приезд: путь к месту {info}, {time.time() - t0:.1f} с")
                app.status.route = "заезжаю к месту разгрузки"
                try:
                    np.save(str(__import__('autopilot.paths', fromlist=['LOGS']).LOGS / "yard_enter.npy"), full)
                except Exception:
                    pass
                if app.mode == "выкл":
                    app.mode_request = "полный"          # «приехали» выключил — едем дальше сами
            except Exception as exc:
                self.state = None
                self.fail_t = time.time()
                app._event(f"приезд: ошибка поиска пути: {exc!r}")

        threading.Thread(target=work, daemon=True).start()
        return True

    def _arrive_step(self, ts):
        app, pl = self.app, self.app.planner
        tel = app.bridge.tel
        if not tel.job_active:
            pl.fixed_xz = None
            self.state = None
            self.rs = None
            self.rs_reversing = False
            self.fail_t = time.time()
            app._event("приезд: заказ сдан")
            app.show_banner("Заказ сдан")
            app.disengage("заказ сдан")
            return
        if self.state == "enter" and self.rs is not None:
            if pl.fixed_xz is None:
                self.rs = None
                self.state = None
                return
            i, off = self._progress(ts)
            if off > 9.0:
                self.cancel(f"ушёл с пути к месту на {off:.0f} м")
            elif time.time() - self.t_state > 600:
                self._rs_fail(ts, "паркуюсь дольше 10 минут")
            return
        if self.state == "enter":
            if pl.fixed_xz is None:
                self.state = None
                return
            if self._depth_guard(ts):
                return
            i, off = self._progress(ts)
            if off > 9.0:
                self.cancel(f"ушёл с пути к месту на {off:.0f} м")
                return
            s_all = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(pl.fixed_xz, axis=0).T))])
            near_end = pl.fixed_stop_s - (1.0 if getattr(self, "parking", False) else 4.0)
            if abs(ts.speed) < 0.3 and (s_all[i] > near_end or time.time() - self.t_state > 150):
                self.state = "unload"
                self.t_state = time.time()
                self.q_tries = 0
                # прицеп на месте — игра сама засчитает; Enter только если за 4 с не засчитала
                self.q_t = time.time() + (1.0 if getattr(self, "parking", False) else -3.0)
                tr = (tel.trailer_pos[0], tel.trailer_pos[2])
                app._event(f"приезд: встал ({'прицеп в ' + format(math.hypot(tr[0] - self.goal[0], tr[1] - self.goal[1]), '.1f') + ' м от места' if getattr(self, 'parking', False) else format(math.hypot(ts.x - self.goal[0], ts.z - self.goal[1]), '.0f') + ' м от места'}) — "
                           f"{'жду, засчитает ли игра' if getattr(self, 'parking', False) else 'жму «пропустить парковку» (Enter)'}")
            return
        # unload: Q раз в 3 с, до 6 раз
        if time.time() - self.q_t > 3.0 and self.q_tries < 6:
            self.q_t = time.time()
            self.q_tries += 1
            # «Пропустить парковку (Enter)» — это «действие» игры: шлём через плагин (без фокуса тоже)
            ok = app.press_action()
            app._event(f"приезд: Enter #{self.q_tries} — пропустить парковку{'' if ok else ' (игра не в фокусе!)'}")
            if not ok:
                app.show_banner("Приехали: нажми Enter — «пропустить парковку» (окно игры не в фокусе)")
        elif self.q_tries >= 6 and time.time() - self.q_t > 5.0:
            pl.fixed_xz = None
            self.state = None
            self.fail_t = time.time() + 600
            app._event("приезд: Enter не сработал — сдай груз сам (возможно, далеко от места)")
            app.status.route = "сдать не вышло — подъедь ближе к месту и нажми Enter"
