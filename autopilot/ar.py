"""Разметка прямо на дороге: лента пути автопилота и рамки вокруг машин.

Две половины:
  * build_scene — зовёт цикл программы (50 раз в секунду): собирает «сцену» — точки мира
    (края ленты, углы коробок машин с их скоростью);
  * Layer — живёт в оверлее: каждый кадр (до 120 в секунду) читает свежую камеру игры,
    переводит сцену на экран и ДВИГАЕТ уже созданные фигуры холста (не создаёт заново).
Мир меняется медленно, а камера (голова водителя, качка кабины) — каждый кадр игры, поэтому
плавность даёт именно частое чтение камеры; машины между обновлениями сцены едут по своей скорости.
"""

from __future__ import annotations

import math
import time

import numpy as np

TAG = "ar"
HALF_W = 1.25               # половина ширины ленты, м (след тягача)
PATH_FROM, PATH_TO = 3.0, 150.0   # точки ленты от и до, м вдоль пути
NEAR_CUT = 8.5              # лента начинается в стольких метрах от камеры (ближе — капот и приборная панель)
OTHER_AHEAD, OTHER_SIDE = 120.0, 7.5   # «остальные» машины: впереди до, вбок до (м)
BEND_DEG, BEND_MIN = 14.0, 70.0   # лента обрывается за изгибом пути больше стольких градусов (но не ближе метров)
CLEARANCE = 0.2             # низ коробки машины выше асфальта примерно на столько, м
MAX_CARS = 8                # рамок на экране не больше
MAX_AGE = 0.15              # дольше этого сцену по скорости не продлеваем, с
NEAR = 1.0                  # ближе к камере не рисуем

GREEN, BLUE, ORANGE, YELLOW, GREY = "#43d17a", "#4fb3ff", "#ff9f2e", "#ffd84a", "#9aa6b2"
LABEL_BG = "#14181e"
FONT_FACE = "Segoe UI Semibold"


# ---------------- сбор сцены (цикл программы)
class Scene:
    """Снимок мира для разметки. Не меняется после создания — оверлей читает его из другого потока."""
    __slots__ = ("t", "edges", "centre", "pts", "vel", "starts", "cars", "has_cars")

    def __init__(self):
        self.t = 0.0            # time.perf_counter() в момент сбора
        self.edges = None       # (n, 2, 3): левый и правый край ленты, мир (x, y, z)
        self.centre = None      # (n, 3): середина ленты
        self.pts = None         # (k, 3): углы коробок всех машин подряд
        self.vel = None         # (k, 3): скорость каждой точки, м/с
        self.starts = None      # (m,): с какой точки начинается каждая машина
        self.cars = []          # [(вид, подпись)] — 'lead' за ней едем, 'cut' влезает, 'other' попутная рядом
        self.has_cars = False   # машины из памяти игры есть (иначе рамки рисует камера-нейросеть)


def _stations(end: float) -> list:
    """Где вдоль пути ставить точки ленты: вблизи часто, вдали реже (там они сливаются)."""
    out, s = [], PATH_FROM
    while s < end:
        out.append(s)
        s += 2.0 if s < 40.0 else 4.0 if s < 80.0 else 8.0
    out.append(end)
    return out


def _smooth(ss, ks, ky):
    """Гладкая кривая через узлы (ks, ky) в точках ss: кубические куски с наклоном в узле
    как у соседних отрезков. Дорога в игре — тоже гладкая кривая между узлами; ломаная
    на подъёмах и спусках даёт ошибку в полметра, и дальний конец ленты «уплывает»."""
    ks, ky, ss = np.asarray(ks, float), np.asarray(ky, float), np.asarray(ss, float)
    n = len(ks)
    if n < 3:
        return np.interp(ss, ks, ky)
    h = np.diff(ks)
    d = np.diff(ky) / h
    m = np.empty(n)
    m[0], m[-1] = d[0], d[-1]
    # наклон в узле — средний по длине соседних кусков (короткий кусок развязки со случайным
    # наклоном больше не задаёт наклон соседнему длинному — иначе лента «прыгала» на метры);
    # на перегибе (подъём → спуск) наклон 0, и не круче, чем позволяют соседние отрезки
    # (Фрич–Карлсон) — кривая не перелетает высоты узлов
    m[1:-1] = (d[:-1] * h[:-1] + d[1:] * h[1:]) / (h[:-1] + h[1:])
    flip = d[:-1] * d[1:] <= 0
    m[1:-1][flip] = 0.0
    lim = 3.0 * np.minimum(np.abs(d[:-1]), np.abs(d[1:]))
    m[1:-1] = np.clip(m[1:-1], -lim, lim)
    i = np.clip(np.searchsorted(ks, ss, side="right") - 1, 0, n - 2)
    t = np.clip((ss - ks[i]) / h[i], 0.0, 1.0)
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * ky[i] + (t3 - 2 * t2 + t) * h[i] * m[i]
            + (-2 * t3 + 3 * t2) * ky[i + 1] + (t3 - t2) * h[i] * m[i + 1])


def path_heights(m, path, x: float, z: float, y: float, ss) -> np.ndarray:
    """Высота дороги в точках ss (м вдоль пути). По карте известны высоты концов каждого куска
    полосы; между ними — гладкая кривая. Привязка: под тягачом высота равна y тягача."""
    flat = np.full(len(ss), float(y))
    segs = list(path.segs or [])
    if m is None or not segs:
        return flat
    try:
        s0 = segs[0]
        t0 = float(m.project(s0, x, z)[1])
        L0 = max(float(m.length[s0]), 1e-3)
        ks, ky = [-t0 * L0], [float(m.y[s0][0])]
        # кусок позади нас — чтобы наклон в начале был правильным
        pred = m.predecessors(s0)
        if pred:
            p = pred[0]
            ks.insert(0, ks[0] - max(float(m.length[p]), 1e-3))
            ky.insert(0, float(m.y[p][0]))
        acc = (1.0 - t0) * L0
        ks.append(acc)
        ky.append(float(m.y[s0][1]))
        for sg in segs[1:]:
            if acc > PATH_TO + 60.0:
                break
            L = float(m.length[sg])
            if L < 1e-3:
                continue
            acc += L
            ks.append(acc)
            ky.append(float(m.y[sg][1]))
        ks, ky = np.asarray(ks), np.asarray(ky)
        keep = np.concatenate([[True], np.diff(ks) > 0.05])        # слипшиеся узлы
        ks, ky = ks[keep], ky[keep]
        prof = _smooth(np.concatenate([[0.0], ss]), ks, ky)
        prof = prof[1:] - prof[0]
        # дороги в игре не круче ~10 %: всё, что круче, — ошибка высот в карте
        lim = 0.5 + 0.10 * np.abs(np.asarray(ss, float))
        prof = np.clip(prof, -lim, lim)
        if np.all(np.isfinite(prof)) and float(np.max(np.abs(prof))) < 30.0:
            return flat + prof
    except Exception:
        pass
    return flat


def _bend_limit(path, end: float) -> float:
    """Докуда вести ленту на повороте. Высоту дороги вдали мы знаем с ошибкой в дециметры; на прямой
    это незаметно, а на повороте лента из-за неё съезжает вбок от полосы. Поэтому за изгибом
    больше BEND_DEG ленту обрываем (но не ближе BEND_MIN метров)."""
    s, xz = path.s, path.xz
    n = int(np.searchsorted(s, end))
    if n < 12:
        return end
    d = np.diff(xz[:n + 1:4], axis=0)                 # шаг ≈4 м — направление без шума
    ang = np.unwrap(np.arctan2(d[:, 1], d[:, 0]))
    turned = np.abs(ang - ang[0]) > math.radians(BEND_DEG)
    if not turned.any():
        return end
    return max(BEND_MIN, min(end, float(s[min(int(np.argmax(turned)) * 4, len(s) - 1)])))


def _heights_with_cars(m, path, x, z, y, ss, src) -> np.ndarray:
    """Высоты ленты по карте, поправленные по машинам на нашей дороге: они стоят колёсами на асфальте,
    и их высоту игра даёт точно. Поправка тянется от нуля под тягачом через каждую такую машину."""
    cars = []
    if src is not None:
        by_id = {c.id: c for c in src[0]}
        for r in src[1] or []:
            c = by_id.get(r.id)
            if c is None or not (6.0 < r.s < PATH_TO + 30.0 and abs(r.e) < 9.0 and r.along > 0.9):
                continue
            i = int(np.argmin((path.xz[:, 0] - c.x) ** 2 + (path.xz[:, 1] - c.z) ** 2))
            if 0 < i < len(path.s) - 1:
                cars.append((float(path.s[i]), c.y - c.height / 2.0 - CLEARANCE))
    if not cars:
        return path_heights(m, path, x, z, y, ss)
    cars.sort()
    cs = np.asarray([a for a, _ in cars])
    prof = path_heights(m, path, x, z, y, np.concatenate([ss, cs]))
    yy, at_cars = prof[:len(ss)], prof[len(ss):]
    res = np.asarray([b for _, b in cars]) - at_cars
    ok = np.abs(res) < 0.3 + 0.012 * cs               # больше — она на другом уровне (мост, съезд)
    if not ok.any():
        return yy
    return yy + np.interp(ss, np.concatenate([[0.0], cs[ok]]), np.concatenate([[0.0], res[ok]]))


def build_scene(m, path, x: float, y: float, z: float, src=None, now: float | None = None) -> Scene:
    """Собрать сцену. path — путь планировщика (или None); src — (машины, они же в осях пути,
    ведущая, влезает) из блока «машины из памяти игры» или None, если той памяти нет."""
    sc = Scene()
    sc.t = time.perf_counter() if now is None else now
    lead = src[2] if src is not None else None

    if path is not None and len(path.s) >= 3:
        end = min(PATH_TO, float(path.s[-1]), float(path.end_of_road))
        if lead is not None:
            end = min(end, float(lead.s) + 2.0)      # до машины впереди — не рисовать сквозь неё
        if end > PATH_FROM + 4.0:
            end = _bend_limit(path, end)
            ss = np.asarray(_stations(end))
            px = np.interp(ss, path.s, path.xz[:, 0])
            pz = np.interp(ss, path.s, path.xz[:, 1])
            yy = _heights_with_cars(m, path, x, z, y, ss, src)
            dx, dz = np.gradient(px), np.gradient(pz)
            n = np.hypot(dx, dz)
            n[n == 0] = 1.0
            nx, nz = -dz / n * HALF_W, dx / n * HALF_W            # вправо от направления пути
            centre = np.stack([px, yy, pz], axis=1)
            off = np.stack([nx, np.zeros(len(ss)), nz], axis=1)
            sc.centre = centre
            sc.edges = np.stack([centre - off, centre + off], axis=1)

    if src is not None:
        cars, rels, _lead, cut = src
        sc.has_cars = True
        by_id = {c.id: c for c in cars}
        chosen = []
        for r in rels or []:
            c = by_id.get(r.id)
            if c is None:
                continue
            if lead is not None and r.id == lead.id:
                label = f"{max(r.s, 0.0):.0f} м · {max(r.v_long, 0.0) * 3.6:.0f} км/ч"
                chosen.append((0, r.s, "cut" if cut else "lead", ("влезает · " if cut else "") + label, c))
            elif 0.0 < r.s < OTHER_AHEAD and abs(r.e) < OTHER_SIDE and r.v_long > -2.0 and abs(r.dy) < 4.0:
                chosen.append((1, r.s, "other", "", c))
        chosen.sort(key=lambda it: (it[0], it[1]))                # ведущая, потом ближние
        pts, vel, starts = [], [], []
        for _o, _s, kind, label, c in chosen[:MAX_CARS]:
            hx, hz = c.heading
            y0, y1 = c.y - c.height / 2.0, c.y + c.height / 2.0
            starts.append(len(pts))
            for (bx, bz, ln, w, fx, fz) in [(c.x, c.z, c.length, c.width, hx, hz)] + list(c.trailers):
                for sl in (-0.5, 0.5):
                    for sw in (-0.5, 0.5):
                        X = bx + fx * ln * sl - fz * w * sw
                        Z = bz + fz * ln * sl + fx * w * sw
                        pts.append((X, y0, Z))
                        pts.append((X, y1, Z))
            vel += [(hx * c.speed, 0.0, hz * c.speed)] * (len(pts) - starts[-1])
            sc.cars.append((kind, label))
        if pts:
            sc.pts = np.asarray(pts, dtype=np.float64)
            sc.vel = np.asarray(vel, dtype=np.float64)
            sc.starts = np.asarray(starts, dtype=np.intp)
    return sc


# ---------------- рисование (оверлей)
def _screen(view, P, W, H):
    """Точки мира P (..., 3) → экран: x, y (пиксели) и «годится» (перед камерой и не улетела далеко за край)."""
    d = P - (view.x, view.y, view.z)
    depth = d @ np.asarray(view.fwd)
    ok = depth >= NEAR
    dz = np.where(ok, depth, 1.0)
    nx = view.px * (d @ np.asarray(view.right)) / dz
    ny = view.py * (d @ np.asarray(view.up)) / dz
    ok &= (np.abs(nx) < 3.0) & (np.abs(ny) < 3.0)
    return (0.5 + 0.5 * nx) * W, (0.5 - 0.5 * ny) * H, ok


def ribbon_xy(view, sc: Scene, W, H):
    """Края ленты на экране: (левый (n, 2), правый (n, 2)) или None. Начало ленты считается от
    камеры этого кадра (а не от места, где сцену собрали) — поэтому ближний край не дёргается."""
    E, C = sc.edges, sc.centre
    if E is None or len(E) < 2:
        return None
    dist = np.hypot(C[:, 0] - view.x, C[:, 2] - view.z)
    far = dist >= NEAR_CUT
    if not far.any():
        return None
    i = int(np.argmax(far))
    if i > 0:
        f = (NEAR_CUT - dist[i - 1]) / max(dist[i] - dist[i - 1], 1e-6)
        E = np.concatenate([(E[i - 1] + (E[i] - E[i - 1]) * f)[None], E[i:]])
    sx, sy, ok = _screen(view, E, W, H)
    row = ok.all(axis=1)
    if not row.any():
        return None
    a = int(np.argmax(row))
    bad = np.flatnonzero(~row[a:])
    b = a + int(bad[0]) if len(bad) else len(row)
    if b - a < 2:
        return None
    xy = np.stack([sx[a:b], sy[a:b]], axis=2)                     # (n, 2 края, 2)
    return xy[:, 0], xy[:, 1]


def car_rects(view, sc: Scene, W, H, age: float):
    """Рамки машин на экране: [(вид, подпись, x1, y1, x2, y2)]. Машины продлены по скорости на age секунд."""
    if sc.pts is None:
        return []
    sx, sy, ok = _screen(view, sc.pts + sc.vel * age, W, H)
    st = sc.starts
    x1, x2 = np.minimum.reduceat(sx, st), np.maximum.reduceat(sx, st)
    y1, y2 = np.minimum.reduceat(sy, st), np.maximum.reduceat(sy, st)
    good = np.logical_and.reduceat(ok, st)                        # хоть угол за камерой — она сбоку от нас
    out = []
    for j, (kind, label) in enumerate(sc.cars):
        if not good[j]:
            continue
        a, b, c, d = float(x1[j]), float(y1[j]), float(x2[j]), float(y2[j])
        if c < 0 or a > W or d < 0 or b > H or c - a > 0.8 * W or d - b > 0.9 * H:
            continue
        out.append((kind, label, a, b, c, d))
    return out


class Layer:
    """Фигуры разметки на холсте tk. Создаются один раз; каждый кадр им меняют координаты."""

    def __init__(self, canvas, measure=None):
        c = self.c = canvas
        self.measure = measure                # функция (текст, размер шрифта в пикселях) → ширина; None — шрифт tk
        self._fonts = {}
        self._widths = {}
        self._cfg = {}                        # что уже выставлено у фигуры — чтобы не дёргать tk зря
        self.poly = c.create_polygon(0, 0, 0, 0, 0, 0, fill=GREEN, outline="", stipple="gray25", state="hidden",
                                     tags=TAG)
        self.left = c.create_line(0, 0, 0, 0, fill=GREEN, width=2, state="hidden", tags=TAG)
        self.right = c.create_line(0, 0, 0, 0, fill=GREEN, width=2, state="hidden", tags=TAG)
        self.slots = []
        for _ in range(MAX_CARS):
            rect = c.create_rectangle(0, 0, 0, 0, outline=GREY, width=1, state="hidden", tags=TAG)
            bg = c.create_rectangle(0, 0, 0, 0, fill=LABEL_BG, outline=ORANGE, width=1, state="hidden", tags=TAG)
            txt = c.create_text(0, 0, text="", fill=ORANGE, anchor="center", state="hidden", tags=TAG)
            self.slots.append((rect, bg, txt))
        for it in self._all():
            self._cfg[it] = {"state": "hidden"}
        c.tag_lower(TAG)                      # под панелью оверлея

    def _all(self):
        return [self.poly, self.left, self.right] + [i for s in self.slots for i in s]

    def _set(self, item, **kw):
        cur = self._cfg[item]
        new = {k: v for k, v in kw.items() if cur.get(k) != v}
        if new:
            self.c.itemconfigure(item, **new)
            cur.update(new)

    def _width(self, text, px):
        key = (text, px)
        w = self._widths.get(key)
        if w is None:
            if self.measure is not None:
                w = self.measure(text, px)
            else:
                f = self._fonts.get(px)
                if f is None:
                    import tkinter.font as tkfont
                    f = self._fonts[px] = tkfont.Font(root=self.c, family=FONT_FACE, size=-px)
                w = f.measure(text)
            if len(self._widths) > 400:
                self._widths.clear()
            self._widths[key] = w
        return w

    def hide(self):
        for it in self._all():
            self._set(it, state="hidden")

    def update(self, view, W, H, sc: Scene, k: float = 1.0, color: str = GREEN, fill: bool = True, now=None):
        """Один кадр: поставить ленту и рамки по камере view."""
        c = self.c
        rib = ribbon_xy(view, sc, W, H)
        if rib is None:
            for it in (self.poly, self.left, self.right):
                self._set(it, state="hidden")
        else:
            lp, rp = rib
            wd = max(2, int(2 * k))
            lf, rf = lp.ravel().tolist(), rp.ravel().tolist()
            if fill:
                c.coords(self.poly, *lf, *rp[::-1].ravel().tolist())
                self._set(self.poly, state="normal", fill=color)
            else:
                self._set(self.poly, state="hidden")
            c.coords(self.left, *lf)
            c.coords(self.right, *rf)
            self._set(self.left, state="normal", fill=color, width=wd)
            self._set(self.right, state="normal", fill=color, width=wd)

        now = time.perf_counter() if now is None else now
        age = min(max(now - sc.t, 0.0), MAX_AGE)
        rects = car_rects(view, sc, W, H, age)
        px = max(11, int(15 * k))
        for j, (rect, bg, txt) in enumerate(self.slots):
            if j >= len(rects):
                self._set(rect, state="hidden")
                self._set(bg, state="hidden")
                self._set(txt, state="hidden")
                continue
            kind, label, x1, y1, x2, y2 = rects[j]
            c.coords(rect, x1, y1, x2, y2)
            if kind == "other" or not label:
                self._set(rect, state="normal", outline=GREY, width=1)
                self._set(bg, state="hidden")
                self._set(txt, state="hidden")
                continue
            col = YELLOW if kind == "cut" else ORANGE
            self._set(rect, state="normal", outline=col, width=max(2, int(3 * k)))
            tw, th, pad = self._width(label, px), px * 1.35, 6 * k
            cx = max(tw / 2 + pad + 2, min(W - tw / 2 - pad - 2, (x1 + x2) / 2))
            by = y1 - 6 * k                                       # низ плашки — чуть выше рамки
            if by - th - 2 * pad < 0:
                by = y2 + 6 * k + th + 2 * pad                    # сверху места нет — под рамкой
            c.coords(bg, cx - tw / 2 - pad, by - th - 2 * pad, cx + tw / 2 + pad, by)
            c.coords(txt, cx, by - pad - th / 2)
            self._set(bg, state="normal", outline=col)
            self._set(txt, state="normal", fill=col, text=label, font=(FONT_FACE, -px))
