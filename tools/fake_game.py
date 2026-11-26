"""Проверка всей цепочки без игры: «поддельная игра» пишет телеметрию в общую память, как
плагин, и ездит по модели из tools/sim.py по командам из той же памяти.

    python -m tools.fake_game            (≈70 с реального времени)
"""

from __future__ import annotations

import ctypes as C
import math
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autopilot.app import FULL, App  # noqa: E402
from autopilot.bridge import MAGIC, VERSION, ApControl, ApTelemetry  # noqa: E402
from autopilot.config import Config  # noqa: E402
from tools.sim import SimTruck, pick_start  # noqa: E402


class FakeGame:
    def __init__(self, app: App, truck: SimTruck):
        b = app.bridge
        self.tel: ApTelemetry = b.tel
        self.ctl: ApControl = b.ctl
        self.truck = truck
        self.driver_brake = 0.0
        self.stop = threading.Event()
        self.last_hb = 0
        self.last_hb_t = time.perf_counter()
        t = self.tel
        t.magic, t.version = MAGIC, VERSION
        t.wheel_count = 4
        for i, (x, z) in enumerate([(-1, -2.3), (1, -2.3), (-1, 1.6), (1, 1.6)]):
            t.wheel_pos[i][0], t.wheel_pos[i][2] = x, z
        t.wheel_steerable_mask = 0b11
        t.engine_on = 1
        self.blink_l = 0

    def set_job(self, city: str, company: str):
        t = self.tel
        t.dest_city = city.encode()
        t.dest_company = company.encode()
        t.job_active = 1
        t.job_seq += 1

    def run(self):
        dt = 1 / 60
        while not self.stop.is_set():
            c = self.ctl
            now = time.perf_counter()
            if c.heartbeat != self.last_hb:
                self.last_hb, self.last_hb_t = c.heartbeat, now
            alive = c.enabled and now - self.last_hb_t < 0.3 and c.magic == MAGIC
            u = c.steering if alive else 0.0
            thr = c.throttle if alive else 0.0
            brk = max(c.brake if alive else 0.0, self.driver_brake)
            if alive and c.want_lblinker in (0, 1):
                self.blink_l = c.want_lblinker
            self.truck.step(u, thr, brk, dt)
            s = self.truck.state()
            t = self.tel
            t.seq += 1
            t.frame += 1
            t.pos[0], t.pos[2] = s.x, s.z
            t.heading = (s.heading / (2 * math.pi)) % 1.0
            t.speed = s.speed
            t.ang_vel[1] = s.yaw_rate / (2 * math.pi)
            t.in_steer = self.truck.u_in
            t.eff_steer = self.truck.u_eff
            t.in_brake = brk
            t.in_throttle = t.eff_throttle = thr
            t.eff_brake = brk
            t.lblinker = self.blink_l
            t.device_active = 1
            t.control_alive = 1 if alive else 0
            t.seq += 1
            time.sleep(dt)


def main():
    import subprocess
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq eurotrucks2.exe"], capture_output=True, text=True).stdout
    if "eurotrucks2.exe" in out.lower():
        sys.exit("Игра запущена — fake_game пишет в ту же общую память и подменит игре заказ и команды. "
                 "Закрой игру.")
    cfg = Config.load()
    cfg.save = lambda: None      # не трогать настоящий config.json
    cfg.vision = False
    cfg.log = False
    cfg.pedals_analog = True     # поддельная игра честно показывает педали
    app = App(cfg)
    app.load()
    start = pick_start(app.map, app.router, "berlin")
    pts, dirs = app.map.points(start)
    truck = SimTruck(pts[5][0], pts[5][1], dirs[5][0], dirs[5][1])
    game = FakeGame(app, truck)
    threading.Thread(target=game.run, daemon=True).start()
    app.load = lambda: None
    threading.Thread(target=app.run, daemon=True).start()
    time.sleep(1.0)
    dest = [c for c in app.map.companies if c[0] == "leipzig"][0]
    game.set_job(dest[0], dest[1])
    time.sleep(1.0)
    print("маршрут:", app.status.route)
    ts = app.bridge.read()
    app.engage(FULL, ts)
    print("включил:", app.status.message)
    t0 = time.time()
    results = {}
    while time.time() - t0 < 70:
        time.sleep(5)
        s = app.status
        print(f"  {time.time() - t0:4.0f} с  режим {s.mode}, {s.speed_kmh:4.0f}→{s.target_kmh:3.0f} км/ч  {s.lane}  "
              f"{s.why}  | {s.message}")
        if time.time() - t0 > 55 and "brake" not in results:
            results["brake"] = True
            print("  водитель жмёт тормоз…")
            game.driver_brake = 0.6
    results["mode_end"] = app.status.mode
    results["msg"] = app.status.message
    results["km"] = truck.v
    app.stop.set()
    game.stop.set()
    time.sleep(0.3)
    print("итог:", results)
    ok = results["mode_end"] == "выкл" and "тормоз" in results["msg"]
    print("ПРОВЕРКА ПРОЙДЕНА" if ok else "ПРОВЕРКА НЕ ПРОЙДЕНА")


if __name__ == "__main__":
    main()
