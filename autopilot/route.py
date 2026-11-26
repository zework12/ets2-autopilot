"""Поиск маршрута по графу полос (A*).

Рёбра: продолжение полосы (цена — длина следующего сегмента) и перестроение в соседнюю
полосу той же дороги (цена — длина плюс штраф, только на достаточно длинных участках).
"""

from __future__ import annotations

import heapq
import math

import numpy as np

from .map.lanemap import LaneMap

LANE_CHANGE_PENALTY = 60.0
MIN_LC_LENGTH = 45.0
PREFAB_TURN_PENALTY = 4.0
KEEP_RIGHT = 0.04        # каждая полоса левее крайней правой — дороже на 4 % (держимся правее)
# поворот внутри развязки стоит как столько метров на радиан: съезд с трассы и заезд обратно (ромб,
# 12.11 под Веной) — это ~3 рад поворотов и сброс скорости; без этой цены он выходил дешевле, чем
# перестроиться влево и проехать развязку прямо
PREFAB_TURN_COST = 110.0


class Router:
    def __init__(self, lanemap: LaneMap):
        self.m = lanemap
        self.keep_right = True
        g = lanemap.geom
        # концы сегментов для эвристики
        dx, dz = g[:, 6], g[:, 7]
        n = np.hypot(dx, dz)
        n[n == 0] = 1.0
        o = g[:, 9]
        self.end_x = g[:, 2] - dz / n * o
        self.end_z = g[:, 3] + dx / n * o
        # насколько каждый кусок поворачивает (угол между касательными в начале и в конце), рад
        a0 = np.arctan2(g[:, 5], g[:, 4])
        a1 = np.arctan2(g[:, 7], g[:, 6])
        self.turn = np.abs((a1 - a0 + np.pi) % (2 * np.pi) - np.pi)

    def _edges(self, s: int):
        m = self.m
        pen = getattr(self, "_nav_pen", None)
        for j in m.successors(s):
            c = float(m.length[j])
            if m.kind[j] == 1:
                c += PREFAB_TURN_PENALTY + PREFAB_TURN_COST * float(self.turn[j])
            if pen is not None and pen[j]:
                c = c * 30.0 + 300.0                  # мимо маршрута навигатора — только если иначе никак
            if m.no_truck[j]:
                c += 5000.0                           # касса для легковых / автобусная полоса — не наша
            if self.keep_right and m.kind[j] == 0 and m.nlanes[j] > 1:
                # медленный ряд — крайний правый; в Британии (флаг 1<<31) — крайний левый
                away = int(m.lane[j]) if int(m.flags[j]) & (1 << 31) else int(m.nlanes[j]) - 1 - int(m.lane[j])
                c *= 1.0 + KEEP_RIGHT * max(0, away)
            yield j, c
        if m.length[s] >= MIN_LC_LENGTH:
            for nb in m.neighbors(s):
                if nb >= 0:
                    c = LANE_CHANGE_PENALTY + 0.2 * float(m.length[nb])
                    if m.kind[s] == 1 or m.kind[nb] == 1:
                        c += 200.0        # перестроение внутри развязки — только если иначе никак
                    yield nb, c

    def find(self, start: int, goals: set[int], max_nodes: int = 600_000) -> list[int] | None:
        if not goals:
            return None
        if start in goals:
            return [start]
        # другой «остров» (за морем) — по дорогам не доехать, не тратим время на поиск
        cs = self.m.component(start)
        if cs >= 0 and cs not in {self.m.component(g) for g in goals}:
            return None
        gx = float(np.mean(self.end_x[list(goals)]))
        gz = float(np.mean(self.end_z[list(goals)]))
        ex, ez = self.end_x, self.end_z

        def h(s):
            return math.hypot(ex[s] - gx, ez[s] - gz)

        best = {start: 0.0}
        prev = {start: -1}
        heap = [(h(start), 0.0, start)]
        seen = 0
        while heap:
            f, gcost, s = heapq.heappop(heap)
            if gcost > best.get(s, math.inf):
                continue
            if s in goals:
                path = [s]
                while prev[path[-1]] >= 0:
                    path.append(prev[path[-1]])
                return path[::-1]
            seen += 1
            if seen > max_nodes:
                return None
            for j, c in self._edges(s):
                ng = gcost + c
                if ng < best.get(j, math.inf):
                    best[j] = ng
                    prev[j] = s
                    heapq.heappush(heap, (ng + h(j), ng, j))
        return None

    def to_nav(self, start: int, nav: list) -> list[int] | None:
        """Путь по маршруту навигатора игры: nav — [(uid узла, м до конца)] по порядку.
        Участки, которые уводят с узлов навигатора (не тот съезд, не та ветка), очень дороги —
        поэтому A* идёт ровно там, где ведёт навигатор. Цель — последний узел; если он за морем
        (паром), — последний узел навигатора на нашем «острове»."""
        if not nav:
            return None
        m = self.m
        arr = np.array([u for u, _ in nav], dtype=np.uint64)
        a = m.nodes[:, 0]
        b = m.nodes[:, 1]
        in_a = np.isin(a, arr)
        in_b = np.isin(b, arr)
        # дорога: оба конца на маршруте; кусок развязки: вход и выход (если есть) на маршруте
        bad = ((a != 0) & ~in_a) | ((b != 0) & ~in_b)
        self._nav_pen = bad
        try:
            cs = m.component(start)
            for uid, _d in reversed(nav):
                goals = set(np.nonzero((b == np.uint64(uid)) | (a == np.uint64(uid)))[0].tolist())
                if cs >= 0:
                    goals = {g for g in goals if m.component(g) == cs}
                if goals:
                    return self.find(start, goals)
            return None
        finally:
            self._nav_pen = None

    def to_company(self, start: int, city: str, company: str) -> list[int] | None:
        return self.find(start, self.m.company_goals(city, company))

    # ---------------- паромы
    def _port_segs(self, p) -> set[int]:
        out = {int(s) for s in self.m.segs_of_owner(p["prefab"])}
        if p.get("x") is not None:
            out |= {int(s) for s in self.m.segs_near(p["x"], p["z"], 40.0)}
        return out

    def via_ferry(self, start: int, goals: set[int], ferries) -> tuple[list[int], str, str] | None:
        """По дорогам не доехать — путь до причала, откуда паром/поезд идёт туда, откуда доехать можно.
        → (путь до причала, порт отправления, порт прибытия) или None."""
        if not ferries or not goals:
            return None
        m = self.m
        ports = {p["port"]: p for p in ferries["ports"] if p.get("x") is not None}
        segs = {name: self._port_segs(p) for name, p in ports.items()}
        comp_of = {name: {m.component(s) for s in ss} for name, ss in segs.items()}
        c_start = m.component(start)
        c_goal = {m.component(s) for s in goals}
        gx = float(np.mean(self.end_x[list(goals)]))
        gz = float(np.mean(self.end_z[list(goals)]))
        sx, sz = float(self.end_x[start]), float(self.end_z[start])
        # рейсы с нашего «острова» прямо на остров цели (пересадок не ищем)
        cands = []
        for c in ferries["conns"]:
            a, b = c["from"], c["to"]
            if a in ports and b in ports and c_start in comp_of[a] and comp_of[b] & c_goal:
                pa, pb = ports[a], ports[b]
                est = (math.hypot(pa["x"] - sx, pa["z"] - sz) + 1000.0 * c["time"]
                       + math.hypot(gx - pb["x"], gz - pb["z"]))      # минута на пароме ≈ км дороги
                cands.append((est, a, b, c["time"]))
        cands.sort()
        best = None
        for est, a, b, tm in cands[:3]:
            if best is not None and est > best[0] * 1.3:
                break
            to_port = self.find(start, segs[a])
            if to_port is None:
                continue
            after = None
            # от причала прибытия: с любой полосы у причала (въезд на паром — тупик)
            for s in sorted(segs[b], key=lambda s: math.hypot(self.end_x[s] - gx, self.end_z[s] - gz))[:6]:
                if m.component(s) in c_goal:
                    after = self.find(s, goals, max_nodes=300_000)
                    if after is not None:
                        break
            if after is None:
                continue
            total = (sum(float(m.length[x]) for x in to_port) + 1000.0 * tm
                     + sum(float(m.length[x]) for x in after))
            if best is None or total < best[0]:
                best = (total, to_port, a, b)
        if best is None:
            return None
        return best[1], best[2], best[3]

    def to_point(self, start: int, x: float, z: float, radius: float = 30.0) -> list[int] | None:
        goals = {int(s) for s in self.m.segs_near(x, z, radius)}
        return self.find(start, goals)
