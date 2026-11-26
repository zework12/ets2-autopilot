"""Уступить на перекрёстке: перед поворотом смотрим на машины, чей путь пересекает наш.

12.11 (Роттердам): с грунтовки поворачивал на дорогу, автобус по главной увидел только в 3 м
(в «ведущие» попадают лишь машины на нашем пути) — и въехал в него. Признак «уступи дорогу» в
карте почти не стоит (4 полосы на всю карту), поэтому как водитель: поворачиваем — смотрим по
сторонам. Каждую машину ведём по прямой с её скоростью и сравниваем, когда она и мы будем в
одной точке нашего пути. Пересекаемся по времени (с запасом) — встаём перед этой точкой.
"""

from __future__ import annotations

import math

import numpy as np

LOOK = 45.0             # насколько вперёд по пути ищем точку встречи, м
CAR_RANGE = 110.0       # дальше этого машины не смотрим, м
MARGIN_S = 2.0          # запас по времени с каждой стороны, с
HALF_US = 1.4           # полуширина нашего тягача с зеркалами, м
STOP_BEFORE = 7.0       # встаём за столько метров до точки встречи (нос кабины + запас)
MERGE_GAP = 2.0         # вливаясь в поток, въезжаем носом не позже чем за столько секунд до машины


ACC = 0.9              # с каким ускорением фура трогается/разгоняется, м/с²
V_TURN = 8.0           # быстрее этого в повороте не едем, м/с


def _time_to(s, v0: float):
    """Сколько секунд нам ехать s метров: разгон с ACC до V_TURN (если едем быстрее — с той же скоростью)."""
    s = np.asarray(s, dtype=float)
    v0 = max(v0, 0.0)
    delay = 1.0 if v0 < 0.5 else 0.0                 # тронуться
    if v0 >= V_TURN:
        return s / v0 + delay
    s_acc = (V_TURN ** 2 - v0 ** 2) / (2 * ACC)
    t_acc = (V_TURN - v0) / ACC
    t1 = (-v0 + np.sqrt(v0 * v0 + 2 * ACC * np.minimum(s, s_acc))) / ACC
    return delay + np.where(s <= s_acc, t1, t_acc + (s - s_acc) / V_TURN)


YIELD_MAX_DEC = 8.0     # нужно тормознее — фура физически не встанет, тормоз в пол лишь оставит нас на пути, м/с²


def _fork_is_junction(path, m) -> bool:
    """Развилка, из-за которой планировщик поставил turn_ahead, — настоящий перекрёсток/съезд?
    Ищем её как planner._walk: первая развилка, за которой курс меняется > 25°.
    14.11 01:04 (Британия, трасса): концы 542428 и начала 542474/542475 разошлись на 2–2.5 м,
    «мягкие» продолжения дали ряду 0 две полосы ОДНОЙ дороги, а 542474 плавно уходит на 29° за
    187 м. Это не поворот: машину в соседнем ряду сочли поперечной — тормоз в пол с 59 км/ч."""
    if m is None:
        return True
    for k in range(len(path.segs) - 1):
        nx = m.successors(path.segs[k])
        if len(nx) < 2:
            continue
        _, d = m.points(path.segs[k + 1], 4.0)
        a = math.atan2(d[-1][1], d[-1][0]) - math.atan2(d[0][1], d[0][0])
        if abs((a + math.pi) % (2 * math.pi) - math.pi) <= math.radians(25):
            continue
        # в префаб или на другую дорогу — перекрёсток; все продолжения — ряды той же дороги — нет
        return any(int(m.kind[n]) == 1 for n in nx) or len({int(m.owner[n]) for n in nx}) > 1
    return True        # не нашли развилку планировщика — осторожно, как раньше


def turning_at_junction(path, m) -> bool:
    """Поворачиваем на развилке в ближайшие LOOK м (или уже в повороте на перекрёстке)."""
    if path is None:
        return False
    if path.turn_ahead and path.turn_distance < LOOK and _fork_is_junction(path, m):
        return True
    # уже внутри перекрёстка (префаб) и путь заметно поворачивает
    if path.segs and m is not None and int(m.kind[path.segs[0]]) == 1 and len(path.xz) > 20:
        n = min(len(path.xz) - 1, int(np.searchsorted(path.s, 30.0)))
        d0 = path.xz[min(3, n)] - path.xz[0]
        d1 = path.xz[n] - path.xz[max(n - 3, 0)]
        a = math.atan2(d0[0] * d1[1] - d0[1] * d1[0], d0[0] * d1[0] + d0[1] * d1[1])
        return abs(a) > math.radians(30)
    return False


def conflict(cars, rels, path, ts, our_len: float):
    """Ближайшая точка нашего пути, где машина поперёк будет одновременно с нами.
    Вернёт (s_точки, id, сколько ей ехать до неё, с) или None."""
    if not cars or path is None or len(path.xz) < 3:
        return None
    n = int(np.searchsorted(path.s, LOOK))
    P = path.xz[: max(n, 3)]
    S = path.s[: len(P)]
    v = max(ts.speed, 0.0)
    t_in = _time_to(S, v)
    t_out = _time_to(S + our_len, v)
    lead_like = {r.id for r in (rels or ()) if r.s >= -2.0 and abs(r.e) < 2.6 and r.along > 0.6}
    best = None
    for c in cars:
        if c.id in lead_like:
            continue                       # едет по нашему пути впереди — это забота дистанции
        if math.hypot(c.x - ts.x, c.z - ts.z) > CAR_RANGE or c.speed < 1.0:
            continue                       # далеко или стоит (стоящую на пути ловит «машина впереди»)
        hx, hz = c.heading
        dx, dz = P[:, 0] - c.x, P[:, 1] - c.z
        a = dx * hx + dz * hz              # вдоль её курса до точки нашего пути
        lat = np.abs(dx * -hz + dz * hx)   # поперёк её курса
        hit = (lat < c.width * 0.5 + HALF_US + 0.6) & (a > -c.length * 0.5)
        if not hit.any():
            continue
        # её путь почти вдоль нашего в этом месте и она позади нас — догоняющая попутная, не поперечная
        for i in np.flatnonzero(hit):
            j = min(i + 1, len(P) - 1)
            td = P[j] - P[max(j - 1, 0)]
            tn = math.hypot(*td) or 1.0
            along = (td[0] * hx + td[1] * hz) / tn
            c_in = (a[i] - c.length * 0.5) / c.speed
            c_out = (a[i] + c.length * 0.5 + 2.0) / c.speed
            if along > 0.85 and c_in < 0:
                continue
            # вливаемся в её полосу (кольцо, примыкание): как водитель — ей хватит, если мы въедем
            # носом за MERGE_GAP с до неё; ждать, пока проедет хвост прицепа + 4 с, — это 12–13 с,
            # на оживлённом кольце стояли бесконечно (14.11 01:32, пропускал машины в 7 с)
            if along > 0.85:
                if c_in < t_in[i] + MERGE_GAP and c_out > t_in[i] - MARGIN_S:
                    if best is None or S[i] < best[0]:
                        best = (float(S[i]), c.id, max(float(c_in), 0.0))
                    break
                continue
            if c_in < t_out[i] + MARGIN_S and c_out > t_in[i] - MARGIN_S:
                if best is None or S[i] < best[0]:
                    best = (float(S[i]), c.id, max(float(c_in), 0.0))
                break
    return best
