"""Встать на обочину: перестроиться в правый ряд, найти прямой участок без развилок, где справа
нет других полос, плавно уйти вправо, встать, поставить ручник, включить аварийку, выключиться.
После включения с того же места — подождать, пока слева сзади свободно, и плавно вернуться в полосу.

Нужно, чтобы программу можно было перезапускать не посреди дороги (12.11: «очень много перезагрузок»).
Команда — data/cmd.txt «pullover». Место остановки помнится в data/pullover.json.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np

from .paths import DATA as _DATA
STATE_FILE = _DATA / "pullover.json"
LOOK = 150.0                # столько метров впереди должно быть прямо и без развилок
STRAIGHT_K = 1.0 / 180.0    # «почти прямо» — радиус больше 180 м (по кривизне, сглаженной на ~20 м)
SHIFT_HIGHWAY = 2.3         # на трассе (знак 80+) — на обочину
SHIFT_ROAD = 1.2            # на обычной дороге — к краю, наполовину на обочину
SHIFT_ALONG = 70.0          # за столько метров уходим вправо
MERGE_ALONG = 60.0          # за столько метров возвращаемся в полосу
VK_HAZARD = 0x46            # F — аварийка (controls.sii: flasher4way)


class Pullover:
    def __init__(self, app):
        self.app = app
        self.state = None           # None | lane | search | pull | stop | parked | wait_merge | merge
        self.t_state = 0.0
        self.shift = 0.0
        self.travel = 0.0
        self.stop_at = 0.0
        self.msg = ""

    # ---------------- команды
    def start(self):
        if self.state in ("lane", "search", "pull", "stop"):
            return
        self._set("lane", "встаю на обочину: сначала в правый ряд")

    def cancel(self, why: str):
        if self.state is not None:
            self.app._event(f"обочина: отменил — {why}")
        self.state = None
        if self.app.planner is not None:
            self.app.planner.lat_bias = 0.0

    def active(self) -> bool:
        return self.state is not None

    def want_parkbrake(self) -> bool:
        return self.state == "parked"

    def blinker(self) -> int:
        """−1 левый, +1 правый, 0 — не трогать."""
        if self.state in ("search", "pull", "stop"):
            return 1
        if self.state in ("wait_merge", "merge"):
            return -1
        return 0

    def _set(self, st, msg):
        self.state, self.t_state, self.msg = st, time.time(), msg
        self.app._event(f"обочина: {msg}")
        self.app.status.route = msg

    # ---------------- включили автопилот: стоим там, где сами встали? — сначала вернуться в полосу
    def on_engage(self, ts):
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if math.hypot(ts.x - d.get("x", 1e9), ts.z - d.get("z", 1e9)) > 12.0:
            STATE_FILE.unlink(missing_ok=True)
            return
        self.shift = float(d.get("shift", 0.0))
        self.app.planner.lat_bias = self.shift
        self.travel = 0.0
        self._set("wait_merge", "стою на обочине — жду, пока слева сзади свободно")

    # ---------------- каждый такт (после светофоров и «уступаю», до планировщика)
    def update(self, ts, dt: float, st):
        app, pl = self.app, self.app.planner
        if self.state is None or pl is None:
            return
        if app.mode != "полный" and self.state not in ("parked",):
            if self.state in ("lane", "search", "pull", "stop", "merge", "wait_merge"):
                self.cancel("автопилот выключен")
            return
        path = app._prev_path
        self.travel += max(ts.speed, 0.0) * dt
        if self.state == "lane":
            if pl.seg < 0:
                return
            right = app.map.neighbors(pl.seg)[1] if app.map.kind[pl.seg] == 0 else -1
            if right >= 0:
                if not pl.lc_dir:
                    pl.request_lane_change(1)
                return
            if not pl.lc_dir:
                self._set("search", "в правом ряду — ищу прямой участок с обочиной")
            return
        if self.state == "search":
            ok, why = self._spot_ok(ts, path)
            if time.time() - self.t_state > 600:
                self.cancel("за 10 минут подходящего места не нашёл")
                return
            if not ok:
                st.lead = (st.lead + " · " if st.lead else "") + f"ищу обочину ({why})"
                return
            hw = ts.speed_limit * 3.6 >= 79.0 or ts.speed * 3.6 > 75.0
            self.shift = SHIFT_HIGHWAY if hw else SHIFT_ROAD
            v = max(ts.speed, 0.0)
            self.travel = 0.0
            self.stop_at = max(SHIFT_ALONG + 25.0, v * v / (2 * 1.0) + 30.0)
            self._set("pull", f"ухожу вправо на {self.shift:.1f} м, встану через {self.stop_at:.0f} м")
            return
        if self.state in ("pull", "stop"):
            pl.lat_bias = self.shift * min(1.0, self.travel / SHIFT_ALONG)
            d = max(self.stop_at - self.travel, 0.0)
            if app.ctl.stop_distance is None or d < app.ctl.stop_distance:
                app.ctl.stop_distance = d
                app.ctl.stop_why = "встаю на обочину"
            if self.state == "pull" and self.travel > SHIFT_ALONG:
                self.state = "stop"
            if self.state == "stop" and abs(ts.speed) < 0.3 and d < 25.0:
                self._set("parked", "стою — ставлю ручник")
            return
        if self.state == "parked":
            if ts.parking_brake and time.time() - self.t_state > 1.0:
                try:
                    STATE_FILE.write_text(json.dumps({"x": ts.x, "z": ts.z, "shift": self.shift,
                                                      "t": time.time()}), encoding="utf-8")
                except OSError:
                    pass
                if not getattr(app.bridge.tel, "hazard", 0):
                    from .yard import tap_key
                    tap_key(VK_HAZARD)
                self.state = None
                app.disengage("встал на обочине, ручник — можно перезапускать")
                app.show_banner("Встал на обочине — можно перезапускать")
            return
        if self.state == "wait_merge":
            # держим на месте, пока слева сзади едут
            app.ctl.stop_distance = 0.0
            app.ctl.stop_why = "жду, пока слева свободно"
            if self._left_free(ts):
                if getattr(app.bridge.tel, "hazard", 0):
                    from .yard import tap_key
                    tap_key(VK_HAZARD)
                self.travel = 0.0
                self._set("merge", "слева свободно — возвращаюсь в полосу")
            return
        if self.state == "merge":
            pl.lat_bias = self.shift * max(0.0, 1.0 - self.travel / MERGE_ALONG)
            if self.travel >= MERGE_ALONG:
                pl.lat_bias = 0.0
                STATE_FILE.unlink(missing_ok=True)
                self.state = None
                app._event("обочина: вернулся в полосу, еду дальше")
                app.status.route = ""
            return

    # ---------------- проверки
    def _spot_ok(self, ts, path):
        app, pl = self.app, self.app.planner
        if path is None or pl.seg < 0 or app.map.kind[pl.seg] != 0:
            return False, "не на обычной дороге"
        if app.yard is not None and app.yard.state:
            return False, "у склада"
        n = int(np.searchsorted(path.s, LOOK))
        if n < 20:
            return False, "путь короткий"
        k = np.abs(path.curvature[:n])
        if len(k) > 21:
            k = np.convolve(np.pad(k, 10, mode="edge"), np.ones(21) / 21, mode="valid")
        if float(np.max(k)) > STRAIGHT_K:
            return False, "впереди поворот"
        if path.turn_ahead and path.turn_distance < LOOK + 50:
            return False, "впереди развилка"
        if path.end_of_road < LOOK + 50:
            return False, "конец пути близко"
        # развилки и съезды впереди: у любого куска пути больше одного продолжения
        for sg in path.segs[:8]:
            if len(app.map.successors(int(sg))) > 1:
                return False, "впереди съезд"
        try:
            _rl, rr = pl._side_room(path.xz[:n], set(int(q) for q in path.segs), upto=LOOK)
        except Exception:
            return False, "не смог проверить место справа"
        if float(np.max(rr)) > 0.51:
            return False, "справа другая полоса"
        if app.ctl.stop_distance is not None:
            return False, "впереди светофор/шлагбаум"
        return True, ""

    def _left_free(self, ts) -> bool:
        if time.time() - self.t_state < 2.0:
            return False
        busy = (getattr(self.app.status, "side_busy", None) or {}).get("left")
        if busy:
            return False
        for r in self.app._rels or ():
            # слева (наша полоса — левее нас на shift) сзади или рядом, едет к нам
            if -120.0 < r.s < 15.0 and -self.shift - 3.0 < r.e < 1.0 and r.v_long > 3.0:
                t_reach = max(-r.s, 0.0) / max(r.v_long, 0.1)
                if t_reach < 8.0 or r.s > -10.0:
                    return False
        return True
