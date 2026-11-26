"""Отдых: устал — найти стоянку по пути, заехать на место, встать, поспать и ехать дальше.

Зоны отдыха — триггеры «hud_parking» в описаниях префабов (многоугольники, внутри которых
игра даёт спать). Тягач с прицепом не умеет сдавать назад, поэтому берём только стоянки
«насквозь»: вдоль обеих длинных сторон зоны идут проезды (дорожки префаба), а места —
наискосок между ними. Заезжаем с одного проезда на место, встаём целиком внутри зоны,
после сна выезжаем вперёд на второй проезд.

Состояния: None → route (едем к стоянке) → park (заезжаем) → parked (стоим, спим) →
exit (выезжаем на проезд) → None.
"""

from __future__ import annotations

import math
import time

import numpy as np


def inside(poly, x, z, margin=0.0) -> bool:
    """Точка внутри многоугольника (и не ближе margin к краю)."""
    n = len(poly)
    ins = False
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        if (z1 > z) != (z2 > z):
            xi = x1 + (z - z1) * (x2 - x1) / (z2 - z1)
            if x < xi:
                ins = not ins
    if not ins or margin <= 0:
        return ins
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        dx, dz = x2 - x1, z2 - z1
        L2 = dx * dx + dz * dz or 1.0
        t = max(0.0, min(1.0, ((x - x1) * dx + (z - z1) * dz) / L2))
        if math.hypot(x - (x1 + t * dx), z - (z1 + t * dz)) < margin:
            return False
    return True


def _hermite(p0, d0, p1, d1, k0=1.0, k1=1.0):
    D = float(np.hypot(*(p1 - p0)))
    u = np.linspace(0, 1, max(int(D), 6))[:, None]
    h00, h10, h01, h11 = 2 * u ** 3 - 3 * u ** 2 + 1, u ** 3 - 2 * u ** 2 + u, -2 * u ** 3 + 3 * u ** 2, u ** 3 - u ** 2
    return h00 * p0 + h10 * d0 * D * k0 + h01 * p1 + h11 * d1 * D * k1


class Zone:
    """Зона отдыха; usable — есть проезды вдоль обеих длинных сторон."""

    def __init__(self, uid, poly, lanemap=None):
        self.uid = uid
        self.poly = [tuple(p) for p in poly]
        a = np.array(self.poly)
        self.c = a.mean(0)
        self.usable = False
        self.edges = []          # [(a, b, segs рядом)] для двух длинных сторон
        # дорожки префаба, которые идут ВНУТРИ зоны (≥ 10 м): по ним можно просто заехать и встать —
        # спать игра даёт, когда тягач в зоне, ровно на место ставить не обязательно
        self.through = []
        if lanemap is not None and len(a) >= 3:
            for s in lanemap.segs_of_owner(uid):
                pts, _ = lanemap.points(int(s), 2.0)
                n_in = sum(1 for p in pts if inside(self.poly, float(p[0]), float(p[1]), margin=1.5))
                if n_in * 2.0 >= 10.0:
                    self.through.append(int(s))
        if len(a) != 4 or lanemap is None:
            return
        E = [(a[i], a[(i + 1) % 4]) for i in range(4)]
        L = [float(np.hypot(*(q - p))) for p, q in E]
        pair = (0, 2) if L[0] + L[2] >= L[1] + L[3] else (1, 3)
        segs = [int(s) for s in lanemap.segs_of_owner(uid)]
        for ei in pair:
            p, q = E[ei]
            d = q - p
            n = np.array([-d[1], d[0]]) / max(np.hypot(*d), 1e-9)
            near, covered = [], 0.0
            for s in segs:
                pts, _ = lanemap.points(s, 2.0)
                u = (pts - p) @ d / (d @ d)
                dist = np.abs((pts - p) @ n)
                ok = (u > -0.05) & (u < 1.05) & (dist < 3.5)
                if ok.sum() >= 3:
                    near.append(s)
                    covered += ok.sum() * 2.0
            self.edges.append((p, q, near))
            if covered < 0.5 * float(np.hypot(*d)):
                return
        # «место» — от одной длинной стороны к другой, параллельно коротким сторонам
        self.stall = E[pair[0] + 1][1] - E[pair[0] + 1][0]     # вектор короткой стороны
        self.stall_len = float(np.hypot(*self.stall))
        self.usable = self.stall_len > 14.0


class RestManager:
    def __init__(self, app):
        self.app = app
        self.state: str | None = None
        self.zone: Zone | None = None
        self.goals: set[int] = set()
        self.job_route = None
        self.msg = ""
        self.t_state = 0.0
        self.tries = 0
        self.no_zone_t = 0.0
        self._zones = None
        self.activate_t = 0.0
        self.bad: set = set()        # зоны, куда не получилось заехать

    @property
    def zones(self):
        if self._zones is None:
            self._zones = [(uid, poly) for uid, poly in getattr(self.app.map, "parking", [])]
        return self._zones

    def _set(self, state, msg):
        self.state, self.msg, self.t_state = state, msg, time.time()
        self.app._event(f"отдых: {msg}")
        self.app.show_banner(msg)

    def active(self) -> bool:
        return self.state is not None

    def _need_len(self, ts) -> float:
        return 7.5 + (ts.trailer_length + 3.0 if ts.trailer else 0.0)

    # ---------------- поиск стоянки
    def _find(self, seg, x, z, need):
        """Стоянка ПО МАРШРУТУ впереди (12.11: просил «по пути, а не ближайшую где»; ближайшая по
        прямой уводила с маршрута на грунтовку). Берём участки маршрута навигатора от нас вперёд,
        стоянки не дальше 250 м от них, по порядку вдоль маршрута — первая, куда можно заехать
        насквозь и крюк до неё не больше 3 км. Маршрута нет — как раньше, ближайшая."""
        m, router, pl = self.app.map, self.app.router, self.app.planner
        route = pl.route
        if route:
            i0 = pl._route_pos(seg)
            i0 = 0 if i0 is None else i0
            ahead = route[i0:]
            if len(ahead) > 3:
                # точки вдоль маршрута через ~40 м (участки трассы бывают по сотне метров и длиннее)
                pts_, acc_ = [], []
                run = 0.0
                for s_ in ahead:
                    Ls = float(m.length[s_])
                    p_, _ = m.points(int(s_), 40.0)
                    pts_.append(p_)
                    acc_.append(run + np.linspace(0.0, Ls, len(p_)))
                    run += Ls
                    if run > 90000.0:
                        break
                mids = np.concatenate(pts_)
                acc = np.concatenate(acc_)
                found = []
                for uid, poly in self.zones:
                    if uid in self.bad:
                        continue
                    c = np.mean(np.array(poly), 0)
                    d = np.hypot(mids[:, 0] - c[0], mids[:, 1] - c[1])
                    j = int(np.argmin(d))
                    if d[j] < 700.0 and 300.0 < acc[j] < 80000.0:
                        found.append((float(acc[j]), uid, poly))
                found.sort(key=lambda f: f[0])
                tried = 0
                t_find = time.time()
                for along, uid, poly in found:
                    zn = Zone(uid, poly, m)
                    stall_ok = zn.usable and zn.stall_len >= need + 2.0
                    zn.lot = None
                    if not stall_ok and not zn.through:
                        # площадка без дорожек: заезд и выезд по свободному месту (lot.py) - берём,
                        # только если нашлись оба пути (от ближайшей точки дороги и обратно)
                        from . import lot as LOT
                        if time.time() - t_find > 40.0:
                            break                              # долго ищем — хватит, поищем позже
                        ap = None
                        for cand in LOT.approaches(m, poly, 4):
                            # сначала дешёвое: доедем ли до этой полосы по дорогам (с коротким пределом)
                            if router.find(seg, {int(cand[0])}, max_nodes=25_000) is not None:
                                ap = cand
                                break
                        if ap is None:
                            continue
                        s_, i_, p_, d_, e_ = ap
                        trq = (p_[0] - d_[0] * 7.0, p_[1] - d_[1] * 7.0)
                        pin, _ = LOT.plan_in(poly, float(p_[0]), float(p_[1]), float(d_[0]), float(d_[1]), trq, 8.0)
                        if pin is None:
                            continue
                        q = pin[-1]
                        dq = (pin[-1] - pin[-3]) / max(float(np.hypot(*(pin[-1] - pin[-3]))), 1e-6)
                        pout, _ = LOT.plan_out(poly, float(q[0]), float(q[1]), float(dq[0]), float(dq[1]),
                                               LOT.lane_ahead(m, s_, i_, 70.0),
                                               (q[0] - dq[0] * 7.0, q[1] - dq[1] * 7.0), 8.0)
                        if pout is None:
                            continue
                        zn.lot = ap
                    tried += 1
                    if tried > 15:
                        break
                    zn.drive_in = not stall_ok and zn.lot is None
                    if zn.lot is not None:
                        goals = {int(zn.lot[0])}
                    elif zn.drive_in:
                        goals = set(zn.through)
                    else:
                        goals = {s for _, _, near in zn.edges for s in near}
                    r = router.find(seg, goals, max_nodes=60_000)
                    if r is None:
                        continue
                    km = sum(float(m.length[s]) for s in r)
                    if km - along > 1500.0:
                        continue                      # крюк больше 1.5 км карты — дальше по маршруту
                    self.app._event(f"отдых: стоянка по маршруту через {along / 1000:.1f} км по карте "
                                    f"(крюк {max(km - along, 0) / 1000:.1f} км)")
                    return (km, zn, goals, r)
                self.app._event(f"отдых: у маршрута стоянок {len(found)}, подходящей среди них пока нет")
                return None                           # с маршрута не уводим — поищем дальше
        # маршрута нет — ближайшая по прямой (как раньше)
        cands = sorted(self.zones, key=lambda zp: math.hypot(np.mean([p[0] for p in zp[1]]) - x,
                                                             np.mean([p[1] for p in zp[1]]) - z))
        best, tried = None, 0
        for uid, poly in cands:
            c = np.mean(np.array(poly), 0)
            if math.hypot(c[0] - x, c[1] - z) > 12000 or tried > 25:
                break
            if uid in self.bad:
                continue
            zn = Zone(uid, poly, m)
            if not zn.usable or zn.stall_len < need + 2.0:
                continue
            tried += 1
            goals = {s for _, _, near in zn.edges for s in near}
            route2 = router.find(seg, goals, max_nodes=200_000)
            if route2 is None:
                continue
            km = sum(float(m.length[s]) for s in route2)
            if best is None or km < best[0]:
                best = (km, zn, goals, route2)
        return best

    # ---------------- каждый такт (до планировщика)
    def update(self, ts, mode_full: bool):
        c = self.app.cfg
        pl = self.app.planner
        rest = self.app.bridge.tel.rest_stop_min
        if not c.rest_auto:
            if self.state in ("route", "park"):
                self._abort("отдых выключен в меню")
            return
        if self.state is None:
            # поиск — в отдельном потоке: на трассе такт управления нельзя держать секундами
            th = getattr(self, "_search", None)
            if th is not None:
                if th.is_alive():
                    return
                self._search = None
                found = getattr(self, "_found", None)
                if not mode_full:
                    return
                if found is None:
                    self.no_zone_t = time.time()
                    self.app._event("отдых: подходящей стоянки по маршруту нет, поищу через минуту")
                    return
                km, zn, goals, route = found
                if pl.seg not in route:
                    # пока искали, уехали с начала пути к стоянке — поискать заново через 10 с
                    self.no_zone_t = time.time() - 50
                    return
            elif (mode_full and rest < c.rest_threshold_min and pl.seg >= 0 and ts.speed > 3.0
                    and time.time() - self.no_zone_t > 60):
                import threading
                seg0, x0, z0, need0 = pl.seg, ts.x, ts.z, self._need_len(ts)
                self._found = None

                def work():
                    try:
                        self._found = self._find(seg0, x0, z0, need0)
                    except Exception as e:
                        self.app._event(f"отдых: ошибка поиска {e!r}")
                        self._found = None
                self._search = threading.Thread(target=work, daemon=True)
                self._search.start()
                return
            else:
                return
            if True:
                self.job_route = pl.route
                self.zone, self.goals = zn, goals
                pl.set_route(route)
                self.app.status.route = f"к стоянке: {km / 1000:.1f} км по карте"
                self._set("route", f"Устал — еду на стоянку ({km / 1000 * 19:.0f} км)")
            return
        if self.state == "route":
            # стоянка насквозь уже видна на пути впереди — целимся в место заранее, а не когда
            # въехали на её полосу (14.11: въезжал на 29 км/ч, со стороны «проехал мимо»)
            if getattr(self.zone, "drive_in", False):
                self._aim_inside()
            if pl.seg in self.goals and getattr(self.zone, "lot", None) is not None:
                self._set("lot_stop", "Подъезжаю к стоянке - встану у въезда")
                return
            if pl.seg in self.goals:
                if getattr(self.zone, "drive_in", False):
                    self._set("drive_in", "Заезжаю на стоянку — встану внутри")
                else:
                    self._start_park(ts)
            return
        if self.state == "lot_stop":
            # встать на дороге у ближайшей к площадке точки
            ap = self.zone.lot
            path = self.app._prev_path
            if path is not None and len(path.xz) > 3:
                d = np.hypot(path.xz[:, 0] - ap[2][0], path.xz[:, 1] - ap[2][1])
                j = int(np.argmin(d))
                if d[j] < 6.0:
                    ctl = self.app.ctl
                    tgt = float(path.s[j]) + 3.0
                    if ctl.stop_distance is None or tgt < ctl.stop_distance:
                        ctl.stop_distance, ctl.stop_why = tgt, "встаю у въезда на стоянку"
            if abs(ts.speed) < 0.3 and math.hypot(ts.x - ap[2][0], ts.z - ap[2][1]) < 10.0:
                self._lot_plan(ts, "in")
            elif time.time() - self.t_state > 120:
                self._abort("не доехал до въезда на стоянку", bad=True)
            return
        if self.state == "lot_plan":
            return                                      # путь ищется в потоке
        if self.state == "lot_in":
            if pl.fixed_xz is not None and abs(ts.speed) < 0.3 and inside(self.zone.poly, ts.x, ts.z, margin=1.0):
                pl.fixed_xz = None
                self._set("parked", "Встал на стоянке")
            elif time.time() - self.t_state > 120:
                self._abort("не заехал на площадку за 2 минуты", bad=True)
            return
        if self.state == "lot_out":
            if (pl.fixed_xz is not None and self._fixed_progress(ts) > getattr(self, "_lot_out_len", 0) + 6
                    and pl.seg >= 0):
                pl.fixed_xz = None
                self.state, self.zone = None, None
                self.tries = 0
                pl.set_route(None)
                self.app.job_seq = -1
                self.app._event("отдых: выехал со стоянки, еду дальше по маршруту")
            return
        if self.state == "drive_in":
            zn = self.zone
            self._aim_inside()
            if abs(ts.speed) < 0.3 and inside(zn.poly, ts.x, ts.z, margin=1.0):
                self._set("parked", "Встал на стоянке")
                return
            if time.time() - self.t_state > 120:
                self._abort("не смог встать в зоне стоянки за 2 минуты", bad=True)
            return
        if self.state == "park":
            if self._parked_inside(ts) and abs(ts.speed) < 0.3:
                self._set("parked", "Встал на стоянку")
                return
            if pl.fixed_xz is not None:
                s_now = self._fixed_progress(ts)
                if s_now > pl.fixed_stop_s + 6.0:
                    self._abort("проехал место", bad=True)
            if time.time() - self.t_state > 90:
                self._abort("не смог встать на место за 1.5 минуты", bad=True)
            return
        if self.state == "parked":
            if c.rest_sleep and time.time() - self.activate_t > 5.0 and ts.parking_brake and self.tries < 3:
                self.activate_t = time.time()
                self.tries += 1
                self.app.press_action()
                self.app._event("отдых: жму «действие» — ложусь спать")
            if rest > c.rest_threshold_min + 120:
                if getattr(self.zone, "lot", None) is not None:
                    self._lot_plan(ts, "out")
                elif getattr(self.zone, "drive_in", False):
                    self.state, self.zone = None, None
                    self.tries = 0
                    pl.fixed_xz = None
                    pl.set_route(None)
                    self.app.job_seq = -1                # путь к заказу — заново от стоянки
                    self.app._event("отдых: выспался — еду дальше по маршруту")
                    self.app.show_banner("Выспался — еду дальше")
                else:
                    self._start_exit(ts)
            return
        if self.state == "exit":
            if pl.fixed_xz is not None and self._fixed_progress(ts) > len(pl.fixed_xz) - 30:
                pl.fixed_xz = None
            if pl.fixed_xz is None and pl.seg >= 0:
                self.state, self.zone = None, None
                self.tries = 0
                pl.set_route(None)
                self.app.job_seq = -1                    # пересчитать путь к заказу
                self.app._event("отдых: вернулся на проезд, продолжаю заказ")
            return

    def _abort(self, why, bad=False):
        pl = self.app.planner
        pl.fixed_xz = None
        pl.set_route(self.job_route)
        if bad and self.zone is not None:
            self.bad.add(self.zone.uid)
        self.state, self.zone = None, None
        self.no_zone_t = time.time()
        self.app._event(f"отдых: отменил — {why}")
        self.app.show_banner(f"Отдых отменён: {why}", warn=True)

    def _fixed_progress(self, ts) -> float:
        xz = self.app.planner.fixed_xz
        i = int(np.argmin(np.hypot(xz[:, 0] - ts.x, xz[:, 1] - ts.z)))
        return float(np.sum(np.hypot(*np.diff(xz[: i + 1], axis=0).T))) if i else 0.0

    # ---------------- заезд на место
    def _start_park(self, ts):
        zn = self.zone
        pos = np.array([ts.x, ts.z])
        fwd = np.array(ts.heading_vec)
        # сторона зоны, вдоль которой едем сейчас
        (a, b, _), (a2, b2, _) = zn.edges
        def dist_edge(p, q):
            d = q - p
            return abs(float((pos - p) @ np.array([-d[1], d[0]]) / max(np.hypot(*d), 1e-9)))
        if dist_edge(a2, b2) < dist_edge(a, b):
            a, b, a2, b2 = a2, b2, a, b
        edge = b - a
        if edge @ fwd < 0:                    # ориентируем край по ходу
            a, b = b, a
            edge = -edge
        e_len = float(np.hypot(*edge))
        e_dir = edge / e_len
        # направление «места»: от нашего края к другому
        other_mid = (a2 + b2) / 2
        stall = zn.stall if (other_mid - a) @ zn.stall > 0 else -zn.stall
        s_dir = stall / zn.stall_len
        if s_dir @ e_dir < -0.2:
            self._abort("места на этой стоянке против хода", bad=True)
            return
        # где по краю начать: впереди минимум на 16 м (место для поворота), с запасом от углов
        t_now = float((pos - a) @ e_dir)
        t_start = max(t_now + 16.0, 0.15 * e_len)
        if t_start > 0.85 * e_len:
            self._abort("проехал стоянку", bad=True)
            return
        start = a + e_dir * t_start + s_dir * 1.5        # чуть внутри зоны
        stop = a + e_dir * t_start + stall - s_dir * 2.0  # кабина у дальнего края
        curve = _hermite(pos, fwd, start, s_dir, 1.0, 0.8)
        n = max(int(np.hypot(*(stop - start))), 2)
        line = start + (stop - start) * np.linspace(0, 1, n)[:, None]
        tail = stop + s_dir * np.linspace(1, 20, 20)[:, None]
        xz = np.concatenate([curve, line[1:], tail])
        s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xz, axis=0).T))])
        pl = self.app.planner
        pl.fixed_xz, pl.fixed_stop_s = xz, float(s[len(curve) + n - 2])
        self.stall_dir = s_dir
        self._set("park", "Заезжаю на место")

    def _start_exit(self, ts):
        """Выезд вперёд на второй проезд."""
        zn = self.zone
        pos = np.array([ts.x, ts.z])
        fwd = np.array(ts.heading_vec)
        m = self.app.map
        best = None
        for _, _, near in zn.edges:
            for s in near:
                pts, dirs = m.points(s, 1.0)
                rel = pts - pos
                ahead = rel @ fwd
                for i in range(len(pts)):
                    if ahead[i] < 8.0 or dirs[i] @ fwd < 0.2:
                        continue
                    d = float(np.hypot(*rel[i]))
                    if 12.0 < d < 40.0 and (best is None or d < best[0]):
                        best = (d, s, i)
        pl = self.app.planner
        if best is None:
            self._set("exit", "Выспался — выезжай со стоянки сам")
            pl.fixed_xz = None
            return
        _, s, i = best
        pts, dirs = m.points(s, 1.0)
        tail = [pts[i:]]
        cur = s
        total = len(pts) - i
        while total < 60:
            su = m.successors(cur)
            if not su:
                break
            cur = su[0]
            p2, _ = m.points(cur, 1.0)
            tail.append(p2[1:])
            total += len(p2)
        curve = _hermite(pos, fwd, pts[i], dirs[i], 1.0, 1.0)
        xz = np.concatenate([curve] + tail)
        pl.fixed_xz, pl.fixed_stop_s = xz, 1e9
        pl.set_route(None)
        self._set("exit", "Выспался — выезжаю")

    def _aim_inside(self):
        """Точка остановки внутри зоны стоянки по пути впереди (если зона на пути есть)."""
        path = self.app._prev_path
        zn = self.zone
        if path is None or len(path.xz) <= 3 or zn is None:
            return
        n = min(len(path.xz), int(np.searchsorted(path.s, 250.0)) + 1)
        ins = np.array([inside(zn.poly, float(p[0]), float(p[1]), margin=2.0) for p in path.xz[:n:2]])
        idx = np.flatnonzero(ins) * 2
        if not len(idx):
            return
        # встать так, чтобы кабина была глубоко внутри: у дальнего края минус 4 м
        j = int(idx[-1]) if idx[-1] - idx[0] < 60 else int(idx[0]) + 25
        j = min(j, len(path.s) - 1)
        tgt = max(float(path.s[j]) - 4.0, 0.0)
        ctl = self.app.ctl
        if ctl.stop_distance is None or tgt + 3.0 < ctl.stop_distance:
            ctl.stop_distance, ctl.stop_why = tgt + 3.0, "встаю на стоянке"

    def _lot_plan(self, ts, kind: str):
        """Путь на площадку (in) или с неё на дорогу (out) - в потоке; потом едем по нему."""
        import threading
        from . import lot as LOT
        pl, tel = self.app.planner, self.app.bridge.tel
        zn = self.zone
        x, z = ts.x, ts.z
        fx, fz = ts.heading_vec
        trq = (tel.trailer_pos[0], tel.trailer_pos[2]) if ts.trailer else None
        L = ts.trailer_length if ts.trailer else 0.0
        self._set("lot_plan", "Ищу путь на площадку" if kind == "in" else "Ищу выезд на дорогу")

        def work():
            try:
                if kind == "in":
                    path, info = LOT.plan_in(zn.poly, x, z, fx, fz, trq, L)
                else:
                    s_, i_, _p, _d, _e = zn.lot
                    path, info = LOT.plan_out(zn.poly, x, z, fx, fz, LOT.lane_ahead(self.app.map, s_, i_, 70.0),
                                              trq, L)
                if path is None:
                    if kind == "in":
                        self._abort(info, bad=True)
                    else:
                        self._set("exit", f"Выспался, но {info} - выезжай со стоянки сам")
                    return
                full = path
                if kind == "in":
                    d = full[-1] - full[-2]
                    d = d / max(float(np.hypot(*d)), 1e-6)
                    full = np.concatenate([path, path[-1] + d * np.arange(1, 10)[:, None]])
                s_all = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(full, axis=0).T))])
                pl.fixed_xz = full
                pl.fixed_stop_s = float(s_all[len(path) - 1]) if kind == "in" else 1e9
                pl.fixed_anchor = pl.seg
                self._lot_out_len = len(path)
                if kind == "out":
                    pl.set_route(None)
                self._set("lot_in" if kind == "in" else "lot_out",
                          f"Заезжаю на площадку ({info})" if kind == "in" else f"Выезжаю на дорогу ({info})")
            except Exception as e:
                self._abort(f"ошибка пути: {e!r}")
        threading.Thread(target=work, daemon=True).start()

    def _parked_inside(self, ts) -> bool:
        zn = self.zone
        tel = self.app.bridge.tel
        cab_in = inside(zn.poly, ts.x, ts.z, margin=0.8)
        tr_in = inside(zn.poly, tel.trailer_pos[0], tel.trailer_pos[2], margin=0.8) if ts.trailer else True
        return cab_in and tr_in

    def want_parkbrake(self) -> int:
        return 1 if self.state == "parked" else -1

    def status_line(self) -> str:
        if self.state is None:
            rest = self.app.bridge.tel.rest_stop_min
            if rest < 0:
                return f"отдых просрочен на {-rest // 60} ч {-rest % 60:02d} мин"
            return f"до отдыха {rest // 60} ч {rest % 60:02d} мин"
        return self.msg
