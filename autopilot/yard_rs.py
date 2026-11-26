"""Двор: путь фуры с прицепом вперёд И НАЗАД — как водитель ставит прицеп к рампе.

Гибридный A* по состоянию (задняя ось тягача x, z, курс тягача, курс прицепа, направление):
  * ходы — куски по 2 м вперёд или назад; кривизна внутри куска меняется плавно и не быстрее,
    чем руль игры успевает на этой скорости (≈0.25 хода руля в секунду); на смене направления
    фура стоит — руль можно довернуть заранее, поэтому там кривизна любая;
  * прицеп — кинематика «тягач со шкворнем»: dθ1/ds = (sin φ − M·κ·cos φ)/L1, φ = θ0 − θ1,
    M — шкворень позади задней оси (минус — впереди), L1 — шкворень → оси прицепа;
  * складывание: вперёд |φ| ≤ 75°, назад |φ| ≤ 42° (дальше прицеп задним ходом уже не выправить);
  * габариты тягача и прицепа — кружки вдоль корпуса по полю расстояний YardMap (yard.py).
Последний кусок к месту — не перебором, а прогоном того же регулятора, который потом ведёт фуру
в игре (с медленным рулём): если он ровно ставит прицеп и ничего не задевает — путь найден.

Система координат как везде: x — восток, z — юг, курс θ = atan2(fz, fx), кривизна κ = dθ/ds
(+ — поворот вправо), s со знаком (+ вперёд).
"""

from __future__ import annotations

import heapq
import math
import time
from dataclasses import dataclass, field

import numpy as np

TAU = 2.0 * math.pi
_DBG: list = []          # разбор «добиваний» (офлайн-проверка)
_DBG_F: list = []
V_FWD = 1.4            # м/с, вперёд по своему пути во дворе (≈5 км/ч)
V_REV = 0.7            # м/с, задним ходом (≈2.5 км/ч)
DELTA_MAX = 0.62       # предельный угол колёс, рад
DELTA_RATE = 0.15      # как быстро игра крутит колёса на малой скорости, рад/с (≈0.25 хода руля/с)
PHI_FWD = math.radians(75)
PHI_REV = math.radians(42)
GAIN_EST = 1.65         # ход руля игры на радиан колёс (control: кривизна ≈0.175 на 1.0)
W_H = 2.5              # вес эвристики (больше — быстрее, но пути хуже)
CLR_W = 0.4            # штраф за близость к препятствиям
CLR_ADD = 1.2


def wrap(a):
    return (a + math.pi) % TAU - math.pi


@dataclass
class Rig:
    """Размеры фуры. Продольные — вдоль тягача/прицепа, м."""
    rear: float = 1.9         # задняя ось позади точки тягача (ts.x, ts.z)
    wb: float = 3.8           # база тягача
    hook: float = 1.57        # сцепка позади точки тягача
    L1: float = 0.0           # шкворень → середина осей прицепа; 0 — без прицепа
    hook_tr: float = 5.49     # точка прицепа (trailer_pos) позади шкворня
    cab: float = 1.5          # нос кабины впереди передней оси
    tail: float = 1.0         # рама позади задней оси
    tr_front: float = 1.3     # передний борт прицепа впереди шкворня
    tr_back: float = 12.3     # задний борт позади шкворня
    w_truck: float = 2.5
    w_trailer: float = 2.55
    kmax: float = 1.0 / 8.0   # самый крутой поворот в плане (R 8 м по задней оси)

    @property
    def M(self) -> float:
        return self.hook - self.rear

    @property
    def trailer(self) -> bool:
        return self.L1 > 1.0

    @classmethod
    def from_game(cls, ts, tel=None, trailer_len: float | None = None) -> "Rig":
        r = cls()
        if ts is not None:
            if 0.3 < ts.wheelbase < 7.0:
                r.wb = float(ts.wheelbase)
            if -3.0 < ts.rear_axle < 4.0:
                r.rear = float(ts.rear_axle)
        if tel is not None:
            if abs(tel.hook_pos[2]) > 0.3:
                r.hook = float(tel.hook_pos[2])
            if tel.trailer_hook[2] < -0.5:
                r.hook_tr = float(-tel.trailer_hook[2])
        L = trailer_len if trailer_len is not None else (ts.trailer_length if ts is not None and ts.trailer else 0.0)
        r.L1 = float(L) if L and L > 1.0 else 0.0
        if r.trailer:
            r.tr_back = max(2.0 * r.hook_tr + r.tr_front, r.L1 + 2.5)
        return r

    # ---- точки по состоянию задней оси
    def kingpin(self, x, z, th0):
        return x - np.cos(th0) * self.M, z - np.sin(th0) * self.M

    def origin(self, x, z, th0):
        """Точка тягача (ts.x, ts.z) по задней оси."""
        return x + np.cos(th0) * self.rear, z + np.sin(th0) * self.rear

    def trailer_origin(self, x, z, th0, th1):
        kx, kz = self.kingpin(x, z, th0)
        return kx - np.cos(th1) * self.hook_tr, kz - np.sin(th1) * self.hook_tr

    def trailer_axle(self, x, z, th0, th1):
        kx, kz = self.kingpin(x, z, th0)
        return kx - np.cos(th1) * self.L1, kz - np.sin(th1) * self.L1

    def state_from_game(self, ox, oz, fx, fz, trailer_xz=None):
        th0 = math.atan2(fz, fx)
        x = ox - math.cos(th0) * self.rear
        z = oz - math.sin(th0) * self.rear
        th1 = th0
        if self.trailer and trailer_xz is not None:
            kx, kz = self.kingpin(x, z, th0)
            dx, dz = kx - trailer_xz[0], kz - trailer_xz[1]
            if math.hypot(dx, dz) > 0.5:
                th1 = math.atan2(dz, dx)
        return x, z, th0, th1

    # ---- кружки вдоль корпуса: (смещения вдоль, радиус)
    def discs(self):
        c = getattr(self, "_discs", None)
        if c is None:
            def along(f, b, w):
                n = max(2, int(math.ceil((f - b - 1.0) / 1.0)) + 1)
                offs = np.linspace(f - 0.5, b + 0.5, n)
                step = (f - b - 1.0) / max(n - 1, 1)
                return offs, math.hypot(w / 2.0, max(step, 1.0) / 2.0)
            t_off, t_r = along(self.wb + self.cab, -self.tail, self.w_truck)
            if self.trailer:
                r_off, r_r = along(self.tr_front, -self.tr_back, self.w_trailer)
            else:
                r_off, r_r = np.zeros(0), 0.0
            c = self._discs = (t_off, t_r, r_off, r_r)
        return c


class Field:
    """Быстрый доступ к полю расстояний YardMap для массивов точек."""

    def __init__(self, ymap):
        self.d = ymap.dist
        self.lo = ymap.lo
        self.cell = ymap.CELL
        self.nx, self.nz = self.d.shape

    def at(self, x, z):
        i = ((np.asarray(x) - self.lo[0]) / self.cell).astype(np.int64)
        j = ((np.asarray(z) - self.lo[1]) / self.cell).astype(np.int64)
        ok = (i >= 0) & (j >= 0) & (i < self.nx) & (j < self.nz)
        out = np.full(i.shape, 1e3)
        out[ok] = self.d[i[ok], j[ok]]
        return out

    def slack(self, rig: Rig, x, z, th0, th1):
        """Зазор корпуса до препятствий (м, < 0 — пересекает), отдельно тягач и прицеп. Массивы."""
        x, z, th0, th1 = (np.atleast_1d(np.asarray(a, dtype=float)) for a in (x, z, th0, th1))
        t_off, t_r, r_off, r_r = rig.discs()
        c0, s0 = np.cos(th0)[:, None], np.sin(th0)[:, None]
        tx = x[:, None] + c0 * t_off[None, :]
        tz = z[:, None] + s0 * t_off[None, :]
        st = (self.at(tx, tz) - t_r).min(1)
        if rig.trailer:
            kx = x - np.cos(th0) * rig.M
            kz = z - np.sin(th0) * rig.M
            c1, s1 = np.cos(th1)[:, None], np.sin(th1)[:, None]
            rx = kx[:, None] + c1 * r_off[None, :]
            rz = kz[:, None] + s1 * r_off[None, :]
            sr = (self.at(rx, rz) - r_r).min(1)
        else:
            sr = np.full(len(x), 9.9)
        return st, sr


# ---------------------------------------------------------------- эвристика: путь по сетке
def grid_dist(fld: Field, goals, passable: float = 2.0, free_r: float = 5.0, step: int = 2):
    """Дейкстра от цели по сетке 1 м (8 соседей) через клетки с зазором ≥ passable.
    Возвращает функцию (x, z) → длина обхода препятствий до цели."""
    # минимум по блоку step×step (не прореживание: тонкие стенки в одну клетку иначе проскакивают)
    D0 = fld.d
    nx2, nz2 = D0.shape[0] // step, D0.shape[1] // step
    d = D0[:nx2 * step, :nz2 * step].reshape(nx2, step, nz2, step).min(axis=(1, 3))
    cs = fld.cell * step
    nx, nz = d.shape
    lo = fld.lo
    ok = d >= 1.6                                   # уже — фуре никак (кружок корпуса 1.35 + запас)
    wcell = np.where(d >= passable, 1.0, 3.0)       # узко, но можно — дорого
    gi = []
    for gx, gz in goals:
        i, j = int((gx - lo[0]) / cs), int((gz - lo[1]) / cs)
        r = int(free_r / cs)
        ok[max(0, i - r):i + r + 1, max(0, j - r):j + r + 1] = True
        if 0 <= i < nx and 0 <= j < nz:
            gi.append((i, j))
    INF = 1e9
    D = np.full((nx, nz), INF)
    pq = []
    for i, j in gi:
        D[i, j] = 0.0
        pq.append((0.0, i, j))
    heapq.heapify(pq)
    nb = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
          (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)]
    okl = ok.tolist()
    wl = wcell.tolist()
    Dl = D.tolist()
    while pq:
        dd, i, j = heapq.heappop(pq)
        if dd > Dl[i][j]:
            continue
        for di, dj, w in nb:
            a, b = i + di, j + dj
            if 0 <= a < nx and 0 <= b < nz and okl[a][b]:
                nd = dd + w * cs * wl[a][b]
                if nd < Dl[a][b]:
                    Dl[a][b] = nd
                    heapq.heappush(pq, (nd, a, b))
    D = np.array(Dl)

    def h(x, z):
        i, j = int((x - lo[0]) / cs), int((z - lo[1]) / cs)
        if 0 <= i < nx and 0 <= j < nz and D[i, j] < INF:
            return float(D[i, j])
        return None
    return h


# ---------------------------------------------------------------- регуляторы (одни и те же в плане и в игре)
def _track_point(ref: np.ndarray, px, pz, ahead: float, i_hint: int = 0):
    """Ближайшая к (px, pz) точка ломаной ref (по ходу) и точка на ahead метров дальше по ней."""
    lo_ = max(0, i_hint - 10)
    seg = ref[lo_:]
    d = np.hypot(seg[:, 0] - px, seg[:, 1] - pz)
    i = lo_ + int(np.argmin(d))
    s = 0.0
    j = i
    while j + 1 < len(ref):
        step = math.hypot(*(ref[j + 1] - ref[j]))
        if s + step >= ahead:
            t = (ahead - s) / step if step > 1e-9 else 0.0
            return i, ref[j] + (ref[j + 1] - ref[j]) * t
        s += step
        j += 1
    # за концом — продолжение последнего направления
    if len(ref) >= 2:
        dv = ref[-1] - ref[-2]
        n = math.hypot(*dv) or 1.0
        return i, ref[-1] + dv / n * (ahead - s)
    return i, ref[-1]


def _cross_track(ref, i, px, pz):
    """Отклонение точки от ломаной (+ — правее по ходу) около индекса i."""
    j2 = min(i + 1, len(ref) - 1)
    j1 = max(j2 - 1, 0)
    tdx, tdz = ref[j2] - ref[j1]
    n = math.hypot(tdx, tdz) or 1.0
    tdx, tdz = tdx / n, tdz / n
    return float((px - ref[i, 0]) * -tdz + (pz - ref[i, 1]) * tdx)


def fwd_kappa(rig: Rig, x, z, th0, ref_R: np.ndarray, i_hint=0, ld: float = 5.0):
    """Вперёд: погоня за точкой для задней оси по пути задней оси. Вернёт (κ, индекс, отклонение)."""
    i, (tx, tz) = _track_point(ref_R, x, z, ld, i_hint)
    alpha = wrap(math.atan2(tz - z, tx - x) - th0)
    k = 2.0 * math.sin(alpha) / ld
    e = _cross_track(ref_R, i, x, z)
    return max(-0.2, min(0.2, k)), i, e


K_PHI = 0.9            # как быстро регулятор задним ходом выводит складывание на нужное, 1/м
LD_REV_K = 1.0         # точка цели прицепа задним ходом: Ld = LD_REV_K·L1 + 2


def rev_kappa(rig: Rig, x, z, th0, th1, ref: np.ndarray, i_hint=0):
    """Назад. С прицепом ref — путь оси прицепа (по ходу), без прицепа — путь задней оси.
    Вернёт (κ тягача, индекс, отклонение, нужное складывание)."""
    if not rig.trailer:
        ld = 4.0
        i, (tx, tz) = _track_point(ref, x, z, ld, i_hint)
        psi = th0 + math.pi
        alpha = wrap(math.atan2(tz - z, tx - x) - psi)
        kt = 2.0 * math.sin(alpha) / ld
        e = _cross_track(ref, i, x, z)
        return max(-0.2, min(0.2, -kt)), i, e, 0.0
    ax, az = rig.trailer_axle(x, z, th0, th1)
    ld = LD_REV_K * rig.L1 + 2.0
    i, (tx, tz) = _track_point(ref, ax, az, ld, i_hint)
    psi = th1 + math.pi
    alpha = wrap(math.atan2(tz - az, tx - ax) - psi)
    kt = 2.0 * math.sin(alpha) / ld
    phi_d = -math.asin(max(-0.5, min(0.5, kt * rig.L1)))
    phi = wrap(th0 - th1)
    k = (math.sin(phi) / rig.L1 + K_PHI * (phi - phi_d)) / (1.0 + rig.M * math.cos(phi) / rig.L1)
    e = _cross_track(ref, i, ax, az)
    return max(-0.2, min(0.2, k)), i, e, phi_d


def step_rig(rig: Rig, x, z, th0, th1, k, ds):
    """Сдвинуть фуру на ds (со знаком) с кривизной тягача k."""
    if rig.trailer:
        phi = th0 - th1
        th1 = th1 + (math.sin(phi) - rig.M * k * math.cos(phi)) / rig.L1 * ds
    hm = th0 + k * ds * 0.5
    x += math.cos(hm) * ds
    z += math.sin(hm) * ds
    th0 = th0 + k * ds
    return x, z, th0, th1


# ---------------------------------------------------------------- план
@dataclass
class Segment:
    dir: int                       # +1 вперёд, −1 назад
    st: np.ndarray                 # (n, 4): задняя ось x, z, θ0, θ1 — через ~0.25–0.5 м
    rig: Rig = None
    ctrl_ref: np.ndarray | None = None   # по какой линии вёл регулятор при плане (ось места), иначе ref()
    final: bool = False            # заход на место: стоп, когда точка прицепа дошла до цели

    @property
    def R(self):
        return self.st[:, :2]

    @property
    def O(self):
        ox, oz = self.rig.origin(self.st[:, 0], self.st[:, 1], self.st[:, 2])
        return np.stack([ox, oz], 1)

    @property
    def A(self):
        """Путь оси прицепа (по нему едем задним ходом)."""
        ax, az = self.rig.trailer_axle(self.st[:, 0], self.st[:, 1], self.st[:, 2], self.st[:, 3])
        return np.stack([ax, az], 1)

    @property
    def T(self):
        ox, oz = self.rig.trailer_origin(self.st[:, 0], self.st[:, 1], self.st[:, 2], self.st[:, 3])
        return np.stack([ox, oz], 1)

    def ref(self):
        """По чему регулятор ведёт фуру на этом куске (для заднего хода с прицепом — путь оси прицепа)."""
        if self.ctrl_ref is not None:
            return self.ctrl_ref
        if self.dir < 0 and self.rig.trailer:
            return self.A
        return self.R

    def tracked(self):
        """Точка фуры, которую ведёт регулятор, по плану (для остановки в конце куска)."""
        if self.dir < 0 and self.rig.trailer:
            return self.A
        return self.R

    @property
    def length(self) -> float:
        return float(np.sum(np.hypot(*np.diff(self.st[:, :2], axis=0).T)))


@dataclass
class Plan:
    segs: list
    info: str = ""
    slack_truck: float = 9.9      # наименьший зазор корпуса в плане, м
    slack_trailer: float = 9.9
    final_err: tuple | None = None   # (м, °) прицеп от места — для парковки
    kind: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def n_rev(self) -> int:
        return sum(1 for s in self.segs if s.dir < 0)

    @property
    def length(self) -> float:
        return sum(s.length for s in self.segs)


def _split(rig, states, dirs, tags=None, refs=None) -> list:
    """Цепочку состояний разрезать на куски одного направления (и одного «захода» к месту:
    у захода своя опорная линия регулятора — refs[tag] = (линия, заход на место?))."""
    if tags is None:
        tags = [0] * len(states)
    refs = refs or {}
    segs = []

    def push(cd, ct, cur):
        if len(cur) >= 2:
            sg = Segment(cd, np.array(cur), rig)
            if ct in refs:
                sg.ctrl_ref, sg.final = refs[ct]
            segs.append(sg)
    cur, cd, ct = [states[0]], (dirs[1] if len(dirs) > 1 else 1), (tags[1] if len(tags) > 1 else 0)
    for s, d, t in zip(states[1:], dirs[1:], tags[1:]):
        if d != cd or t != ct:
            push(cd, ct, cur)
            cur = [cur[-1]]
            cd, ct = d, t
        cur.append(s)
    push(cd, ct, cur)
    return segs


class Search:
    """Гибридный A* фуры вперёд/назад. goal(x, z, th0, th1, dir) → bool;
    connect(x, z, th0, th1, dir, k) → (states, dirs) | None — «добить» прогоном регулятора."""

    STEP = 2.0
    NSUB = 4

    def __init__(self, fld: Field, rig: Rig, start, *, margin=0.4, allow_rev=True, rev_cost=1.6,
                 cusp_cost=10.0, max_iter=25000, time_limit=20.0, w_h: float | None = None,
                 clr=None):
        self.f, self.rig = fld, rig
        self.start = start
        self.margin = margin
        self.allow_rev = allow_rev
        self.rev_cost = rev_cost
        self.cusp_cost = cusp_cost
        self.max_iter = max_iter
        self.time_limit = time_limit
        self.w_h = W_H if w_h is None else w_h
        self.clr_w, self.clr_add = clr if clr is not None else (CLR_W, CLR_ADD)
        st, sr = fld.slack(rig, *[[v] for v in start])
        self.s0 = float(min(st[0], sr[0]))
        self.iters = 0

    def need(self, x, z):
        """Требуемый зазор: у старта — какой есть (фура уже стоит вплотную), дальше растёт."""
        # первые метры от старта — та же теснота (выбираемся), дальше запас растёт
        d = np.hypot(np.asarray(x) - self.start[0], np.asarray(z) - self.start[1])
        return np.minimum(self.margin, self.s0 - 0.1 + 0.25 * np.maximum(d - 5.0, 0.0))

    def run(self, goal, h, connect=None, connect_ok=None):
        rig, f = self.rig, self.f
        kmax = rig.kmax
        dk_f = DELTA_RATE / V_FWD / rig.wb * self.STEP * 1.2     # насколько успеет руль за ход
        dk_r = DELTA_RATE / V_REV / rig.wb * self.STEP * 1.2
        x0, z0, a0, b0 = self.start
        nodes = []          # (x, z, th0, th1, dir, k, parent, traj)
        best = {}
        pq = [(self.w_h * h(x0, z0, a0, b0), 0.0, 0)]
        nodes.append((x0, z0, a0, b0, 0, 0.0, -1, None))
        t_end = time.time() + self.time_limit
        tried = set()
        ds = self.STEP / self.NSUB
        it = 0
        while pq and it < self.max_iter:
            if (it & 255) == 0 and time.time() > t_end:
                break
            it += 1
            f_, g, idx = heapq.heappop(pq)
            x, z, a, b, d0, k0, _p, _t = nodes[idx]
            key = self._key(x, z, a, b, d0)
            if best.get(key, (1e18,))[0] < g - 1e-6:
                continue
            if idx and goal is not None and goal(x, z, a, b, d0):
                self.iters = it
                return self._path(nodes, idx, None)
            if connect is not None and (connect_ok is None or connect_ok(x, z, a, b, d0)):
                ck = (int(x // 2), int(z // 2), int(round(wrap(b) / 0.17)), d0)
                if ck not in tried:
                    tried.add(ck)
                    res = connect(x, z, a, b, d0, k0)
                    if res is not None:
                        self.iters = it
                        return self._path(nodes, idx, res)
            # ходы
            prims = []
            for d in ((1, -1) if self.allow_rev else (1,)):
                if d0 == 0 or d == d0:
                    dk = dk_f if d > 0 else dk_r
                    tg = {round(max(-kmax, min(kmax, k0 + dk * m)), 5) for m in (-1, -0.5, 0, 0.5, 1)}
                    if abs(k0) <= dk:
                        tg.add(0.0)
                    for t_ in tg:
                        prims.append((d, k0, t_))
                else:
                    for m in (-1, -0.5, 0, 0.5, 1):
                        prims.append((d, kmax * m, kmax * m))
            P = len(prims)
            D = np.array([p[0] for p in prims], dtype=float)
            K0 = np.array([p[1] for p in prims])
            K1 = np.array([p[2] for p in prims])
            X = np.full(P, x)
            Z = np.full(P, z)
            A = np.full(P, a)
            B = np.full(P, b)
            ok = np.ones(P, bool)
            mins = np.full(P, 9.9)
            phimax = np.zeros(P)
            traj = np.zeros((P, self.NSUB, 4))
            for sidx in range(self.NSUB):
                k = K0 + (K1 - K0) * (sidx + 0.5) / self.NSUB
                dd = D * ds
                if rig.trailer:
                    ph = A - B
                    B = B + (np.sin(ph) - rig.M * k * np.cos(ph)) / rig.L1 * dd
                hm = A + k * dd * 0.5
                X = X + np.cos(hm) * dd
                Z = Z + np.sin(hm) * dd
                A = A + k * dd
                st, sr = f.slack(rig, X, Z, A, B)
                s_ = np.minimum(st, sr)
                ok &= s_ >= self.need(X, Z)
                mins = np.minimum(mins, s_)
                if rig.trailer:
                    ph = np.abs(np.angle(np.exp(1j * (A - B))))
                    phimax = np.maximum(phimax, ph)
                    ok &= np.where(D > 0, ph <= PHI_FWD, ph <= PHI_REV)
                traj[:, sidx, 0], traj[:, sidx, 1], traj[:, sidx, 2], traj[:, sidx, 3] = X, Z, A, B
            for p in np.nonzero(ok)[0]:
                d, kk0, kk1 = prims[p]
                cusp = d0 != 0 and d != d0
                cost = self.STEP * (1.0 if d > 0 else self.rev_cost)
                cost += self.cusp_cost if cusp else 0.0
                cost += 1.2 * abs(kk1 - kk0) / kmax + 0.3 * abs(kk1) / kmax
                cost += max(0.0, self.margin + self.clr_add - mins[p]) * self.clr_w
                if d < 0 and rig.trailer:
                    cost += 1.5 * phimax[p]
                ng = g + cost
                xa, za, aa, ba = traj[p, -1]
                aa, ba = wrap(aa), wrap(ba)
                key2 = self._key(xa, za, aa, ba, d)
                if best.get(key2, (1e18,))[0] <= ng:
                    continue
                best[key2] = (ng,)
                nodes.append((xa, za, aa, ba, d, kk1, idx, traj[p]))
                heapq.heappush(pq, (ng + self.w_h * h(xa, za, aa, ba), ng, len(nodes) - 1))
        self.iters = it
        self.nodes = nodes                 # для разбора (офлайн)
        return None

    def _key(self, x, z, a, b, d):
        kb = int(round(wrap(a - b) / math.radians(8))) if self.rig.trailer else 0
        return (int(math.floor(x)), int(math.floor(z)), int(round(a / (TAU / 48))) % 48, kb, d)

    def _path(self, nodes, idx, tail):
        chain = []
        i = idx
        while i >= 0:
            chain.append(nodes[i])
            i = nodes[i][6]
        chain.reverse()
        st = [tuple(chain[0][:4])]
        dirs = [0]
        for n in chain[1:]:
            for row in n[7]:
                st.append(tuple(row))
                dirs.append(n[4])
        tags = [0] * len(st)
        refs = {}
        if tail is not None:
            ts_, td_ = tail[0], tail[1]
            st.extend(ts_)
            dirs.extend(td_)
            if len(tail) > 2:
                tags.extend(tail[2])
                refs = tail[3]
            else:
                tags.extend([0] * len(ts_))
        if len(dirs) > 1:
            dirs[0] = dirs[1]
        return st, dirs, tags, refs


# ---------------------------------------------------------------- прогон регулятора (с медленным рулём)
def drive_sim(rig: Rig, fld: Field | None, s0, d: int, ref: np.ndarray, *, k0: float = 0.0,
              stop=None, max_len: float = 80.0, presteer: bool = False, ds: float = 0.1,
              need=None, delta_rate: float = DELTA_RATE):
    """Проехать регулятором по ref в направлении d. stop(x, z, th0, th1, s) → True — встать.
    Колёса догоняют нужный угол не быстрее delta_rate (рад/с) при скорости V_FWD/V_REV;
    presteer — на старте стоим и доворачиваем руль. Вернёт (состояния, мин. зазор тягача, прицепа, итог)."""
    x, z, a, b = s0
    v = V_FWD if d > 0 else V_REV
    delta = math.atan(k0 * rig.wb)
    eff = GAIN_EST * delta                # руль игры (в её единицах)
    kmh_ = max(v * 3.6, 4.0)
    G_ = min(12.5 / kmh_, 2.5)            # модель руля игры из control.py (по журналам 11–14.11)
    tau_ = max(40.0 / kmh_, 1.7)
    dt_ = ds / v
    out = [(x, z, a, b)]
    i_hint = 0
    s = 0.0
    mt, mr = 9.9, 9.9
    first = True
    since = 0.0
    e0 = None
    while s < max_len:
        if d > 0:
            k_cmd, i_hint, e = fwd_kappa(rig, x, z, a, ref, i_hint)[0:3]
        else:
            k_cmd, i_hint, e, _pd = rev_kappa(rig, x, z, a, b, ref, i_hint)
        dc = math.atan(max(-0.3, min(0.3, k_cmd)) * rig.wb)
        dc = max(-DELTA_MAX, min(DELTA_MAX, dc))
        eff_t = GAIN_EST * dc
        if first and presteer:
            eff = eff_t                   # стоя довернули руль
        first = False
        cmd_ = max(-1.0, min(1.0, eff_t / G_ + 5.0 * (eff_t - eff)))
        eff += (G_ * cmd_ - eff) / tau_ * dt_
        eff = max(-1.0, min(1.0, eff))
        delta = eff / GAIN_EST
        k = math.tan(delta) / rig.wb
        x, z, a, b = step_rig(rig, x, z, a, b, k, d * ds)
        s += ds
        since += ds
        if rig.trailer and abs(wrap(a - b)) > (PHI_FWD if d > 0 else PHI_REV) + 0.1:
            return out, mt, mr, "сложился"
        if e0 is None:
            e0 = abs(e)
        if abs(e) > max(4.0, e0 + 3.0):
            return out, mt, mr, f"ушёл с пути на {abs(e):.1f} м"
        if since >= 0.5 - 1e-9:
            since = 0.0
            out.append((x, z, a, b))
            if fld is not None:
                st, sr = fld.slack(rig, [x], [z], [a], [b])
                mt, mr = min(mt, float(st[0])), min(mr, float(sr[0]))
                if need is not None and min(st[0], sr[0]) < need(x, z, a, b):
                    return out, mt, mr, "задевает"
        if stop is not None and stop(x, z, a, b, s):
            out.append((x, z, a, b))
            return out, mt, mr, "ok"
    return out, mt, mr, "не доехал"


# ---------------------------------------------------------------- задачи двора
def _gate_free(x, z, gate_xz, rig: Rig | None = None, trailer_xz=None, fx=None, fz=None):
    """Радиус у ворот, где граница двора не мешает: тягач и весь прицеп ещё на дороге."""
    r = max(18.0, math.hypot(x - gate_xz[0], z - gate_xz[1]) + 6.0)
    if rig is not None and rig.trailer and trailer_xz is not None:
        th0 = math.atan2(fz, fx) if fx is not None else 0.0
        sx, sz, a, b = rig.state_from_game(x, z, math.cos(th0), math.sin(th0), trailer_xz)
        kx, kz = rig.kingpin(sx, sz, a)
        tx, tz = kx - math.cos(b) * rig.tr_back, kz - math.sin(b) * rig.tr_back
        r = max(r, math.hypot(tx - gate_xz[0], tz - gate_xz[1]) + 3.0)
    return r


UNLOAD_TYPES = (2, 19, 20)


def yard_map(yard: dict, rig: Rig, ox, oz, fx, fz, trailer_xz, gate_xz, *, kind: str, spot=None, gate_free=None):
    """YardMap для плана: свои тягач и прицеп не препятствие, у ворот граница не мешает;
    для заезда — карманы мест разгрузки (у рамп контуры карты накрывают само место)."""
    from .yard import YardMap
    ignore = [(ox, oz)] + ([tuple(trailer_xz)] if trailer_xz is not None else [])
    free, bays = [], []
    if kind in ("park", "enter"):
        back = (rig.tr_back - rig.hook_tr) + 0.2 if rig.trailer else 7.0
        for sp in yard.get("spawns", ()):
            if sp[0] in UNLOAD_TYPES:
                bays.append(((sp[1], sp[2]), (sp[3], sp[4]), back, 6.0, 1.9))
        if spot is not None:
            T = np.array(spot[1:3], dtype=float)
            hd = np.array(spot[3:5], dtype=float)
            hd /= (np.hypot(*hd) or 1.0)
            bays.append((tuple(T), tuple(hd), back, 18.0, 1.9))
            free = [tuple(T), tuple(T + hd * rig.hook_tr), tuple(T - hd * (rig.L1 - rig.hook_tr) * 0.8)]
    if gate_free is None:
        gate_free = (_gate_free(ox, oz, gate_xz, rig, trailer_xz, fx, fz) if kind != "exit" else 14.0)
    return YardMap(yard, ignore_xz=ignore, gate_xz=gate_xz, gate_free=gate_free, free_xz=free, bays=bays)


def phys_gap(yard: dict, T, hd, half: float = 1.3, reach: float = 20.0) -> float:
    """Расстояние от точки места назад по оси до первой настоящей коллизии (obst) в коридоре
    шириной 2·half — рампа, стенка. 14.11: у 82% точек, куда игра сама ставит прицепы (тип 1),
    такая коллизия в ~1.5 м позади точки — значит, точка места у заднего борта, а не посередине."""
    T = np.asarray(T, float)
    hd = np.asarray(hd, float)
    hd = hd / (np.hypot(*hd) or 1.0)
    nv = np.array([-hd[1], hd[0]])
    best = reach
    for fill, p in yard.get("obst") or ():
        q = np.asarray(p, float)
        if len(q) < 2:
            continue
        if fill or len(q) > 2:
            q = np.vstack([q, q[:1]])
        a, b = q[:-1] - T, q[1:] - T
        al0, la0, al1, la1 = a @ hd, a @ nv, b @ hd, b @ nv
        for u in np.linspace(0.0, 1.0, 9):
            al = al0 + (al1 - al0) * u
            la = la0 + (la1 - la0) * u
            m = (np.abs(la) < half) & (al < 0.5) & (al > -reach)
            if m.any():
                best = min(best, float(-al[m].max()))
    return max(best, -0.5)


def plan_park(yard: dict, ox, oz, fx, fz, spot, gate_xz, trailer_xz, rig: Rig, *,
              time_limit: float = 25.0, ymap=None):
    """Поставить прицеп на место разгрузки: вперёд или задним ходом, в несколько приёмов, если надо.
    spot = (тип, x, z, fx, fz): точка прицепа и направление его передка. Вернёт Plan или (None, почему)."""
    from .yard import YardMap
    if not rig.trailer or trailer_xz is None:
        return None, "нет прицепа"
    T0 = np.array(spot[1:3], dtype=float)
    hd = np.array(spot[3:5], dtype=float)
    hd /= (np.hypot(*hd) or 1.0)
    th_h = math.atan2(hd[1], hd[0])
    # задний борт — не ближе 0.3 м к рампе: тогда точка прицепа впереди места на shift
    rear_ext = rig.tr_back - rig.hook_tr
    gap = phys_gap(yard, T0, hd)
    shift = max(0.0, rear_ext + 0.3 - gap)
    T = T0 + hd * shift
    K_f = T + hd * rig.hook_tr
    R_f = K_f + hd * rig.M
    start = rig.state_from_game(ox, oz, fx, fz, trailer_xz)
    if ymap is None:
        ymap = yard_map(yard, rig, ox, oz, fx, fz, trailer_xz, gate_xz, kind="park", spot=spot)
    fld = Field(ymap)
    gst, gsr = fld.slack(rig, [R_f[0]], [R_f[1]], [th_h], [th_h])
    # у рамп коллизия (край рампы, козырёк) часто заходит на место — само место считаем свободным,
    # требования к зазору растут по мере удаления от него (need_end)
    s_goal = float(min(gst[0], gsr[0]))
    if gst[0] < -0.6:
        return None, f"тягачу у места не встать (зазор {float(gst[0]):.1f} м)"
    # цель эвристики — не само место, а точки «перед заходом» на оси места: впереди (сдать назад)
    # и, если позади места свободно, позади (заехать вперёд)
    dock = gap < 4.0
    pre = [R_f + hd * k for k in (8.0, 12.0, 16.0, 20.0)]
    if not dock:
        pre += [R_f - hd * k for k in (12.0, 18.0)]
    hgrid = [grid_dist(fld, [tuple(q) for q in pre], free_r=3.0)]

    fh_ref = [{}]

    def h(x, z, a, b):
        dd = hgrid[0](x, z)
        if dd is None:
            dd = 2.0 * math.hypot(x - R_f[0], z - R_f[1]) + 40.0
        hs = fh_ref[0].get((int(x // 3), int(z // 3)))
        if hs:
            return dd + 6.0 * min(abs(wrap(a - q)) for q in hs) + 3.0 * abs(wrap(a - b))
        db = abs(wrap(b - th_h))
        if not dock:
            db = min(db, abs(wrap(b - th_h)))       # заезд вперёд — тот же курс прицепа
        return dd + 9.0 * db * (0.4 + 0.6 * min(1.0, 25.0 / (dd + 5.0))) + 3.0 * abs(wrap(a - b))

    def need_end(x, z, a, b, s_total=None):
        # у самого места (рампа, бордюр) — зазор как в конечном положении, дальше растёт
        ox_, oz_ = rig.trailer_origin(x, z, a, b)
        dist = abs((ox_ - T[0]) * hd[0] + (oz_ - T[1]) * hd[1])
        # само место и прямой заезд на него (≈ длина прицепа) игра рисует свободными — там терпим
        # ту же тесноту, что и на месте; дальше запас растёт
        return min(margin_[0], s_goal - 0.15 + 0.3 * max(0.0, dist - (rig.tr_back + 4.0)))

    margin_ = [0.4]
    cur = [None]

    def connect_ok(x, z, a, b, d):
        if abs(wrap(b - th_h)) > math.radians(35) or abs(wrap(a - b)) > math.radians(30):
            return False
        ox_, oz_ = rig.trailer_origin(x, z, a, b)
        rel = np.array([ox_, oz_]) - T
        along = rel @ hd
        lat = rel[0] * -hd[1] + rel[1] * hd[0]
        return abs(lat) < 5.0 and (along > 3.0 or along < -3.0) and abs(along) < 45.0

    def need_c(x_, z_, a_, b_):
        return min(need_end(x_, z_, a_, b_), float(cur[0].need(x_, z_)))

    def aligned(st_):
        xe, ze, ae, be = st_
        o = np.array(rig.trailer_origin(xe, ze, ae, be))
        lat = abs((o - T) @ np.array([-hd[1], hd[0]]))
        ang = abs(wrap(be - th_h))
        return lat, ang, abs(wrap(ae - be))

    def leg(st_, dr, d_prev, k0, along):
        """Один заход к месту по оси: назад (впереди места) или вперёд (позади места)."""
        if dr < 0:
            A_f = K_f - hd * rig.L1                  # путь оси прицепа — ось места
            ref = A_f[None, :] + hd[None, :] * np.arange(along + 8.0, -6.0, -0.5)[:, None]
        else:
            ref = R_f[None, :] + hd[None, :] * np.arange(along - 30.0, 25.0, 0.5)[:, None]

        def stop(x_, z_, a_, b_, s_):
            o = np.array(rig.trailer_origin(x_, z_, a_, b_))
            return (o - T) @ hd * (1 if dr > 0 else -1) >= -0.02
        return drive_sim(rig, fld, st_, dr, ref, k0=k0, stop=stop, max_len=abs(along) + 6.0,
                         presteer=(d_prev != dr) or d_prev == 0, need=need_c) + (ref,)

    def pull(st_, length):
        """Проехать вперёд по оси места — прицеп выпрямится, потом сдать ещё раз."""
        ref = R_f[None, :] + hd[None, :] * np.arange(-10.0, 80.0, 0.5)[:, None]
        return drive_sim(rig, fld, st_, 1, ref, stop=lambda x_, z_, a_, b_, s_: s_ >= length,
                         max_len=length + 1.0, presteer=True, need=need_c) + (ref,)

    def connect(x, z, a, b, d, k0, first=None):
        st_ = (x, z, a, b)
        ox_, oz_ = rig.trailer_origin(x, z, a, b)
        along = float((np.array([ox_, oz_]) - T) @ hd)
        dr = -1 if along > 0 else 1            # впереди места — сдаём назад, позади — едем вперёд
        states, dirs, tags, refs = [], [], [], {}
        d_prev = d
        for attempt in range(3):
            if attempt == 0 and first is not None:
                dr, ref_f, len_f = first
                out, mt, mr, why = drive_sim(
                    rig, fld, st_, dr, ref_f, k0=k0, max_len=len_f + 6.0, presteer=(d_prev != dr) or d_prev == 0,
                    need=need_c, stop=lambda x_, z_, a_, b_, s_: (np.array(rig.trailer_origin(x_, z_, a_, b_)) - T)
                    @ hd * (1 if dr > 0 else -1) >= -0.02)
                ref = ref_f
            else:
                out, mt, mr, why, ref = leg(st_, dr, d_prev, k0, along)
            if why != "ok":
                return None
            lat, ang, phi = aligned(out[-1])
            _DBG.append((round(float(lat), 2), round(math.degrees(ang), 1), round(math.degrees(phi), 1),
                         round(along, 1), dr, attempt))
            good = lat <= 0.35 and ang <= math.radians(3.0) and phi <= math.radians(6.0)
            if dr > 0 and not good:
                return None
            tg = len(refs) + 1
            refs[tg] = (ref, True)
            states += out[1:]
            dirs += [dr] * (len(out) - 1)
            tags += [tg] * (len(out) - 1)
            if good:
                return states, dirs, tags, refs
            # доехал до места, но криво — выехать вперёд по оси места и сдать ещё раз
            st_ = out[-1]
            o = np.array(rig.trailer_origin(*st_))
            along_now = float((o - T) @ hd)
            pl = max(8.0, min(20.0, 26.0 - along_now))
            out2, mt2, mr2, why2, ref2 = pull(st_, pl)
            if why2 != "ok":
                return None
            tg = len(refs) + 1
            refs[tg] = (ref2, False)
            states += out2[1:]
            dirs += [1] * (len(out2) - 1)
            tags += [tg] * (len(out2) - 1)
            st_ = out2[-1]
            o = np.array(rig.trailer_origin(*st_))
            along = float((o - T) @ hd)
            if along <= 3.0:
                return None
            d_prev, k0 = 1, 0.0
        return None

    # ---- веер: от места выезжаем вперёд по оси S м и уходим дугой; заезд задним ходом — точно по нему
    # обратно (кинематика обратима). Для места «насквозь» — ещё веер выезда назад (заезд вперёд).
    def fan(dout):
        out_f = []
        dk = DELTA_RATE / V_REV / rig.wb * 0.5
        lim = PHI_REV - math.radians(6)
        for S in (2.0, 6.0, 11.0, 17.0):
            for kf in (-1.0, -0.6, -0.3, 0.3, 0.6, 1.0, 0.0):
                x_, z_, a_, b_ = R_f[0], R_f[1], th_h, th_h
                sts = [(x_, z_, a_, b_)]
                k, s_, ds = 0.0, 0.0, 0.5
                while s_ < 60.0:
                    turned = abs(wrap(a_ - th_h))
                    if s_ < S or turned > math.radians(110):
                        kt = 0.0
                    else:
                        kt = kf * rig.kmax
                    k += max(-dk, min(dk, kt - k))
                    x_, z_, a_, b_ = step_rig(rig, x_, z_, a_, b_, k, dout * ds)
                    s_ += ds
                    if rig.trailer and abs(wrap(a_ - b_)) > lim:
                        break
                    st, sr = fld.slack(rig, [x_], [z_], [a_], [b_])
                    if min(st[0], sr[0]) < need_end(x_, z_, a_, b_):
                        break
                    sts.append((x_, z_, a_, b_))
                    if kf == 0.0 and s_ > 30.0:
                        break
                if len(sts) > 8:
                    out_f.append((-dout, np.array(sts)))
        return out_f

    funnels = fan(1) + ([] if dock else fan(-1))
    _DBG_F[:] = [funnels, cur]
    fhash = {}
    for fi, (din, F) in enumerate(funnels):
        for j in range(8, len(F)):
            fhash.setdefault((int(F[j, 0] // 1.5), int(F[j, 1] // 1.5)), []).append((fi, j))
    ftried = set()
    # эвристика тянет и к вееру: точки веера — тоже цели, и в их клетках нужный курс — их курс
    fpts = [tuple(F[j, :2]) for _d, F in funnels for j in range(8, len(F), 4)]
    hgrid[0] = grid_dist(fld, [tuple(q) for q in pre] + fpts, free_r=3.0)
    fhead = {}
    for _d, F in funnels:
        for j in range(8, len(F), 2):
            fhead.setdefault((int(F[j, 0] // 3), int(F[j, 1] // 3)), []).append(F[j, 2])
    fh_ref[0] = fhead

    def fmatch(x, z, a, b):
        best_ = None
        ix, iz = int(x // 1.5), int(z // 1.5)
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for fi, j in fhash.get((ix + dx, iz + dz), ()):
                    F = funnels[fi][1]
                    dd_ = math.hypot(F[j, 0] - x, F[j, 1] - z)
                    if dd_ > 1.3:
                        continue
                    da = abs(wrap(F[j, 2] - a))
                    dp = abs(wrap((F[j, 2] - F[j, 3]) - (a - b))) if rig.trailer else 0.0
                    if da > math.radians(9) or dp > math.radians(10):
                        continue
                    sc = dd_ + 6.0 * da + 4.0 * dp
                    if best_ is None or sc < best_[0]:
                        best_ = (sc, fi, j)
        return best_

    def connect_ok2(x, z, a, b, d):
        return fmatch(x, z, a, b) is not None or connect_ok(x, z, a, b, d)

    def connect2(x, z, a, b, d, k0):
        m_ = fmatch(x, z, a, b)
        if m_ is not None and (m_[1], m_[2] // 4) not in ftried:
            ftried.add((m_[1], m_[2] // 4))
            din, F = funnels[m_[1]]
            path_ = F[m_[2]::-1]                      # от точки попадания обратно к месту
            if din < 0 and rig.trailer:
                ax_, az_ = rig.trailer_axle(path_[:, 0], path_[:, 1], path_[:, 2], path_[:, 3])
                ref_ = np.stack([ax_, az_], 1)
            else:
                ref_ = path_[:, :2]
            ref_ = np.concatenate([ref_, ref_[-1] + (ref_[-1] - ref_[-2]) * np.arange(1, 12)[:, None]])
            res_ = connect(x, z, a, b, d, k0, first=(din, ref_, 0.5 * len(path_)))
            if res_ is not None:
                return res_
        if connect_ok(x, z, a, b, d):
            return connect(x, z, a, b, d, k0)
        return None

    # подъезд старым планировщиком (быстрый, только вперёд) — к точке перед местом
    def via_old():
        from .yard import plan_enter as old_enter
        goal_pt = R_f + hd * (14.0 if dock else 0.0)
        try:
            path_, _inf = old_enter(yard, ox, oz, fx, fz, tuple(goal_pt), gate_xz, trailer_xz, rig.L1)
        except Exception:
            return None
        if path_ is None or len(path_) < 6:
            return None
        sts = states_along(rig, path_, start)
        sts[0] = start
        st_, sr_ = fld.slack(rig, sts[:, 0], sts[:, 1], sts[:, 2], sts[:, 3])
        nd = Search(fld, rig, start, margin=0.15).need(sts[:, 0], sts[:, 1])
        bad = np.nonzero(np.minimum(st_, sr_) < nd)[0]
        n = (int(bad[0]) - 3) if len(bad) else len(sts)
        n = min(n, len(sts) - 3)                 # не до самого конца: оставить место для манёвра
        if n < 4:
            return None
        return sts[:n]

    tried = []
    pre_states = None
    # разные веса — поиск капризен: что не нашлось одним, часто находится другим
    stages = (("прямо", 0.5, 2.5, (0.4, 1.2)), ("через подъезд", 0.4, 2.5, (0.4, 1.2)),
              ("прямо", 0.3, 2.0, (1.5, 2.0)), ("через подъезд", 0.2, 2.0, (1.5, 2.0)),
              ("прямо", 0.15, 3.0, (0.2, 1.0)))
    for stage, margin, w_, clr_ in stages:
        margin_[0] = margin
        s0_ = start
        if stage == "через подъезд":
            if pre_states is None:
                pre_states = via_old()
                if pre_states is None:
                    tried.append("подъезда старым способом нет")
                    pre_states = False
            if pre_states is False:
                continue
            s0_ = tuple(pre_states[-1])
        srch = Search(fld, rig, s0_, margin=margin, time_limit=time_limit, w_h=w_, clr=clr_)
        if stage == "через подъезд":
            srch.s0 = min(srch.s0, float(Search(fld, rig, start, margin=margin).s0))
        cur[0] = srch
        ftried.clear()
        res = srch.run(None, h, connect=connect2, connect_ok=connect_ok2)
        if res is None:
            tried.append(f"{stage}, запас {margin:.2f}: не нашёл ({srch.iters} узлов)")
            continue
        if stage == "через подъезд":
            k_ = len(pre_states)
            res = ([tuple(q) for q in pre_states] + list(res[0][1:]), [1] * k_ + list(res[1][1:]),
                   [0] * k_ + list(res[2][1:]), res[3])
        plan = _finish(fld, rig, res, kind="park")
        e = plan.segs[-1].T[-1] - T
        plan.final_err = (float(np.hypot(*e)), math.degrees(abs(wrap(plan.segs[-1].st[-1, 3] - th_h))))
        plan.extra.update(target=T, spot=T0, hd=hd, shift=shift, gap=gap)
        ok_, why_ = sim_check(plan, fld, rig, start, float(Search(fld, rig, start).s0))
        if ok_:
            se = plan.extra["sim"]["end"]
            to_ = np.array(rig.trailer_origin(*se))
            if np.hypot(*(to_ - T)) > 0.6 or abs(wrap(se[3] - th_h)) > math.radians(4):
                ok_, why_ = False, f"прогон: прицеп мимо на {np.hypot(*(to_ - T)):.1f} м"
        if not ok_:
            tried.append(f"{stage}, запас {margin:.2f}: {why_}")
            continue
        plan.info = (f"{len(plan.segs)} приём(а), назад {plan.n_rev}, путь {plan.length:.0f} м, "
                     f"{'до рампы (борт в 0.3 м), ' if shift > 0 else ''}"
                     f"прицеп встанет в {plan.final_err[0]:.2f} м / {plan.final_err[1]:.1f}°, "
                     f"зазор тягача {plan.slack_truck:.1f} м, прицепа {plan.slack_trailer:.1f} м, "
                     f"{srch.iters} узлов")
        return plan, plan.info
    lens = sorted((len(F) for _d, F in funnels), reverse=True)
    return None, "; ".join(tried) + f"; веер {len(funnels)} (длины {lens[:4]}), рампа {'да' if dock else 'нет'}"


def states_along(rig: Rig, path_xz: np.ndarray, start) -> np.ndarray:
    """Путь точки тягача (вперёд) → состояния (задняя ось, курсы), прицеп — по кинематике от start."""
    p = np.asarray(path_xz, float)
    dd = np.gradient(p, axis=0)
    th = np.unwrap(np.arctan2(dd[:, 1], dd[:, 0]))
    R = p - np.stack([np.cos(th), np.sin(th)], 1) * rig.rear
    b = start[3]
    out = []
    for i in range(len(p)):
        if i:
            ds = math.hypot(*(R[i] - R[i - 1]))
            if rig.trailer and ds > 1e-6:
                ph = th[i - 1] - b
                k = (th[i] - th[i - 1]) / ds
                b = b + (math.sin(ph) - rig.M * k * math.cos(ph)) / rig.L1 * ds
        out.append((R[i, 0], R[i, 1], wrap(th[i]), wrap(b)))
    return np.array(out)


def sim_check(plan: "Plan", fld: Field, rig: Rig, start, s0: float) -> tuple[bool, str]:
    """Прогнать план регулятором (как поедет в игре). s0 — зазор на старте (если уже стоим вплотную)."""
    sim = simulate(plan, fld, rig, start)
    plan.extra["sim"] = sim
    if not sim["ok"]:
        return False, f"прогон: {sim['why']}"
    lim = min(0.0, s0) - 0.05
    pt, pr = sim.get("path_truck", 9.9), sim.get("path_trailer", 9.9)
    if min(pt, pr) < lim:
        return False, f"прогон: задевает (тягач {pt:.1f}, прицеп {pr:.1f} м)"
    return True, ""


def _finish(fld, rig, res, kind="") -> Plan:
    states, dirs = res[0], res[1]
    segs = _split(rig, states, dirs, *(res[2:4] if len(res) > 2 else ()))
    allst = np.array(states)
    st, sr = fld.slack(rig, allst[:, 0], allst[:, 1], allst[:, 2], allst[:, 3])
    return Plan(segs=segs, slack_truck=float(st.min()), slack_trailer=float(sr.min()) if rig.trailer else 9.9,
                kind=kind)


def plan_exit(yard: dict, ox, oz, fx, fz, lane_xz: np.ndarray, gate_xz, trailer_xz, rig: Rig, *,
              time_limit: float = 25.0, ymap=None):
    """Со двора на полосу за воротами, если надо — с манёвром вперёд-назад."""
    from .yard import YardMap
    if ymap is None:
        ymap = yard_map(yard, rig, ox, oz, fx, fz, trailer_xz, gate_xz, kind="exit")
    fld = Field(ymap)
    start = rig.state_from_game(ox, oz, fx, fz, trailer_xz)
    k = min(len(lane_xz) - 2, 6)
    gd = lane_xz[k + 1] - lane_xz[k]
    th_g = math.atan2(gd[1], gd[0])
    G = lane_xz[k]
    RG = G - np.array([math.cos(th_g), math.sin(th_g)]) * rig.rear
    hgrid = grid_dist(fld, [tuple(RG)])

    def h(x, z, a, b):
        dd = hgrid(x, z)
        if dd is None:
            dd = 2.0 * math.hypot(x - RG[0], z - RG[1]) + 40.0
        return dd + 4.0 * abs(wrap(a - th_g)) * min(1.0, dd / 15.0 + 0.3) + 1.0 * abs(wrap(a - b))

    def goal(x, z, a, b, d):
        if d < 0:
            return False
        ox_, oz_ = rig.origin(x, z, a)
        return (math.hypot(ox_ - G[0], oz_ - G[1]) < 2.0 and abs(wrap(a - th_g)) < math.radians(15)
                and abs(wrap(a - b)) < math.radians(30))

    tried = []
    for margin, w_, clr_ in ((0.5, 2.5, (0.4, 1.2)), (0.3, 2.0, (1.5, 2.0)), (0.15, 3.0, (0.2, 1.0))):
        srch = Search(fld, rig, start, margin=margin, time_limit=time_limit, w_h=w_, clr=clr_)
        res = srch.run(goal, h)
        if res is None:
            tried.append(f"запас {margin:.2f}: не нашёл ({srch.iters} узлов)")
            continue
        plan = _finish(fld, rig, res, kind="exit")
        ok_, why_ = sim_check(plan, fld, rig, start, srch.s0)
        if not ok_:
            tried.append(f"запас {margin:.2f}: {why_}")
            continue
        plan.extra["lane_from"] = k + 1
        plan.info = (f"{len(plan.segs)} приём(а), назад {plan.n_rev}, путь {plan.length:.0f} м, "
                     f"зазор тягача {plan.slack_truck:.1f} м, прицепа {plan.slack_trailer:.1f} м, {srch.iters} узлов")
        return plan, plan.info
    return None, "; ".join(tried)


def plan_enter(yard: dict, ox, oz, fx, fz, goal_xz, gate_xz, trailer_xz, rig: Rig, *,
               tol: float = 9.0, time_limit: float = 20.0, ymap=None):
    """Через ворота к месту (встать рядом, курс любой), с манёврами, если тесно."""
    from .yard import YardMap
    if ymap is None:
        ymap = yard_map(yard, rig, ox, oz, fx, fz, trailer_xz, gate_xz, kind="enter")
    fld = Field(ymap)
    start = rig.state_from_game(ox, oz, fx, fz, trailer_xz)
    gx, gz = float(goal_xz[0]), float(goal_xz[1])
    hgrid = grid_dist(fld, [(gx, gz)], free_r=tol * 0.7)

    def h(x, z, a, b):
        dd = hgrid(x, z)
        if dd is None:
            dd = 2.0 * math.hypot(x - gx, z - gz) + 40.0
        return max(0.0, dd - tol * 0.8) + 0.8 * abs(wrap(a - b))

    def goal(x, z, a, b, d):
        ox_, oz_ = rig.origin(x, z, a)
        return d > 0 and math.hypot(ox_ - gx, oz_ - gz) < tol and abs(wrap(a - b)) < math.radians(25)

    tried = []
    for margin, w_, clr_ in ((0.5, 2.5, (0.4, 1.2)), (0.3, 2.0, (1.5, 2.0)), (0.15, 3.0, (0.2, 1.0))):
        srch = Search(fld, rig, start, margin=margin, time_limit=time_limit, w_h=w_, clr=clr_)
        res = srch.run(goal, h)
        if res is None:
            tried.append(f"запас {margin:.2f}: не нашёл ({srch.iters} узлов)")
            continue
        plan = _finish(fld, rig, res, kind="enter")
        ok_, why_ = sim_check(plan, fld, rig, start, srch.s0)
        if not ok_:
            tried.append(f"запас {margin:.2f}: {why_}")
            continue
        plan.info = (f"{len(plan.segs)} приём(а), назад {plan.n_rev}, путь {plan.length:.0f} м, "
                     f"зазор тягача {plan.slack_truck:.1f} м, прицепа {plan.slack_trailer:.1f} м")
        return plan, plan.info
    return None, "; ".join(tried)


def seg_stop(seg: Segment):
    """Конец куска: ведомая точка (ось прицепа задним ходом, иначе задняя ось) дошла до конца по плану."""
    trk = seg.tracked()
    end = trk[-1]
    j = max(0, len(trk) - 4)
    dv = trk[-1] - trk[j]
    n = math.hypot(*dv) or 1.0
    dv = dv / n
    rig = seg.rig

    def stop(x, z, a, b, ss):
        if seg.dir < 0 and rig.trailer:
            p = np.array(rig.trailer_axle(x, z, a, b))
        else:
            p = np.array([x, z])
        d = p - end
        return d @ dv >= -0.02 and math.hypot(*d) < 3.0
    return stop


# ---------------------------------------------------------------- проверка плана прогоном регулятора
def simulate(plan: Plan, fld: Field, rig: Rig, start, delta_rate: float = DELTA_RATE):
    """Проехать весь план регулятором с медленным рулём (как в игре): на каждом куске — от того
    места, где реально встали. Вернёт dict: мин. зазоры, итог, конечное состояние, отклонение."""
    s = tuple(start)
    mt = mr = 9.9
    max_e = 0.0
    k0 = 0.0
    every = [s]
    for n, seg in enumerate(plan.segs):
        ref = seg.ref()
        stop = seg_stop(seg)
        presteer = n > 0 and seg.dir != plan.segs[n - 1].dir
        out, a_t, a_r, why = drive_sim(rig, fld, s, seg.dir, ref, k0=k0, stop=stop,
                                       max_len=seg.length * 1.5 + 5.0, presteer=presteer,
                                       delta_rate=delta_rate)
        mt, mr = min(mt, a_t), min(mr, a_r)
        every.extend(out[1:])
        # отклонение от плана (по задней оси)
        arr = np.array(out)
        dd = np.hypot(arr[:, None, 0] - seg.R[None, :, 0], arr[:, None, 1] - seg.R[None, :, 1]).min(1)
        max_e = max(max_e, float(dd.max()))
        if why != "ok":
            return {"ok": False, "why": f"кусок {n + 1}: {why}", "slack_truck": mt, "slack_trailer": mr,
                    "max_dev": max_e, "end": out[-1]}
        s = out[-1]
        if len(out) >= 2:
            ds_ = math.hypot(out[-1][0] - out[-2][0], out[-1][1] - out[-2][1]) * seg.dir
            k0 = wrap(out[-1][2] - out[-2][2]) / ds_ if abs(ds_) > 1e-3 else 0.0
    # зазор в пути — без самого места и прямого заезда на него (там терпим тесноту, как на месте)
    E = np.array(every)
    st_, sr_ = fld.slack(rig, E[:, 0], E[:, 1], E[:, 2], E[:, 3])
    tgt = plan.extra.get("target")
    if tgt is not None:
        to = np.stack(rig.trailer_origin(E[:, 0], E[:, 1], E[:, 2], E[:, 3]), 1)
        far = np.hypot(*(to - np.asarray(tgt)).T) > rig.tr_back + 4.0
    else:
        far = np.ones(len(E), bool)
    pt = float(st_[far].min()) if far.any() else 9.9
    pr = float(sr_[far].min()) if far.any() and rig.trailer else 9.9
    return {"ok": True, "why": "ok", "slack_truck": mt, "slack_trailer": mr, "max_dev": max_e, "end": s,
            "path_truck": pt, "path_trailer": pr}
