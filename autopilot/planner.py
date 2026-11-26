"""Планировщик: где мы на карте, куда едем дальше, перестроения.

Выход — путь впереди: точки (x, z) через ~1 м, кривизна, расстояние до манёвра.

Выбор на развилках:
  * есть маршрут (к месту доставки груза) — едем по нему, заранее перестраиваясь в нужную полосу;
  * маршрута нет — едем «прямо», а включённый водителем поворотник означает намерение:
    есть соседняя полоса — перестроиться в неё, нет — повернуть в ту сторону на ближайшей развилке.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .map.lanemap import LaneMap
from .route import Router

LEFT, RIGHT = -1, 1


@dataclass
class Path:
    xz: np.ndarray            # (n, 2) точки через ~1 м от проекции машины вперёд
    s: np.ndarray             # расстояние вдоль пути
    curvature: np.ndarray     # 1/м, + = поворот вправо
    segs: list                # сегменты, по которым идёт путь (без учёта перестроения)
    lateral_error: float      # насколько машина правее своей полосы, м
    turn_ahead: int = 0       # LEFT/RIGHT — поворот на ближайшей развилке (для поворотника)
    turn_distance: float = 1e9
    lane_change: int = 0      # идёт перестроение: LEFT/RIGHT
    end_of_road: float = 1e9  # расстояние до тупика/конца маршрута
    notes: list = field(default_factory=list)
    curv_speed: np.ndarray | None = None   # кривизна для выбора скорости (без изгиба перестроения)
    # сколько ещё можно сдвинуться влево/вправо от пути (м) — до встречки с островками между ними
    room_l: np.ndarray | None = None
    room_r: np.ndarray | None = None


def _curvature(xz: np.ndarray) -> np.ndarray:
    if len(xz) < 3:
        return np.zeros(len(xz))
    d1 = np.gradient(xz, axis=0)
    d2 = np.gradient(d1, axis=0)
    num = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    den = np.power(np.hypot(d1[:, 0], d1[:, 1]), 3)
    den[den < 1e-9] = 1e-9
    k = num / den
    # сгладить шум дискретизации
    w = np.ones(7) / 7
    return np.convolve(np.pad(k, 3, mode="edge"), w, mode="valid")


def _heading(v) -> float:
    return math.atan2(v[1], v[0])


def _angle_diff(a: float, b: float) -> float:
    return (b - a + math.pi) % (2 * math.pi) - math.pi


def _smooth_steps(xz: np.ndarray) -> np.ndarray:
    """Ступеньки в пути — когда в карте полоса кончается, а продолжение начинается на 2–6 м
    вбок в той же точке (мягкое продолжение тупика). Как есть это излом «3 м вбок на 0 м
    вперёд»: автопилот видит крутой поворот, тормозит почти до нуля и дёргает руль во
    вторую полосу. Сглаживаем: путь заранее плавно съезжает на новую полосу, как при
    перестроении — на 15 м пути на каждый метр сдвига (40–90 м). Вес сдвига зависит от
    расстояния до ступеньки, а не от того, где начинается путь, поэтому от кадра к кадру
    путь не «сжимается»: тягач плавно уходит на новую полосу ещё до стыка."""
    if len(xz) < 3:
        return xz
    d = np.diff(xz, axis=0)
    step = np.hypot(d[:, 0], d[:, 1])
    # ступенька — шаг, у которого большая часть поперёк предыдущего направления (≥0.35 м на ~1 м
    # пути; в настоящем повороте даже радиусом 10 м поперёк выходит ~0.1 м), или просто длинный шаг
    tprev = np.vstack([d[:1], d[:-1]])
    tprev = tprev / np.maximum(np.hypot(tprev[:, 0], tprev[:, 1]), 1e-9)[:, None]
    side = np.abs(d[:, 0] * -tprev[:, 1] + d[:, 1] * tprev[:, 0])
    jumps = np.nonzero((step > 1.6) | (side > 0.35))[0]
    if len(jumps) == 0:
        return xz
    xz = xz.copy()
    for k in jumps:
        a, b = xz[k], xz[k + 1]
        if k >= 1:
            t = xz[k] - xz[k - 1]
            t = t / (np.hypot(*t) or 1.0)
        else:
            t = (b - a) / (np.hypot(*(b - a)) or 1.0)
        jump = (b - a) - t * float((b - a) @ t)    # поперечная часть шага
        size = float(np.hypot(*jump))
        if size < 0.3:
            continue
        L = float(np.clip(15.0 * size, 25.0, 90.0))   # точки пути — через ~1 м
        dist = (k - np.arange(k + 1)).astype(float)    # сколько точек до ступеньки
        u = np.clip(1.0 - dist / L, 0.0, 1.0)
        w = u * u * (3 - 2 * u)
        xz[: k + 1] += w[:, None] * jump[None, :]
    return xz


CENTER_BIAS = 0.0        # на узкой двусторонней держимся на столько ближе к осевой, м
SWING_R_MAX = 35.0      # на поворотах круче этого радиуса прицеп срезает угол — путь выносим наружу


def _swing_wide(xz: np.ndarray, L: float, max_shift: float = 1.0, room_l=None, room_r=None):
    """Сдвинуть путь наружу на крутых поворотах на половину «срезания» прицепа R − √(R² − L²).
    Возвращает (путь, сдвиг влево по точкам) или None — сдвигать нечего."""
    k = np.abs(_curvature(xz))
    if len(k) < 5 or float(np.max(k)) < 1.0 / SWING_R_MAX:
        return None
    # сглаживаем по ~15 м: сдвиг набирается до поворота и уходит после
    w = 15
    ks = np.convolve(np.pad(k, w, mode="edge"), np.ones(2 * w + 1) / (2 * w + 1), mode="valid")
    R = 1.0 / np.maximum(ks, 1e-4)
    off = np.where(R > L + 0.5, R - np.sqrt(np.maximum(R * R - L * L, 0.0)), L)
    shift = np.clip(0.5 * off, 0.0, max_shift)
    # R 35…60 — вынос набирается плавно (14.11: съезд с изгибом R≈40 — прицеп и задние колёса
    # тягача по левому бордюру, у столба); круче 35 — полностью, как раньше
    shift *= np.clip((SWING_R_MAX - R) / max(SWING_R_MAX - 35.0, 1e-6), 0.0, 1.0)   # 26.11: было деление на 0
    shift = np.convolve(np.pad(shift, 6, mode="edge"), np.ones(13) / 13, mode="valid")
    if float(shift.max()) < 0.15:
        return None
    # к центру поворота смотрит вторая производная; наружу — против неё
    a = np.zeros_like(xz)
    a[1:-1] = xz[2:] - 2 * xz[1:-1] + xz[:-2]
    a[0], a[-1] = a[1], a[-2]
    d = np.gradient(xz, axis=0)
    d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
    nrm = np.stack([-d[:, 1], d[:, 0]], axis=1)
    side = np.sign(np.sum(a * nrm, axis=1))           # +1 — центр слева
    side = np.convolve(np.pad(side, 6, mode="edge"), np.ones(13) / 13, mode="valid")
    # первые метры — без рывка: сдвиг набирается от тягача
    ramp = np.clip(np.arange(len(xz)) / 8.0, 0.0, 1.0)
    left = side * shift * ramp                         # + — влево (наружу правого поворота)
    if room_l is not None:
        left = np.clip(left, -room_r, room_l)
        # у островка места нет — сдвиг уходит плавно, а не ступенькой
        left = np.convolve(np.pad(left, 4, mode="edge"), np.ones(9) / 9, mode="valid")
        left = np.clip(left, -room_r, room_l)
    return xz - nrm * left[:, None], left


SIDE_ROOM_MAX = 9.0
EDGE_GAP = 12.5         # нет ни одной полосы ближе стольких метров с этой стороны — там край дороги
EDGE_ROOM = 0.5         # к краю дороги путь выносим не больше чем на столько, м
ROOM_SLOPE = 1.0        # м места на метр расстояния до встречки сверх 6 м (подобрано по ночным заездам 12.11)
ROOM_AHEAD = 5          # место берём наименьшее на столько метров вперёд (там кабина)
ROOM_BACK = 0
ROOM_NOSE = 0.6         # у носа (встречка в 6 м) — на столько правее «0.35»


_OBST = None


def obstacles() -> list:
    """Известные препятствия, которых нет в карте (островки, блоки): data/obstacles.json —
    [{"x", "z", "r", "right": м держаться правее (− левее), "note"}]."""
    global _OBST
    if _OBST is None:
        import json
        from pathlib import Path as _P
        f = __import__("autopilot.paths", fromlist=["DATA"]).DATA / "obstacles.json"
        try:
            _OBST = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _OBST = []
    return _OBST


def _room_from_gap(D: float) -> float:
    """Сколько можно сдвинуть тягач в сторону встречной полосы, до которой D м (между осями полос).
    Между встречными на развилках стоят бетонные островки (порт Гамбурга, 12.11): 6 м между осями —
    островок у самой разметки, места ~0.35 м; от ~7 м — до 1.4 м."""
    if D < 5.5:
        return 0.3                       # обычная двухполосная дорога без островка
    # нос развилки: встречка в ~6 м — уходим даже правее своей полосы (12.11: при −0.65 м задели)
    return float(np.clip((D - 6.0) * ROOM_SLOPE + 0.35 - ROOM_NOSE, -0.8, 1.4))


class Planner:
    def __init__(self, lanemap: LaneMap, router: Router | None = None):
        self.m = lanemap
        self.router = router
        self.seg = -1
        self.t = 0.0
        self.route: list[int] | None = None      # последовательность сегментов
        self.route_index: dict[int, int] = {}
        self.route_i = 0
        self.lc_dir = 0                          # текущее перестроение
        self.lc_target = -1
        self.lc_start_s = 0.0
        self.lc_progress = 0.0
        self.intent = 0                          # намерение водителя (поворотник) в свободном режиме
        self.approach_seg = -1                   # полоса, к которой выезжаем со двора
        self.events: list[str] = []              # для журнала событий
        self.lane_free = lambda direction: ""    # что мешает перестроиться (зеркала), '' — можно
        self.wait_msg = ""
        self.last_xz = None
        self.allow_approach = False              # включается в настройках («выезд со двора»)
        self.allow_approach_force = False        # выезд со стоянки после сна
        self.fixed_xz = None                     # свой путь (заезд на стоянку), мировые точки
        self.fixed_stop_s = 0.0                  # где на нём остановиться
        self.planned: list[int] = []             # сегменты, по которым прошлый раз проложили путь
        self._pts_cache: dict[int, tuple] = {}

    # ---------------- служебное
    def _pts(self, seg: int):
        c = self._pts_cache.get(seg)
        if c is None:
            if len(self._pts_cache) > 4000:
                self._pts_cache.clear()
            c = self.m.points(seg, 1.0)
            self._pts_cache[seg] = c
        return c

    def _turn_of(self, seg: int) -> float:
        """Изменение курса по сегменту, радианы (+ вправо)."""
        pts, dirs = self._pts(seg)
        return _angle_diff(_heading(dirs[0]), _heading(dirs[-1]))

    def _has_future(self, seg: int, need: float = 600.0) -> bool:
        """Можно ли от сегмента проехать хотя бы need метров (кэшируется)."""
        cache = self.__dict__.setdefault("_future_cache", {})
        r = cache.get(seg)
        if r is not None:
            return r
        best = {seg: float(self.m.length[seg])}
        stack = [seg]
        ok = False
        steps = 0
        while stack and steps < 400:
            steps += 1
            a = stack.pop()
            if best[a] >= need:
                ok = True
                break
            for b in self.m.successors(a):
                d = best[a] + float(self.m.length[b])
                if d > best.get(b, -1.0):
                    best[b] = d
                    stack.append(b)
        if len(cache) > 20000:
            cache.clear()
        cache[seg] = ok
        return ok

    def set_route(self, route: list[int] | None):
        self.route = route
        self.route_index = {} if route is None else {s: i for i, s in enumerate(route)}
        self.route_i = 0
        self._side_index = None

    def _route_pos(self, seg: int) -> int | None:
        """Позиция сегмента в маршруте (не раньше уже пройденного места).
        Соседняя полоса той же дороги (обгон по левому ряду) — тоже «на маршруте», с позицией
        полосы рядом: иначе любой обгон считался бы съездом с маршрута и путь строился бы заново."""
        if self.route is None:
            return None
        i = self.route_index.get(seg)
        if i is None:
            if getattr(self, "_side_index", None) is None:
                side = {}
                for k, sg in enumerate(self.route):
                    if self.m.kind[sg] != 0:
                        continue
                    for nb in self.m.neighbors(sg):
                        if nb >= 0 and nb not in self.route_index:
                            side.setdefault(nb, k)
                            for nb2 in self.m.neighbors(nb):
                                if nb2 >= 0 and nb2 not in self.route_index:
                                    side.setdefault(nb2, k)
                self._side_index = side
            i = self._side_index.get(seg)
        return i if i is not None and i >= self.route_i - 2 else None

    def can_overtake(self) -> str:
        """'' — можно уйти на обгон (влево; в Британии — вправо); иначе почему нельзя."""
        if self.fixed_xz is not None or self.lc_dir:
            return "занят"
        if self.seg < 0 or self.m.kind[self.seg] != 0:
            return "не на дороге"
        fast = self.fast_side()
        nb = self.m.neighbors(self.seg)
        left = nb[0] if fast == LEFT else nb[1]
        if left < 0:
            return "нет ряда для обгона"
        if float(self.m.length[self.seg]) * (1.0 - self.t) < 80.0 and not self.m.successors(left):
            return "ряд для обгона кончается"
        # маршруту скоро нужен съезд/развилка: обгон не начинаем, если до неё меньше 1.5 км
        if self.route is not None:
            i = self._route_pos(self.seg)
            if i is None:
                return "не на маршруте"
            dist = float(self.m.length[self.seg]) * (1.0 - self.t)
            for a, b in zip(self.route[i:], self.route[i + 1:]):
                if self.m.kind[b] != 0 and len(self.m.successors(a)) > 1:
                    return "впереди развилка"
                if b == self.m.neighbors(a)[1 if fast == LEFT else 0]:
                    return "маршрут уходит в сторону от обгона"
                dist += float(self.m.length[b])
                if dist > 1500.0:
                    break
        return ""

    def off_route(self) -> bool:
        return self.route is not None and self.seg >= 0 and self._route_pos(self.seg) is None

    # ---------------- локализация
    def localize(self, x, z, fx, fz) -> bool:
        prefer: dict[int, float] = {}
        if self.seg >= 0:
            # там, куда сами собирались ехать, — сильнее всего: на развилке обе ветки первые
            # метры лежат друг на друге, и «ближайшая» может оказаться съездом
            for sg in self.planned[:12]:
                prefer[sg] = 2.0
            prefer[self.seg] = 2.0
            for a in self.m.successors(self.seg):
                prefer.setdefault(a, 0.6)
                for b in self.m.successors(a):
                    prefer.setdefault(b, 0.6)
            for nb in self.m.neighbors(self.seg):
                if nb >= 0:
                    prefer.setdefault(nb, 0.5)
            if self.lc_target >= 0:
                prefer[self.lc_target] = 1.0
                for a in self.m.successors(self.lc_target):
                    prefer.setdefault(a, 1.0)
        if self.route is not None:
            for sg in self.route[self.route_i:self.route_i + 8]:
                prefer[sg] = 2.5
        r = self.m.locate(x, z, fx, fz, prefer=prefer)
        if r is None:
            self.seg = -1
            return False
        seg, t, dist, lat = r
        if dist > 8.0:
            self.seg = -1
            return False
        if self.lc_dir and (seg == self.lc_target or seg in self.m.successors(self.lc_target)):
            # уже над целевой полосой, но манёвр ещё не закончен — «своей» пока считаем старую
            if seg != self.lc_target:
                self.lc_target = seg
            return True
        self.seg, self.t = seg, t
        rp = self._route_pos(seg)
        if rp is not None:
            self.route_i = rp
        return True

    # ---------------- выбор следующего сегмента
    def _choose_next(self, seg: int, route_pos: int | None, intent: int):
        succ = self.m.successors(seg)
        if not succ:
            return None, route_pos
        if self.route is not None:
            if route_pos is not None:
                nxt = route_pos + 1
                if nxt < len(self.route) and self.route[nxt] in succ:
                    return self.route[nxt], nxt
            # вернуться на маршрут, если он рядом
            on = [(self._route_pos(x), x) for x in succ]
            on = [(i, x) for i, x in on if i is not None]
            if on:
                i, x = min(on)
                return x, i
        if len(succ) == 1:
            return succ[0], None if self.route is None else route_pos
        # не сворачивать в тупики (заезды на склады, обрывы карты)
        alive = [x for x in succ if self._has_future(x)]
        if alive:
            succ = alive
        # на пунктах оплаты/границы — не в кассу для легковых и не в автобусную полосу
        ours = [x for x in succ if not self.m.no_truck[x]]
        if ours:
            succ = ours
        turns = [(self._turn_of(s), s) for s in succ]
        if intent == LEFT:
            pick = min(turns)[1]
        elif intent == RIGHT:
            pick = max(turns)[1]
        else:
            pick = min(turns, key=lambda ts: abs(ts[0]))[1]
        return pick, None if self.route is None else route_pos

    def _walk(self, seg: int, t: float, horizon: float, intent: int):
        """Точки вдоль полосы от (seg, t) вперёд на horizon метров."""
        pts, _ = self._pts(seg)
        i0 = int(round(t * (len(pts) - 1)))
        chunks = [pts[i0:]]
        segs = [seg]
        total = max(0.0, float(self.m.length[seg]) * (1 - t))
        turn_ahead, turn_dist = 0, 1e9
        end = 1e9
        route_pos = self._route_pos(seg)
        cur = seg
        while total < horizon:
            nxt, route_pos = self._choose_next(cur, route_pos, intent)
            if nxt is None:
                end = total
                break
            if len(self.m.successors(cur)) > 1 and turn_ahead == 0:
                ang = self._turn_of(nxt)
                if abs(ang) > math.radians(25):
                    turn_ahead = RIGHT if ang > 0 else LEFT
                    turn_dist = total
            p, _ = self._pts(nxt)
            chunks.append(p[1:])
            segs.append(nxt)
            total += float(self.m.length[nxt])
            cur = nxt
            if len(segs) > 60:
                break
        xz = _smooth_steps(np.concatenate(chunks))
        return xz, segs, turn_ahead, turn_dist, end

    # ---------------- перестроение
    def request_lane_change(self, direction: int) -> bool:
        if self.seg < 0 or self.lc_dir:
            return False
        left, right = self.m.neighbors(self.seg)
        tgt = left if direction == LEFT else right
        if tgt < 0:
            return False
        if self.last_xz is not None:
            d_t = self.m.project(tgt, *self.last_xz)[0]
            if d_t > 8.0:
                return False          # «соседняя» полоса на деле далеко (другая проезжая часть)
        busy = self.lane_free(direction)
        if busy:
            msg = f"жду перестроения {'влево' if direction < 0 else 'вправо'}: {busy}"
            if msg != self.wait_msg:
                self.events.append(msg)
            self.wait_msg = msg
            return False
        self.wait_msg = ""
        self.lc_dir, self.lc_target = direction, tgt
        self.events.append(f"перестроение начато: {'влево' if direction < 0 else 'вправо'} {self.seg}→{tgt}")
        self.lc_progress = 0.0
        return True

    def cancel_lane_change(self, why: str = ""):
        import time as _t
        self.last_lc_t = _t.time()
        if self.lc_dir:
            self.events.append(f"перестроение снято: {why}")
        self.lc_dir, self.lc_target = 0, -1
        self.planned = []

    def _two_way_single(self, seg: int) -> int:
        """Узкая двусторонняя (ровно две полосы дороги: туда и обратно) — с какой стороны встречная:
        −1 слева, +1 справа (Британия); 0 — не такая дорога. Флаг LHT в карте ненадёжен — по геометрии."""
        cache = self.__dict__.setdefault("_tw_cache", {})
        r = cache.get(seg)
        if r is None:
            own = int(self.m.owner[seg])
            # полосы одной дороги лежат рядом по номерам — ищем в окрестности, а не по всей карте
            lo, hi = max(0, seg - 8), min(self.m.n, seg + 9)
            other = [q for q in range(lo, hi) if q != seg and int(self.m.owner[q]) == own]
            r = 0
            if len(other) == 1:
                p, d = self.m.points(seg, 2.0)
                po, do = self.m.points(other[0], 2.0)
                i = len(p) // 2
                j = int(np.argmin(np.hypot(po[:, 0] - p[i][0], po[:, 1] - p[i][1])))
                if float(do[j][0] * d[i][0] + do[j][1] * d[i][1]) < -0.7:      # встречная
                    side = (po[j][0] - p[i][0]) * -d[i][1] + (po[j][1] - p[i][1]) * d[i][0]   # + справа
                    r = 1 if side > 0 else -1
            if len(cache) > 20000:
                cache.clear()
            cache[seg] = r
        return r

    def _side_room(self, xz: np.ndarray, own: set, upto: float = 70.0):
        """Место слева/справа от пути до встречных полос (по точкам пути)."""
        n = len(xz)
        rl = np.full(n, SIDE_ROOM_MAX)
        rr = np.full(n, SIDE_ROOM_MAX)
        if n < 3:
            return rl, rr
        cache = self.__dict__.setdefault("_room_cache", {})
        if len(cache) > 6000:
            cache.clear()
        d = np.gradient(xz, axis=0)
        d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
        s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xz, axis=0).T))])
        idx = [i for i in range(0, n, 2) if s[i] <= upto]
        ks, vl, vr = [], [], []
        for i in idx:
            x, z = float(xz[i, 0]), float(xz[i, 1])
            key = (round(x / 1.5), round(z / 1.5), round(math.atan2(d[i, 0], d[i, 1]) / 0.3))
            r = cache.get(key)
            if r is None:
                tx, tz = float(d[i, 0]), float(d[i, 1])
                best_l = best_r = SIDE_ROOM_MAX
                any_l = any_r = 99.0                       # ближайшая любая полоса вдоль нас с каждой стороны
                for sg in self.m.segs_near(x, z, 14.0):
                    sg = int(sg)
                    if sg in own:
                        continue
                    dist, t, p, dd, _ = self.m.project(sg, x, z)
                    if dist > 13.0 or not (0.01 < t < 0.99):
                        continue
                    al = float(dd[0] * tx + dd[1] * tz)
                    side = (p[0] - x) * -tz + (p[1] - z) * tx   # + — справа
                    if abs(side) > 1.0:
                        if side > 0:
                            any_r = min(any_r, side)
                        else:
                            any_l = min(any_l, -side)
                    if al > -0.7:
                        continue                           # не встречная (попутная, поперечная)
                    room = _room_from_gap(abs(side))
                    if side > 0:
                        best_r = min(best_r, room)
                    else:
                        best_l = min(best_l, room)
                # с этой стороны полос нет — там край дороги (бордюр, забор): почти не выносить
                # (12.11, Вена: перед левым поворотом уводило вправо на 1.4 м — в забор)
                # только справа: при правостороннем движении справа обычно бордюр, а слева без полос —
                # разделительная или площадка (порт Гамбурга: слева открыто, прицепу нужен вынос туда)
                if any_r > EDGE_GAP and best_r >= SIDE_ROOM_MAX:
                    best_r = EDGE_ROOM
                r = (best_l, best_r)
                cache[key] = r
            ks.append(i); vl.append(r[0]); vr.append(r[1])
        if ks:
            ii = np.arange(n)
            rl = np.interp(ii, ks, vl, right=SIDE_ROOM_MAX)
            rr = np.interp(ii, ks, vr, right=SIDE_ROOM_MAX)
        for ob in obstacles():
            near = np.hypot(xz[:, 0] - ob["x"], xz[:, 1] - ob["z"]) < ob.get("r", 6.0)
            if not near.any():
                continue
            v = float(ob.get("right", 0.0))
            if v > 0:
                rl = np.where(near, np.minimum(rl, -v), rl)      # влево нельзя даже на 0 — правее на v
                rr = np.where(near, np.maximum(rr, v + 0.6), rr)  # а справа место, значит, есть
            elif v < 0:
                rr = np.where(near, np.minimum(rr, v), rr)
                rl = np.where(near, np.maximum(rl, -v + 0.6), rl)
        if ks or obstacles():
            # тягач длинный, кабина впереди точки пути: место берём наименьшее на ±6 м
            a_, b_ = ROOM_BACK, ROOM_AHEAD
            rl = np.array([rl[max(0, j - a_):j + b_ + 1].min() for j in range(n)])
            rr = np.array([rr[max(0, j - a_):j + b_ + 1].min() for j in range(n)])
        return rl, rr

    # ---------------- главный вызов
    def plan(self, x, z, fx, fz, speed: float, intent: int = 0) -> Path | None:
        self.last_xz = (x, z)
        if not self.localize(x, z, fx, fz):
            if self.fixed_xz is not None:
                return self._fixed_plan(x, z)
            return (self._approach(x, z, fx, fz, speed, intent)
                    if (self.allow_approach or self.allow_approach_force) else None)
        if self.fixed_xz is not None:
            return self._fixed_plan(x, z)
        self.approach_seg = -1
        horizon = max(160.0, abs(speed) * 13.0)       # на 110 км/ч — ~400 м: успеть сбросить к повороту
        dist, t, p, d, lat = self.m.project(self.seg, x, z)

        # маршрут требует соседнюю полосу?
        if self.route is not None and not self.lc_dir:
            want = self._route_lane_change()
            if want:
                self.request_lane_change(want)

        xz, segs, turn_ahead, turn_dist, end = self._walk(self.seg, t, horizon, intent if not self.lc_dir else 0)
        # путь мог заранее съехать к новой полосе (ступенька в карте) — ошибка считается от него
        if len(xz) >= 2:
            p0, _ = self._pts(self.seg)
            raw0 = p0[min(int(round(t * (len(p0) - 1))), len(p0) - 1)]
            tdir = xz[1] - xz[0]
            tdir = tdir / (np.hypot(*tdir) or 1.0)
            sh = xz[0] - raw0
            lat -= float(sh[0] * -tdir[1] + sh[1] * tdir[0])
        lc = 0
        if self.lc_dir and self.lc_target >= 0:
            dist2, t2, _, _, e = self.m.project(self.lc_target, x, z)
            # проехали конец участка целевой полосы — цель переходит на её продолжение
            for _ in range(4):
                if t2 < 0.995:
                    break
                succ = self.m.successors(self.lc_target)
                if not succ:
                    break
                best = None
                for sg in succ:
                    d_, t_, _, _, e_ = self.m.project(sg, x, z)
                    if best is None or d_ < best[0]:
                        best = (d_, sg, t_, e_)
                dist2, self.lc_target, t2, e = best
            busy = self.lane_free(self.lc_dir) if self.lc_progress < 0.5 else ""
            if busy:
                self.cancel_lane_change(f"в зеркале {busy} — возвращаюсь")
            elif dist2 > 12.0:
                self.cancel_lane_change(f"целевая полоса далеко ({dist2:.1f} м)")
            else:
                xz2, segs2, ta2, td2, end2 = self._walk(self.lc_target, t2, horizon, intent)
                # путь по целевой полосе, сдвинутый на текущее смещение, которое плавно уходит в ноль
                L = float(np.clip(abs(speed) * 4.0, 35.0, 110.0))
                # тягач может отставать от плана — не сжимаем манёвр круче, чем позволяет
                # оставшееся смещение (иначе путь резко изгибается и руль дёргает)
                remaining = max(L * (1.0 - self.lc_progress), 8.0 * abs(e) + 20.0)
                d = np.gradient(xz2, axis=0)
                d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
                nrm = np.stack([-d[:, 1], d[:, 0]], axis=1)
                u = np.clip(np.arange(len(xz2)) / remaining, 0.0, 1.0)
                shift = e * (1.0 - u * u * (3 - 2 * u))
                xz = xz2 + nrm * shift[:, None]
                segs, turn_ahead, turn_dist, end = segs2, ta2, td2, end2
                lat = e
                lc = self.lc_dir
                lane_xz = xz2
                if self.lc_progress >= 0.9 and abs(e) < 0.5:
                    self.seg, self.t = self.lc_target, t2
                    self.cancel_lane_change("готово")

        curv_speed = None
        if lc and len(lane_xz) >= 3:
            k2 = _curvature(lane_xz)
            curv_speed = np.interp(np.arange(len(xz)), np.arange(len(k2)), k2)
        if not lc:
            self.planned = list(segs)
        else:
            self.planned = []
        # крутой поворот с прицепом — шире: прицеп срезает угол внутрь (12.11 в порту Гамбурга дважды
        # зацепил островок на правом повороте R21). Скорость по-прежнему по кривизне самой полосы
        room_l = room_r = None
        # место до встречки нужно только для сдвига прицепа на крутых поворотах и у известных
        # препятствий — на прямых и плавных не считаем (12.11: +5 мс на такт, разметка на дороге лагала)
        need_room = False
        if not lc and len(xz) >= 12:
            near_xz = xz[: min(len(xz), 70)]
            if getattr(self, "swing_len", 0.0) > 4.0 and float(np.max(np.abs(_curvature(near_xz)))) > 1.0 / SWING_R_MAX:
                need_room = True
            else:
                for ob in obstacles():
                    if float(np.min(np.hypot(near_xz[:, 0] - ob["x"], near_xz[:, 1] - ob["z"]))) < ob.get("r", 6.0) + 10:
                        need_room = True
                        break
        if need_room:
            try:
                room_l, room_r = self._side_room(xz, set(int(q) for q in segs))
            except Exception:
                room_l = room_r = None
        if not lc and len(xz) >= 12 and getattr(self, "swing_len", 0.0) > 4.0:
            sw = _swing_wide(xz, self.swing_len, room_l=room_l, room_r=room_r)
            if sw is not None:
                curv_speed = _curvature(xz)
                xz, left = sw
                if room_l is not None:
                    # остаток для регулятора руля (может быть < 0 — тогда он тоже держит правее)
                    room_l = room_l - left
                    room_r = room_r + left
        # места меньше нуля (известное препятствие, нос развилки), а сдвига для прицепа не было —
        # уйти в сторону самим
        if room_l is not None and not lc and (float(room_l.min()) < 0 or float(room_r.min()) < 0):
            off = np.maximum(-room_r, 0.0) - np.maximum(-room_l, 0.0)       # + влево
            off = np.convolve(np.pad(off, 6, mode="edge"), np.ones(13) / 13, mode="valid")
            off = np.where(room_l < 0, np.minimum(off, room_l), off)
            off = np.where(room_r < 0, np.maximum(off, -room_r), off)
            off *= np.clip(np.arange(len(xz)) / 6.0, 0.3, 1.0)
            if float(np.abs(off).max()) > 0.05:
                if curv_speed is None:
                    curv_speed = _curvature(xz)
                d_ = np.gradient(xz, axis=0)
                d_ /= np.maximum(np.hypot(d_[:, 0], d_[:, 1]), 1e-9)[:, None]
                xz = xz - np.stack([-d_[:, 1], d_[:, 0]], axis=1) * off[:, None]
                room_l = room_l - off
                room_r = room_r + off
        # ручной сдвиг пути вбок (м, + вправо) — data/cmd.txt «bias 0.8», для узких мест
        bias = float(getattr(self, "lat_bias", 0.0))
        # узкая дорога «полоса туда, полоса обратно»: полоса в данных 4.5 м, а настоящая уже — у кромки
        # столбы и бордюры (14.11 Дуйсбург, промзона: в полосе ±0.2 м, а правым углом в деревянный
        # столб). Держимся ближе к осевой, как водитель; плавно, без рывка на стыках
        want_c = 0.0
        if segs and not lc:
            s0 = int(segs[0])
            if int(self.m.kind[s0]) == 0 and int(self.m.nlanes[s0]) == 1:
                want_c = CENTER_BIAS * self._two_way_single(s0)       # в сторону встречной полосы
        cb = float(getattr(self, "_center_bias", 0.0))
        cb += max(-0.01, min(0.01, want_c - cb))
        self._center_bias = cb
        bias += cb
        if bias and len(xz) >= 3:
            if curv_speed is None:
                curv_speed = _curvature(xz)
            d = np.gradient(xz, axis=0)
            d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
            ramp = np.clip(np.arange(len(xz)) / 6.0, 0.3, 1.0)[:, None]
            xz = xz + np.stack([-d[:, 1], d[:, 0]], axis=1) * bias * ramp
        if len(xz) < 3:
            return None
        ds = np.hypot(*np.diff(xz, axis=0).T)
        s = np.concatenate([[0.0], np.cumsum(ds)])
        return Path(xz=xz, s=s, curvature=_curvature(xz), segs=segs, lateral_error=lat,
                    turn_ahead=turn_ahead, turn_distance=turn_dist, lane_change=lc, end_of_road=end,
                    curv_speed=curv_speed, room_l=room_l, room_r=room_r)

    # ---------------- выезд к дороге (двор компании, стоянка — их нет на карте)
    APPROACH_RADIUS = 70.0

    def _approach(self, x, z, fx, fz, speed, intent) -> Path | None:
        """Дороги под колёсами нет: плавная кривая к ближайшей полосе впереди того же направления."""
        best = None
        rx, rz = -fz, fx
        for s in self.m.segs_near(x, z, self.APPROACH_RADIUS):
            s = int(s)
            dist, t, p, d, lat = self.m.project(s, x, z)
            if dist > self.APPROACH_RADIUS:
                continue
            fwd = (p[0] - x) * fx + (p[1] - z) * fz
            side = (p[0] - x) * rx + (p[1] - z) * rz
            align = float(d[0] * fx + d[1] * fz)
            if align < 0.6 or fwd < 6.0 or abs(side) > fwd * 1.2 + 4.0:
                continue                                  # сзади, поперёк или слишком круто вбок
            if not self.m.successors(s) and float(self.m.length[s]) * (1 - t) < 60.0:
                continue                                  # тупик
            score = dist + 0.6 * abs(side) + 8.0 * (1.0 - align)
            if self.route is not None and self._route_pos(s) is not None:
                score -= 10.0                             # к маршруту — охотнее
            if best is None or score < best[0]:
                best = (score, s, t, p, d)
        if best is None:
            self.approach_seg = -1
            return None
        _, s, t, p, d = best
        self.approach_seg = s
        lane_xz, segs, turn_ahead, turn_dist, end = self._walk(s, t, 200.0, intent)
        # вливаемся в саму полосу (обычно это её начало у ворот), а не срезаем угол к ней:
        # кривая сначала идёт прямо по ходу тягача и поворачивает уже у полосы
        k = 0 if len(lane_xz) > 2 else len(lane_xz) - 2
        p1 = lane_xz[k]
        d1 = lane_xz[k + 1] - lane_xz[k]
        d1 = d1 / max(np.hypot(*d1), 1e-9)
        p0 = np.array([x, z])
        d0 = np.array([fx, fz])
        L = float(np.hypot(*(p1 - p0)))
        u = np.linspace(0.0, 1.0, max(int(L), 4))[:, None]
        h00, h10, h01, h11 = 2 * u ** 3 - 3 * u ** 2 + 1, u ** 3 - 2 * u ** 2 + u, -2 * u ** 3 + 3 * u ** 2, u ** 3 - u ** 2
        curve = h00 * p0 + h10 * d0 * L * 1.0 + h01 * p1 + h11 * d1 * L * 0.4
        xz = np.concatenate([curve, lane_xz[k + 1:]])
        ds = np.hypot(*np.diff(xz, axis=0).T)
        s_arr = np.concatenate([[0.0], np.cumsum(ds)])
        path = Path(xz=xz, s=s_arr, curvature=_curvature(xz), segs=segs, lateral_error=0.0,
                    turn_ahead=turn_ahead, turn_distance=turn_dist + L, end_of_road=end + L if end < 1e8 else end)
        path.notes.append("approach")
        return path

    def _fixed_plan(self, x, z) -> Path | None:
        xz = self.fixed_xz
        i0 = int(np.argmin(np.hypot(xz[:, 0] - x, xz[:, 1] - z)))
        part = xz[i0:]
        if len(part) < 3:
            return None
        s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(part, axis=0).T))])
        s_all = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xz, axis=0).T))])
        end = max(self.fixed_stop_s - float(s_all[i0]), 0.0) + 12.0
        lat = float(np.hypot(part[0, 0] - x, part[0, 1] - z))
        p = Path(xz=part, s=s, curvature=_curvature(part), segs=[], lateral_error=lat, end_of_road=end)
        p.notes.append("parking")
        return p

    def keep_right_step(self, speed: float, now: float) -> bool:
        """Вернуться в правый ряд, если можно. True — перестроение начато."""
        if self.fixed_xz is not None:
            return False
        if self.lc_dir or self.seg < 0 or speed < 11.0 or self.m.kind[self.seg] != 0:
            return False
        if now - getattr(self, "last_lc_t", 0.0) < 8.0:
            return False
        # медленный ряд — правый, в Британии левый
        slow = -self.fast_side()
        nb = self.m.neighbors(self.seg)
        right = nb[1] if slow == RIGHT else nb[0]
        if right < 0 or float(self.m.length[self.seg]) * (1.0 - self.t) < 60.0:
            return False
        # маршруту скоро нужен быстрый ряд (съезд/развилка в ту сторону) — не уходим в медленный
        if self.route is not None:
            i = self._route_pos(self.seg)
            if i is not None:
                dist = 0.0
                for a, b in zip(self.route[i:], self.route[i + 1:]):
                    if b == self.m.neighbors(a)[0 if slow == RIGHT else 1]:
                        return False
                    dist += float(self.m.length[b])
                    if dist > 1500.0:
                        break
        if not self._right_lane_goes_on(right):
            return False
        if self.request_lane_change(slow):
            self.events.append(f"возвращаюсь в {'правый' if slow == RIGHT else 'левый'} ряд")
            return True
        return False

    def lht(self, seg: int | None = None) -> bool:
        """Левостороннее движение (Британия) на этом участке."""
        seg = self.seg if seg is None else seg
        return seg >= 0 and bool(int(self.m.flags[seg]) & (1 << 31))

    def fast_side(self) -> int:
        """Сторона быстрого ряда/обгона: LEFT, в Британии RIGHT."""
        return RIGHT if self.lht() else LEFT

    @property
    def anchor(self) -> int:
        """Сегмент, от которого строить маршрут: под колёсами или тот, к которому выезжаем."""
        if self.seg >= 0:
            return self.seg
        a = getattr(self, "approach_seg", -1)
        if a >= 0:
            return a
        # свой путь со двора: полоса за воротами, к которой он ведёт
        return getattr(self, "fixed_anchor", -1) if self.fixed_xz is not None else -1

    def advance_lane_change(self, travelled: float, speed: float):
        """Сдвинуть фазу перестроения на пройденное расстояние."""
        if self.lc_dir:
            L = float(np.clip(abs(speed) * 4.0, 35.0, 110.0))
            self.lc_progress = min(1.0, self.lc_progress + travelled / L)

    def _route_lane_change(self) -> int:
        """Нужно ли перестроиться по маршруту — и заранее, а не в последний момент.

        Ищем впереди (до 500 м) место, где маршрут переходит в соседнюю полосу. Если такая
        полоса уже есть рядом с нами и по ней можно доехать до того места — перестраиваемся
        сейчас (въезд на трассу с полосы разгона, ряд для съезда или развилки), а маршрут
        подправляем так, будто перестроение здесь.
        """
        i = self._route_pos(self.seg)
        if i is None or i + 1 >= len(self.route):
            return 0
        left, right = self.m.neighbors(self.seg)
        nxt = self.route[i + 1]
        if nxt == left:
            return LEFT
        if nxt == right:
            return RIGHT
        # мы на соседней с маршрутом полосе (перестроение заранее не успело, обгон): если наша полоса
        # дальше уходит с маршрута — перестраиваемся к нему. Раньше после стыка кусков полосы желание
        # пропадало (14.11: ждал места слева, переехал на следующий кусок — так и не перестроился, проехал съезд)
        if self.seg not in self.route_index and self.m.kind[self.seg] == 0:
            on = self.route[i]
            side = LEFT if on == left else RIGHT if on == right else 0
            if side and self._lane_leaves_route(self.seg, 600.0):
                return side
        # перестроение дальше по маршруту — заранее только с обычной дороги: внутри развязки куски полос
        # по 5–20 м, полосы там сливаются и расходятся, «заранее» выходит резким манёвром
        if self.m.kind[self.seg] != 0 or float(self.m.length[self.seg]) * (1.0 - self.t) < 40.0:
            return 0
        dist = float(self.m.length[self.seg]) * (1.0 - self.t)
        for j in range(i + 1, min(len(self.route) - 1, i + 60)):
            a, b = self.route[j], self.route[j + 1]
            nb = self.m.neighbors(a)
            side = LEFT if b == nb[0] else RIGHT if b == nb[1] else 0
            if side:
                here = left if side == LEFT else right
                if here < 0:
                    return 0
                path = self._reach(here, b, 650.0)
                if path is None:
                    return 0
                # маршрут: соседняя полоса отсюда до b, дальше как было
                self.route = self.route[: i + 1] + path + self.route[j + 2:]
                self.route_index = {sg: k for k, sg in enumerate(self.route)}
                self._side_index = None
                self.events.append(f"перестраиваюсь заранее {'влево' if side < 0 else 'вправо'}: по маршруту через {dist:.0f} м")
                return side
            dist += float(self.m.length[b])
            if dist > 500.0:
                break
        return 0

    def _lane_leaves_route(self, seg: int, limit: float) -> bool:
        """Наша полоса в пределах limit м уходит туда, где ни маршрута, ни полосы рядом с ним нет."""
        side = getattr(self, "_side_index", None) or {}
        cur, total = seg, 0.0
        while total < limit:
            nx = [b for b in self.m.successors(cur) if b in self.route_index or b in side]
            if not nx:
                return True
            cur = nx[0]
            if cur in self.route_index:
                return False          # полоса сама сливается с маршрутом
            total += float(self.m.length[cur])
        return False

    def _reach(self, start: int, goal: int, limit: float):
        """Путь только по продолжениям полосы от start до goal (не длиннее limit) или None."""
        best = {start: 0.0}
        prev = {start: -1}
        stack = [start]
        while stack:
            a = stack.pop()
            if a == goal:
                out = [a]
                while prev[out[-1]] >= 0:
                    out.append(prev[out[-1]])
                return out[::-1]
            for b in self.m.successors(a):
                d = best[a] + float(self.m.length[b])
                if d <= limit and d < best.get(b, 1e18):
                    best[b] = d
                    prev[b] = a
                    stack.append(b)
        return None

    def _right_lane_goes_on(self, right: int, need: float = 800.0) -> bool:
        """Правая полоса идёт рядом с маршрутом ещё need метров (не съезд и не кончающаяся полоса разгона)."""
        if self.route is None:
            return True
        i = self._route_pos(self.seg)
        if i is None:
            return False
        ref = []
        total = 0.0
        for sg in self.route[i: i + 80]:
            pts, _ = self._pts(sg)
            ref.append(pts)
            total += float(self.m.length[sg])
            if total > need + 200.0:
                break
        ref = np.concatenate(ref)
        cur, walked = right, 0.0
        while walked < need:
            pts, _ = self._pts(cur)
            for p in pts[::5]:
                d = float(np.min(np.hypot(ref[:, 0] - p[0], ref[:, 1] - p[1])))
                if not (1.5 < d < 6.5):
                    return False              # ушла в сторону (съезд) или слилась
            walked += float(self.m.length[cur])
            succ = self.m.successors(cur)
            if not succ:
                return False                  # кончилась
            # продолжение, идущее прямее
            cur = min(succ, key=lambda x: abs(self._turn_of(x)))
        return True
