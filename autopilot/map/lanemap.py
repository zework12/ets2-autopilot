"""Граф полос во время езды: поиск своей полосы, соседи, точки сегментов."""

from __future__ import annotations

import math
import pickle
from collections import defaultdict
from pathlib import Path

import numpy as np

from .build import CACHE_VERSION, KIND_PREFAB, KIND_ROAD, cache_path

CELL = 64.0


def _hermite_np(g: np.ndarray, t: np.ndarray):
    """g: (10,) параметры сегмента, t: (n,) → точки (n,2) и единичные направления (n,2)."""
    p0x, p0z, p1x, p1z, m0x, m0z, m1x, m1z, o0, o1 = g
    t2, t3 = t * t, t * t * t
    h00, h10, h01, h11 = 2 * t3 - 3 * t2 + 1, t3 - 2 * t2 + t, -2 * t3 + 3 * t2, t3 - t2
    x = h00 * p0x + h10 * m0x + h01 * p1x + h11 * m1x
    z = h00 * p0z + h10 * m0z + h01 * p1z + h11 * m1z
    a, b, c, d = 6 * t2 - 6 * t, 3 * t2 - 4 * t + 1, -6 * t2 + 6 * t, 3 * t2 - 2 * t
    dx = a * p0x + b * m0x + c * p1x + d * m1x
    dz = a * p0z + b * m0z + c * p1z + d * m1z
    n = np.hypot(dx, dz)
    n[n == 0] = 1.0
    dx /= n
    dz /= n
    o = o0 + (o1 - o0) * t
    return np.stack([x - dz * o, z + dx * o], axis=1), np.stack([dx, dz], axis=1)


# правила полос из .ppd, по которым фуре нельзя (полный список правил в карте 1.62 сверен вручную;
# no_escort, no_buses, no_trams, road_tram, border_truck, trucks_only — нам можно)
NO_TRUCK_RULES = {"toll_small", "tr_bus_only", "buses_only", "car_only", "escort_only", "rail_tram", "no_trucks"}


def no_truck_rule(name: str) -> bool:
    """Правило полосы запрещает нашу фуру? (по имени токена из .ppd)"""
    return (name or "") in NO_TRUCK_RULES


class LaneMap:
    def __init__(self, path: Path | None = None):
        path = path or cache_path()
        with open(path, "rb") as f:
            d = pickle.load(f)
        if d.get("version") != CACHE_VERSION:
            raise RuntimeError("карта собрана старой версией — пересоберите: python -m autopilot.map.build")
        self.geom = d["geom"]
        self.y = d["y"]
        self.kind = d["kind"]
        self.owner = d["owner"]
        self.lane = d["lane"]
        self.nlanes = d["nlanes"]
        self.flags = d["flags"]
        self.nodes = d["nodes"]
        self.length = d["length"].astype(np.float64)
        self.succ_ptr = d["succ_ptr"]
        self.succ_idx = d["succ_idx"]
        self.companies = d["companies"]
        self.parking = d.get("parking", [])
        self.n = len(self.geom)
        # правила полос префабов: «toll_small» (касса для легковых), «tr_bus_only», «escort_only» —
        # фуре туда нельзя: шлагбаум не откроется. no_truck[i] — полоса не для нас
        self.rules = d.get("rules", [""])
        rule = d.get("rule")
        bad = np.array([no_truck_rule(r) for r in self.rules], dtype=bool)
        self.no_truck = bad[rule] if rule is not None and len(rule) == self.n else np.zeros(self.n, dtype=bool)
        self.rule = (np.asarray(rule) if rule is not None and len(rule) == self.n
                     else np.zeros(self.n, dtype=np.uint16))
        gw = np.array([r == "give_way" for r in self.rules], dtype=bool)
        self.give_way = gw[self.rule]             # «уступи дорогу» на полосе префаба
        self._pred = None
        self._neighbors_cache: dict[int, tuple[int, int]] = {}
        self._build_grid()
        self._build_road_groups()

    # ---------------- индексы
    def _build_grid(self):
        # точки через ~10 м на каждом сегменте
        counts = np.clip(np.ceil(self.length / 10.0).astype(np.int64), 1, 200) + 1
        seg_of = np.repeat(np.arange(self.n), counts)
        start = np.concatenate([[0], np.cumsum(counts)[:-1]])
        t = (np.arange(len(seg_of)) - np.repeat(start, counts)) / np.repeat(counts - 1, counts)
        g = self.geom[seg_of]
        p0x, p0z, p1x, p1z, m0x, m0z, m1x, m1z, o0, o1 = g.T
        t2, t3 = t * t, t * t * t
        h00, h10, h01, h11 = 2 * t3 - 3 * t2 + 1, t3 - 2 * t2 + t, -2 * t3 + 3 * t2, t3 - t2
        x = h00 * p0x + h10 * m0x + h01 * p1x + h11 * m1x
        z = h00 * p0z + h10 * m0z + h01 * p1z + h11 * m1z
        cx = np.floor(x / CELL).astype(np.int64)
        cz = np.floor(z / CELL).astype(np.int64)
        key = (cx + (1 << 20)) * (1 << 21) + (cz + (1 << 20))
        pairs = np.unique(np.stack([key, seg_of], axis=1), axis=0)
        keys, first = np.unique(pairs[:, 0], return_index=True)
        self._grid_keys = keys
        self._grid_first = np.append(first, len(pairs))
        self._grid_segs = pairs[:, 1].astype(np.int64)

    def _build_road_groups(self):
        self._road_groups: dict[tuple, list] = defaultdict(list)
        for i in np.nonzero(self.kind == KIND_ROAD)[0]:
            self._road_groups[(int(self.owner[i]), int(self.nodes[i, 0]), int(self.nodes[i, 1]))].append(int(i))
        for k, v in self._road_groups.items():
            v.sort(key=lambda s: self.lane[s])

    def segs_near(self, x: float, z: float, radius: float = 40.0) -> np.ndarray:
        r = int(math.ceil(radius / CELL))
        cx, cz = int(math.floor(x / CELL)), int(math.floor(z / CELL))
        out = []
        for gx in range(cx - r, cx + r + 1):
            for gz in range(cz - r, cz + r + 1):
                key = (gx + (1 << 20)) * (1 << 21) + (gz + (1 << 20))
                i = np.searchsorted(self._grid_keys, key)
                if i < len(self._grid_keys) and self._grid_keys[i] == key:
                    out.append(self._grid_segs[self._grid_first[i]:self._grid_first[i + 1]])
        return np.unique(np.concatenate(out)) if out else np.zeros(0, dtype=np.int64)

    # ---------------- геометрия
    def points(self, seg: int, step: float = 1.0):
        n = max(2, int(math.ceil(self.length[seg] / step)) + 1)
        return _hermite_np(self.geom[seg], np.linspace(0.0, 1.0, n))

    def successors(self, seg: int) -> list[int]:
        out = self.succ_idx[self.succ_ptr[seg]:self.succ_ptr[seg + 1]].tolist()
        if out:
            return out
        # тупик в карте: при сборке концы не сошлись (допуск 1.6 м). Ищем начало другого
        # участка рядом с концом этого, в ту же сторону — так дорога и идёт в игре
        cache = self.__dict__.setdefault("_soft_succ", {})
        r = cache.get(seg)
        if r is None:
            r = self._soft_successors(seg)
            cache[seg] = r
        return r

    def _soft_successors(self, seg: int) -> list[int]:
        pts, dirs = self.points(seg, 1.0)
        ex, ez = pts[-1]
        dx, dz = dirs[-1]
        best = []
        for s in self.segs_near(ex, ez, 8.0):
            s = int(s)
            if s == seg:
                continue
            p2, d2 = self.points(s, 1.0)
            dist = float(np.hypot(p2[0][0] - ex, p2[0][1] - ez))
            # начало рядом (до 6 м), направление то же, и не «назад» относительно конца
            ahead = (p2[0][0] - ex) * dx + (p2[0][1] - ez) * dz
            if dist < 7.0 and d2[0][0] * dx + d2[0][1] * dz > 0.9 and ahead > -2.0:
                side = abs((p2[0][0] - ex) * -dz + (p2[0][1] - ez) * dx)
                same_node = int(self.nodes[seg, 1]) != 0 and int(self.nodes[seg, 1]) == int(self.nodes[s, 0])
                # через общий узел: число полос меняется, середина полосы съезжает вбок до ~6 м
                if side < 2.5 or (same_node and side < 6.5):
                    best.append((side + 0.2 * dist, s))
        best.sort()
        return [s for _, s in best[:2]]

    def component(self, seg: int) -> int:
        """Номер «острова» дорог (связность без учёта направления): материк, Британия, Сардиния…
        Если старт и цель на разных — по дорогам не доехать, искать путь незачем.
        Считается заранее (python -m autopilot.map.ferries), с «мягкими» стыками тупиков;
        −1 — файла нет, неизвестно."""
        comp = self.__dict__.get("_comp")
        if comp is None:
            comp = False
            p = __import__("autopilot.paths", fromlist=["DATA"]).DATA / "islands.npy"
            try:
                a = np.load(p)
                if len(a) == self.n:
                    comp = a
            except Exception:
                pass
            self._comp = comp
        return -1 if comp is False else int(comp[seg])

    def build_islands(self) -> np.ndarray:
        """Острова по всем рёбрам, включая мягкие стыки тупиков (≈3 мин)."""
        par = list(range(self.n))

        def root(x):
            while par[x] != x:
                par[x] = par[par[x]]
                x = par[x]
            return x

        for a in range(self.n):
            for b in self.successors(a):
                ra, rb = root(a), root(int(b))
                if ra != rb:
                    par[max(ra, rb)] = min(ra, rb)
        lab = np.array([root(i) for i in range(self.n)], dtype=np.int32)
        self._comp = lab
        return lab

    def predecessors(self, seg: int) -> list[int]:
        if self._pred is None:
            pred = defaultdict(list)
            for i in range(self.n):
                for j in self.succ_idx[self.succ_ptr[i]:self.succ_ptr[i + 1]]:
                    pred[int(j)].append(i)
            self._pred = pred
        return self._pred.get(seg, [])

    def project(self, seg: int, x: float, z: float):
        """Ближайшая точка сегмента: (расстояние, доля t, точка, направление, смещение вправо)."""
        pts, dirs = self.points(seg, 1.0)
        d2 = (pts[:, 0] - x) ** 2 + (pts[:, 1] - z) ** 2
        i = int(np.argmin(d2))
        # уточнение на отрезке
        j = i + 1 if i + 1 < len(pts) else i - 1
        a, b = pts[min(i, j)], pts[max(i, j)]
        ab = b - a
        L2 = float(ab @ ab) or 1.0
        u = max(0.0, min(1.0, float((np.array([x, z]) - a) @ ab) / L2))
        p = a + ab * u
        k = min(i, j)
        t = (k + u) / (len(pts) - 1)
        dvec = dirs[i]
        lateral = float((x - p[0]) * -dvec[1] + (z - p[1]) * dvec[0])
        return math.hypot(x - p[0], z - p[1]), t, p, dvec, lateral

    def locate(self, x: float, z: float, fx: float, fz: float, prefer=None, radius: float = 25.0):
        """Полоса, на которой стоит машина. prefer — множество сегментов, которым отдаём предпочтение."""
        best = None
        for s in self.segs_near(x, z, radius):
            s = int(s)
            dist, t, p, d, lat = self.project(s, x, z)
            if dist > radius:
                continue
            align = d[0] * fx + d[1] * fz
            if align < 0.5:
                continue
            score = dist + 10.0 * (1.0 - align)
            if prefer:
                # непрерывность важнее: чужая полоса должна быть заметно ближе, чтобы на неё «перескочить».
                # prefer — множество или словарь {сегмент: бонус}
                score += -(prefer.get(s, -3.0) if isinstance(prefer, dict) else (1.0 if s in prefer else -3.0))
            if best is None or score < best[0]:
                best = (score, s, t, dist, lat)
        return None if best is None else best[1:]

    # ---------------- соседние полосы
    def neighbors(self, seg: int) -> tuple[int, int]:
        """(левая, правая) соседняя полоса того же направления, −1 если нет."""
        if seg in self._neighbors_cache:
            return self._neighbors_cache[seg]
        left = right = -1
        if self.kind[seg] == KIND_ROAD:
            grp = self._road_groups.get((int(self.owner[seg]), int(self.nodes[seg, 0]), int(self.nodes[seg, 1])), [])
            k = grp.index(seg) if seg in grp else -1
            if k > 0:
                left = grp[k - 1]
            if 0 <= k < len(grp) - 1:
                right = grp[k + 1]
        else:
            pts, dirs = self.points(seg, 4.0)
            mid = pts[len(pts) // 2]
            md = dirs[len(dirs) // 2]
            nr = np.array([-md[1], md[0]])
            for s in self.segs_near(mid[0], mid[1], 10.0):
                s = int(s)
                if s == seg or self.owner[s] != self.owner[seg]:
                    continue
                dist, t, p, d, lat = self.project(s, mid[0], mid[1])
                if d @ md < 0.97 or not (0.1 < t < 0.9):
                    continue
                off = float((p - mid) @ nr)
                if 2.0 < abs(off) < 6.0 and dist < 6.0:
                    if off < 0 and left < 0:
                        left = s
                    elif off > 0 and right < 0:
                        right = s
        self._neighbors_cache[seg] = (left, right)
        return left, right

    def company_goals(self, city: str, company: str) -> set[int]:
        """Полосы, ведущие на территорию компании (заканчиваются у узлов её префаба)."""
        goals: set[int] = set()
        for (c, n, pf, x, z, nodes) in self.companies:
            if c != city or n != company:
                continue
            goals.update(int(s) for s in self.segs_of_owner(pf))
            if nodes:
                hit = np.isin(self.nodes[:, 1], np.array(nodes, dtype=np.uint64))
                goals.update(int(s) for s in np.nonzero(hit)[0])
            if not goals:
                goals.update(int(s) for s in self.segs_near(x, z, 60.0))
        return goals

    def segs_of_owner(self, owner: int) -> np.ndarray:
        return np.nonzero(self.owner == np.uint64(owner))[0]
