"""Сборка графа полос всей карты из файлов игры.

Сегмент — кусок одной полосы с направлением движения:
  * полоса дороги между двумя узлами (геометрия: кривая Эрмита оси дороги + боковое смещение);
  * траектория полосы внутри префаба (перекрёсток, развязка, съезд…).
Конец сегмента связывается с началом следующего по совпадению точки и направления.

Боковое смещение полос дорог берётся с траекторий префабов в местах стыка — там игра
хранит точные положения полос. Для стыков дорога-дорога используется среднее по
такому же типу дороги, а если и его нет — стандартная ширина полосы 4,5 м.

Запуск:  python -m autopilot.map.build [путь к игре]
"""

from __future__ import annotations

import math
import pickle
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from ..scs.hashfs import GameFs
from ..scs.ppd import parse_ppd, _token
from ..scs.sector import parse_sector, token_str

from ..paths import find_game_dir as _find_game_dir
DEFAULT_GAME = _find_game_dir() or r"C:\Program Files (x86)\Steam\steamapps\common\Euro Truck Simulator 2"
CACHE_VERSION = 7
# левостороннее движение (Британия): флаг у дороги и у префаба в файлах карты.
# По тем же линиям, но каждая полоса едет в обратную сторону
ROAD_LHT = 0x8000
PREFAB_LHT = 1 << 22
SEG_LHT = 1 << 31          # пометка участка: левостороннее движение
LANE_W = 4.5

KIND_ROAD, KIND_PREFAB = 0, 1

# флаги элементов
ROAD_HIDDEN = 0x02000000
PREFAB_HIDDEN = 0x00020000


def cache_path() -> Path:
    from ..paths import DATA
    return DATA / "lanemap.pkl"


# ---------------------------------------------------------------- определения

def _read_text(fs: GameFs, path: str) -> str:
    b = fs.read(path)
    if b is None:
        return ""
    if b[:3] == b"3nK":
        key = b[5]
        out = bytearray(b[6:])
        for i in range(len(out)):
            out[i] ^= ((((key << 2) ^ (key ^ 0xFF)) << 3) ^ key) & 0xFF
            key = (key + 1) & 0xFF
        b = bytes(out)
    return b.decode("utf-8", "replace")


def _strip_comments(t: str) -> str:
    return re.sub(r"(//|#)[^\n]*", "", t)


def load_road_looks(fs: GameFs) -> dict[str, tuple[int, int, float]]:
    """token → (полос слева, полос справа, road_offset)."""
    looks = {}
    _, files = fs.listdir("def/world")
    for f in files:
        if not f.startswith("road_look"):
            continue
        t = _strip_comments(_read_text(fs, f"def/world/{f}"))
        for m in re.finditer(r"road_look\s*:\s*road\.(\w+)\s*\{([^{}]*)\}", t, re.S):
            body = m.group(2)
            nl = len(re.findall(r"^\s*lanes_left\[\d*\]\s*:", body, re.M))
            nr = len(re.findall(r"^\s*lanes_right\[\d*\]\s*:", body, re.M))
            off = re.search(r"^\s*road_offset\s*:\s*([-\d.]+)", body, re.M)
            looks[m.group(1)] = (nl, nr, float(off.group(1)) if off else 0.0)
    return looks


def load_road_lane_types(fs: GameFs) -> dict[str, tuple[list[str], list[str]]]:
    """token → (типы полос слева, справа) — «traffic_lane.road.local», «traffic_lane.rail.tram»…
    Индекс 0 — ближняя к оси полоса (как в описании дороги)."""
    res = {}
    _, files = fs.listdir("def/world")
    for f in files:
        if not f.startswith("road_look"):
            continue
        t = _strip_comments(_read_text(fs, f"def/world/{f}"))
        for m in re.finditer(r"road_look\s*:\s*road\.(\w+)\s*\{([^{}]*)\}", t, re.S):
            body = m.group(2)
            L = re.findall(r"^\s*lanes_left\[\d*\]\s*:\s*(\S+)", body, re.M)
            R = re.findall(r"^\s*lanes_right\[\d*\]\s*:\s*(\S+)", body, re.M)
            res[m.group(1)] = ([x.strip('"') for x in L], [x.strip('"') for x in R])
    return res


def not_for_trucks(lane_type: str) -> bool:
    """Полоса не для машин: рельсы трамвая/поезда, «без машин» (14.11: мост с трамваем посередине —
    маршрут повёл по рельсам)."""
    t = lane_type.replace("traffic_lane.", "")
    return t.startswith("rail") or t.startswith("no_vehicles")


def load_prefab_paths(fs: GameFs) -> dict[str, str]:
    paths = {}
    _, files = fs.listdir("def/world")
    for f in files:
        if not (f.startswith("prefab.") or f == "prefab.sii"):
            continue
        t = _strip_comments(_read_text(fs, f"def/world/{f}"))
        for m in re.finditer(r"prefab_model\s*:\s*prefab\.(\w+)\s*\{([^}]*)\}", t, re.S):
            d = re.search(r'prefab_desc\s*:\s*"([^"]+)"', m.group(2))
            if d:
                paths[m.group(1)] = d.group(1).lstrip("/")
    return paths


# ---------------------------------------------------------------- геометрия

def quat_forward(q):
    w, x, y, z = q
    fx = -2.0 * (x * z + w * y)
    fz = -(1.0 - 2.0 * (x * x + y * y))
    n = math.hypot(fx, fz) or 1.0
    return fx / n, fz / n


def hermite(p0, p1, m0, m1, t):
    t2, t3 = t * t, t * t * t
    h00 = 2 * t3 - 3 * t2 + 1
    h10 = t3 - 2 * t2 + t
    h01 = -2 * t3 + 3 * t2
    h11 = t3 - t2
    return (h00 * p0[0] + h10 * m0[0] + h01 * p1[0] + h11 * m1[0],
            h00 * p0[1] + h10 * m0[1] + h01 * p1[1] + h11 * m1[1])


def hermite_d(p0, p1, m0, m1, t):
    t2 = t * t
    a = 6 * t2 - 6 * t
    b = 3 * t2 - 4 * t + 1
    c = -6 * t2 + 6 * t
    d = 3 * t2 - 2 * t
    return (a * p0[0] + b * m0[0] + c * p1[0] + d * m1[0],
            a * p0[1] + b * m0[1] + c * p1[1] + d * m1[1])


def seg_point(s, t):
    """Точка и направление сегмента s (кортеж параметров) в доле t."""
    p0, p1, m0, m1, o0, o1 = s
    x, z = hermite(p0, p1, m0, m1, t)
    dx, dz = hermite_d(p0, p1, m0, m1, t)
    n = math.hypot(dx, dz) or 1.0
    dx, dz = dx / n, dz / n
    o = o0 + (o1 - o0) * t
    return x - dz * o, z + dx * o, dx, dz


def seg_length(s, steps=12):
    px, pz, _, _ = seg_point(s, 0.0)
    total = 0.0
    for i in range(1, steps + 1):
        x, z, _, _ = seg_point(s, i / steps)
        total += math.hypot(x - px, z - pz)
        px, pz = x, z
    return total


# ---------------------------------------------------------------- сборка

class Builder:
    def __init__(self, game_dir: str):
        t0 = time.time()
        self.fs = GameFs(game_dir)
        self.looks = load_road_looks(self.fs)
        self.lane_types = load_road_lane_types(self.fs)
        self.prefab_paths = load_prefab_paths(self.fs)
        print(f"[map] архивов {len(self.fs.archives)}, типов дорог {len(self.looks)}, "
              f"префабов {len(self.prefab_paths)} ({time.time() - t0:.1f} с)")

        self.nodes = {}
        self.roads = []
        self.prefabs = []
        self.companies = []
        self.ferries = []
        self.parking = []      # (uid префаба, многоугольник [(x, z)] в мире)
        # сегменты
        self.seg = []          # (p0, p1, m0, m1, o0, o1)
        self.seg_y = []        # (y0, y1)
        self.seg_kind = []
        self.seg_owner = []    # uid дороги или префаба
        self.seg_lane = []     # номер полосы слева направо по ходу движения, -1 для префабов
        self.seg_nlanes = []
        self.seg_flags = []
        self.seg_rule = []     # индекс правила полосы префаба (toll_small, tr_bus_only…) в self.rules, 0 — нет
        self.rules = [""]
        self.rule_idx = {0: 0}
        self.seg_nodes = []    # (узел начала, узел конца) — uid узлов карты, 0 если внутри префаба
        self.explicit_next = defaultdict(list)

    # ---------- чтение секторов
    def load_sectors(self):
        t0 = time.time()
        _, files = self.fs.listdir("map/europe")
        bases = sorted(f for f in files if f.endswith(".base"))
        for f in bases:
            s = parse_sector(self.fs.read(f"map/europe/{f}"))
            for n in s.nodes:
                self.nodes[n.uid] = n
            self.roads += s.roads
            self.prefabs += s.prefabs
            self.companies += s.companies
            self.ferries += s.ferries
        print(f"[map] секторов {len(bases)}: дорог {len(self.roads)}, префабов {len(self.prefabs)}, "
              f"узлов {len(self.nodes)} ({time.time() - t0:.1f} с)")

    def add_seg(self, params, ys, kind, owner, lane, nlanes, flags, nodes, rule=0):
        if rule not in self.rule_idx:
            self.rule_idx[rule] = len(self.rules)
            self.rules.append(_token(rule))
        self.seg_rule.append(self.rule_idx[rule])
        self.seg.append(params)
        self.seg_y.append(ys)
        self.seg_kind.append(kind)
        self.seg_owner.append(owner)
        self.seg_lane.append(lane)
        self.seg_nlanes.append(nlanes)
        self.seg_flags.append(flags)
        self.seg_nodes.append(nodes)
        return len(self.seg) - 1

    # ---------- префабы
    def build_prefabs(self):
        t0 = time.time()
        ppd_cache = {}
        self.ports = defaultdict(list)   # uid узла → [(x, z, dx, dz, 'in'/'out', seg)]
        bad_transform = missing = 0
        for pf in self.prefabs:
            tok = token_str(pf.model)
            if tok not in ppd_cache:
                path = self.prefab_paths.get(tok)
                data = self.fs.read(path) if path else None
                try:
                    ppd_cache[tok] = parse_ppd(data) if data else None
                except ValueError:
                    ppd_cache[tok] = None
            ppd = ppd_cache[tok]
            if ppd is None or not ppd.nodes or not pf.nodes:
                missing += 1
                continue
            n_nodes = len(pf.nodes)
            if pf.origin >= len(ppd.nodes) or len(ppd.nodes) != n_nodes:
                missing += 1
                continue
            o = ppd.nodes[pf.origin]
            n0 = self.nodes.get(pf.nodes[0])
            if n0 is None:
                missing += 1
                continue
            f0 = quat_forward(n0.rot)
            delta = math.atan2(f0[1], f0[0]) - math.atan2(o.dz, o.dx)
            c, s = math.cos(delta), math.sin(delta)

            def tp(x, z, _o=o, _n=n0, _c=c, _s=s):
                lx, lz = x - _o.x, z - _o.z
                return _n.x + lx * _c - lz * _s, _n.z + lx * _s + lz * _c

            def td(dx, dz, _c=c, _s=s):
                return dx * _c - dz * _s, dx * _s + dz * _c

            # проверка: узлы ppd должны лечь на узлы карты
            map_of_ppd = [pf.nodes[(i - pf.origin) % n_nodes] for i in range(n_nodes)]
            ok = True
            for i, pn in enumerate(ppd.nodes):
                mn = self.nodes.get(map_of_ppd[i])
                if mn is None:
                    ok = False
                    break
                wx, wz = tp(pn.x, pn.z)
                if math.hypot(wx - mn.x, wz - mn.z) > 0.6:
                    ok = False
                    break
            if not ok:
                bad_transform += 1
                continue

            for ring in (ppd.parking or []):
                self.parking.append((pf.uid, [tp(x, z) for x, z in ring]))
            base_y = n0.y - o.y
            first = len(self.seg)
            # британские префабы (…_uk.ppd) уже нарисованы под левостороннее движение — не трогаем,
            # только помечаем участки (проверено: кольцевые там объезжаются в другую сторону)
            mark = SEG_LHT if pf.flags & PREFAB_LHT else 0
            lht = False
            for cv in ppd.curves:
                p0 = tp(cv.start[0], cv.start[2])
                p1 = tp(cv.end[0], cv.end[2])
                d0 = td(*cv.start_dir)
                d1 = td(*cv.end_dir)
                y0, y1 = cv.start[1] + base_y, cv.end[1] + base_y
                if lht:   # та же линия, обратно
                    p0, p1, d0, d1, y0, y1 = p1, p0, (-d1[0], -d1[1]), (-d0[0], -d0[1]), y1, y0
                dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                m0 = (d0[0] * dist, d0[1] * dist)
                m1 = (d1[0] * dist, d1[1] * dist)
                self.add_seg((p0, p1, m0, m1, 0.0, 0.0), (y0, y1),
                             KIND_PREFAB, pf.uid, -1, 0, cv.flags | mark, (0, 0), cv.traffic_rule)
            if lht:
                for ci in range(len(ppd.curves)):
                    self.explicit_next.setdefault(first + ci, [])
                for ci, cv in enumerate(ppd.curves):
                    for n in cv.next:
                        self.explicit_next[first + n].append(first + ci)
            else:
                for ci, cv in enumerate(ppd.curves):
                    self.explicit_next[first + ci] = [first + n for n in cv.next]
            for i, pn in enumerate(ppd.nodes):
                uid = map_of_ppd[i]
                nodes_list = list(self.seg_nodes[first:])
                ins, outs = (pn.outputs, pn.inputs) if lht else (pn.inputs, pn.outputs)
                for ci in ins:
                    a, b = self.seg_nodes[first + ci]
                    self.seg_nodes[first + ci] = (uid, b)
                    p0, _, m0, _, _, _ = self.seg[first + ci]
                    n = math.hypot(*m0) or 1.0
                    self.ports[uid].append((p0[0], p0[1], m0[0] / n, m0[1] / n, "in", first + ci))
                for ci in outs:
                    a, b = self.seg_nodes[first + ci]
                    self.seg_nodes[first + ci] = (a, uid)
                    _, p1, _, m1, _, _ = self.seg[first + ci]
                    n = math.hypot(*m1) or 1.0
                    self.ports[uid].append((p1[0], p1[1], m1[0] / n, m1[1] / n, "out", first + ci))
        print(f"[map] префабы: сегментов {len(self.seg)}, без описания {missing}, "
              f"не сошлись с узлами {bad_transform} ({time.time() - t0:.1f} с)")

    # ---------- дороги
    def _road_frame(self, rd):
        s = self.nodes.get(rd.start)
        e = self.nodes.get(rd.end)
        if s is None or e is None:
            return None
        f0 = quat_forward(s.rot)
        f1 = quat_forward(e.rot)
        # узел может смотреть «против» дороги
        if s.forward != rd.uid and s.backward == rd.uid:
            f0 = (-f0[0], -f0[1])
        if e.backward != rd.uid and e.forward == rd.uid:
            f1 = (-f1[0], -f1[1])
        dist = math.hypot(e.x - s.x, e.z - s.z)
        if dist < 0.05:
            return None
        return s, e, f0, f1, dist

    def _port_offsets(self, node, f, kind):
        """Боковые смещения портов префаба у узла node, идущих в направлении f."""
        res = []
        nx, nz = -f[1], f[0]
        for (x, z, dx, dz, k, seg) in self.ports.get(node.uid, ()):
            if k != kind or dx * f[0] + dz * f[1] < 0.8:
                continue
            o = (x - node.x) * nx + (z - node.z) * nz
            along = (x - node.x) * f[0] + (z - node.z) * f[1]
            if abs(along) > 3.0:
                continue
            res.append(o)
        res.sort(key=abs)
        return res

    def _side_cal(self, rd, side, n, calib):
        """Смещения полос стороны side по образцу типа дороги или по формуле; (смещения, 1 если формула)."""
        look = token_str(rd.look)
        nl, nr, road_off = self.looks.get(look, (None, None, 0.0))
        lht = bool(rd.flags & ROAD_LHT)
        cal = calib.get((look, side, n, lht))
        if cal is None and lht and calib.get((look, side, n, False)) is not None:
            cal = tuple(-x for x in reversed(calib[(look, side, n, False)]))
        if cal is not None:
            return cal, 0
        if side == "L" and nr == 0 or side == "R" and nl == 0:   # одностороння: полосы вокруг оси
            cal = tuple((k - (n - 1) / 2) * LANE_W for k in range(n))
        else:
            # road_offset — расстояние от линии узлов до внутренней кромки полосы (не половина)
            cal = tuple(road_off + (k + 0.5) * LANE_W for k in range(n))
            if lht:
                cal = tuple(-x for x in reversed(cal))
        return cal, 1

    def _offset_neighbor(self, rd, node, side, n, calib):
        """Смещения той же стороны у соседней дороги за узлом node (начало rd), если её road_offset другой."""
        other = node.backward if node.forward == rd.uid else node.forward
        nb = self._road_by_uid.get(other)
        if nb is None or nb is rd:
            return None
        look, nlook = token_str(rd.look), token_str(nb.look)
        if look == nlook or nlook not in self.looks or look not in self.looks:
            return None
        if self.looks[nlook][2] == self.looks[look][2]:
            return None
        if nb.end == node.uid:
            nside = side                       # сосед идёт в ту же сторону
        elif nb.start == node.uid:
            nside = "L" if side == "R" else "R"
        else:
            return None
        nl, nr, _ = self.looks[nlook]
        if (nr if nside == "R" else nl) != n:
            return None
        return self._side_cal(nb, nside, n, calib)[0]

    def build_roads(self):
        t0 = time.time()
        frames = []
        stats = defaultdict(list)   # (look, сторона, число полос) → [кортеж смещений]
        for rd in self.roads:
            # «скрытые» дороги и префабы не рисуются на карте игры, но по ним ездят — оставляем
            fr = self._road_frame(rd)
            frames.append(fr)
            if fr is None:
                continue
            s, e, f0, f1, dist = fr
            look = token_str(rd.look)
            nl, nr, _ = self.looks.get(look, (None, None, 0.0))
            ends = self._lane_ends(s, e, f0, f1)
            lht = bool(rd.flags & ROAD_LHT)
            for side, n in (("R", nr), ("L", nl)):
                for offs in ends[side]:
                    if offs and (n is None or len(offs) >= n):
                        cnt = n if n is not None else min(len(offs), 6)
                        if cnt:
                            # образцы смещений — отдельно для Британии (там по ходу едут слева)
                            stats[(look, side, cnt, lht)].append(tuple(sorted(offs[:cnt])))
        calib = {k: tuple(float(np.median([v[i] for v in vs])) for i in range(k[2])) for k, vs in stats.items()}
        self._road_by_uid = {rd.uid: rd for rd in self.roads}

        made = skipped = fallback = 0
        for rd, fr in zip(self.roads, frames):
            if fr is None:
                skipped += 1
                continue
            s, e, f0, f1, dist = fr
            look = token_str(rd.look)
            nl, nr, road_off = self.looks.get(look, (None, None, 0.0))
            # своя для каждой дороги (раньше бралась из прошлого цикла — флаг LHT стоял почти везде)
            lht = bool(rd.flags & ROAD_LHT)
            types_l, types_r = self.lane_types.get(look, ([], []))
            ends = self._lane_ends(s, e, f0, f1)
            p0, p1 = (s.x, s.z), (e.x, e.z)
            m0 = (f0[0] * dist, f0[1] * dist)
            m1 = (f1[0] * dist, f1[1] * dist)
            for side, n in (("R", nr), ("L", nl)):
                a, b = ends[side]
                if n is None:   # тип дороги неизвестен — число полос по портам префабов
                    n = min(len(a), len(b)) if a and b else max(len(a), len(b))
                    n = min(n, 6)
                if not n:
                    continue
                # берём n ближайших к оси портов и нумеруем полосы слева направо
                a = sorted(a[:n]) if len(a) >= n else None
                b = sorted(b[:n]) if len(b) >= n else None
                cal, fb = self._side_cal(rd, side, n, calib)
                fallback += fb
                # стык дорога-дорога с другим смещением: игра плавно сводит полосы по длине
                # дороги, у которой сосед стоит у начала (s). Здесь начало — s у «R» (a) и у «L» (b)
                prev = self._offset_neighbor(rd, s, side, n, calib)
                if prev is not None:
                    if side == "R" and a is None:
                        a = prev
                    elif side == "L" and b is None:
                        b = prev
                a = a or cal
                b = b or cal
                # полосы не для машин (рельсы, «без машин») — пропускаем; тип по порядку от оси
                types = types_r if side == "R" else types_l
                keep = list(range(n))
                if len(types) == n and any(not_for_trucks(t) for t in types):
                    rank = sorted(range(n), key=lambda k: abs(a[k]))          # ближняя к оси — тип [0]
                    bad = {rank[i] for i, t in enumerate(types) if not_for_trucks(t)}
                    keep = [k for k in range(n) if k not in bad]
                    a = [a[k] for k in keep]
                    b = [b[k] for k in keep]
                    n = len(keep)
                for k in range(n):
                    if side == "R":
                        params = (p0, p1, m0, m1, a[k], b[k])
                        ys = (s.y, e.y)
                        nodes = (s.uid, e.uid)
                    else:   # встречное направление: от конца к началу
                        params = (p1, p0, (-m1[0], -m1[1]), (-m0[0], -m0[1]), a[k], b[k])
                        ys = (e.y, s.y)
                        nodes = (e.uid, s.uid)
                    self.add_seg(params, ys, KIND_ROAD, rd.uid, k, n, SEG_LHT if lht else 0, nodes)
                    made += 1
        print(f"[map] дороги: полос {made}, пропущено дорог {skipped}, "
              f"без образца смещений {fallback} ({time.time() - t0:.1f} с)")

    def _lane_ends(self, s, e, f0, f1):
        """Смещения полос по портам префабов: R — по ходу дороги, L — встречные.
        Для каждой стороны пара (у начала движения, у конца движения)."""
        r_start = self._port_offsets(s, f0, "out")
        r_end = self._port_offsets(e, f1, "in")
        b0, b1 = (-f1[0], -f1[1]), (-f0[0], -f0[1])
        l_start = self._port_offsets(e, b0, "out")
        l_end = self._port_offsets(s, b1, "in")
        return {"R": (r_start, r_end), "L": (l_start, l_end)}

    # ---------- связи
    def link(self):
        t0 = time.time()
        n = len(self.seg)
        ends = np.zeros((n, 4))
        starts = np.zeros((n, 4))
        for i, s in enumerate(self.seg):
            starts[i] = seg_point(s, 0.0)
            ends[i] = seg_point(s, 1.0)
        cell = 4.0
        grid = defaultdict(list)
        for i in range(n):
            grid[(int(starts[i, 0] // cell), int(starts[i, 1] // cell))].append(i)
        succ = [None] * n
        tol = 1.6
        for i in range(n):
            ex, ez, dx, dz = ends[i]
            cx, cz = int(ex // cell), int(ez // cell)
            found = set(self.explicit_next.get(i, ()))
            for gx in (cx - 1, cx, cx + 1):
                for gz in (cz - 1, cz, cz + 1):
                    for j in grid.get((gx, gz), ()):
                        if j == i or j in found:
                            continue
                        sx, sz, sdx, sdz = starts[j]
                        if (sx - ex) ** 2 + (sz - ez) ** 2 > tol * tol:
                            continue
                        if sdx * dx + sdz * dz < 0.85:
                            continue
                        found.add(j)
            succ[i] = sorted(found)
        self.starts, self.ends, self.succ = starts, ends, succ
        dead = sum(1 for x in succ if not x)
        print(f"[map] связи: сегментов {n}, тупиков {dead} ({time.time() - t0:.1f} с)")

    def save(self, path: Path):
        n = len(self.seg)
        arr = np.array([(p0[0], p0[1], p1[0], p1[1], m0[0], m0[1], m1[0], m1[1], o0, o1)
                        for (p0, p1, m0, m1, o0, o1) in self.seg], dtype=np.float64).reshape(n, 10)
        lengths = np.array([seg_length(s) for s in self.seg], dtype=np.float32)
        succ_ptr = np.zeros(n + 1, dtype=np.int64)
        for i, sc in enumerate(self.succ):
            succ_ptr[i + 1] = succ_ptr[i] + len(sc)
        succ_idx = np.fromiter((j for sc in self.succ for j in sc), dtype=np.int32, count=int(succ_ptr[-1]))
        companies = []
        pf_nodes = {p.uid: p.nodes for p in self.prefabs}
        for c in self.companies:
            nd = self.nodes.get(c.node)
            if nd is not None:
                companies.append((token_str(c.city), token_str(c.name), c.prefab, nd.x, nd.z,
                                  tuple(pf_nodes.get(c.prefab, ()))))
        data = {
            "version": CACHE_VERSION,
            "geom": arr,
            "y": np.array(self.seg_y, dtype=np.float32).reshape(n, 2),
            "kind": np.array(self.seg_kind, dtype=np.int8),
            "owner": np.array(self.seg_owner, dtype=np.uint64),
            "lane": np.array(self.seg_lane, dtype=np.int8),
            "nlanes": np.array(self.seg_nlanes, dtype=np.int8),
            "flags": np.array(self.seg_flags, dtype=np.uint32),
            "rule": np.array(self.seg_rule, dtype=np.uint16),
            "rules": self.rules,
            "nodes": np.array(self.seg_nodes, dtype=np.uint64).reshape(n, 2),
            "length": lengths,
            "succ_ptr": succ_ptr,
            "succ_idx": succ_idx,
            "companies": companies,
            "parking": self.parking,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
        print(f"[map] сохранено: {path} ({path.stat().st_size / 1e6:.0f} МБ)")


def build(game_dir: str = DEFAULT_GAME, out: Path | None = None) -> Path:
    t0 = time.time()
    b = Builder(game_dir)
    b.load_sectors()
    b.build_prefabs()
    b.build_roads()
    b.link()
    out = out or cache_path()
    b.save(out)
    print(f"[map] готово за {time.time() - t0:.0f} с")
    return out


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_GAME)
