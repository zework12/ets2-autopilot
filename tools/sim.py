"""Проверка автопилота без игры: модель тягача едет по настоящей карте.

Модель простая (кинематический «велосипед» с запаздыванием руля и инерцией скорости),
но этого достаточно, чтобы поймать ошибки в планировщике, маршрутах и знаках руля.

    python -m tools.sim --from berlin --to leipzig
    python -m tools.sim --free --km 5        # без маршрута, «прямо» на развилках
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autopilot.bridge import TruckState  # noqa: E402
from autopilot.control import Controller, Settings  # noqa: E402
from autopilot.map.lanemap import LaneMap  # noqa: E402
from autopilot.planner import LEFT, RIGHT, Planner  # noqa: E402
from autopilot.route import Router  # noqa: E402


class SimTruck:
    WB = 3.9
    REAR = 1.6          # задняя ось позади начала координат тягача
    LOCK = 0.55         # «настоящий» максимальный угол колёс (контроллер его не знает)
    INPUT_GAIN = 2.54   # игра усиливает наш руль (измерено check.bat 10.11) и упирает в ±1
    WHEEL_RATE = 1.2    # с какой скоростью колёса догоняют руль, доля хода в секунду
    MODE = "rate"       # как в игре (check.bat 10.11): команда = скорость поворота руля
    RATE = 0.8          # ход руля в секунду на единицу команды
    AUTOCENTER = 0.3    # на ходу руль сам возвращается к центру (1/с)

    def __init__(self, x, z, fx, fz, v=0.0):
        self.rx, self.rz = x - fx * self.REAR, z - fz * self.REAR
        self.h = math.atan2(-fx, -fz)
        self.v = v
        self.delta = 0.0
        self.u_eff = 0.0
        self.u_in = 0.0
        self.yaw = 0.0
        self.acc = 0.0
        self.frame = 0

    @property
    def f(self):
        return -math.sin(self.h), -math.cos(self.h)

    def step(self, u, throttle, brake, dt):
        if self.MODE == "rate":
            # как в игре 1.62: команда — скорость поворота руля, на ходу руль сам тянется к центру
            self.u_in = (1.0 if u > 1e-4 else -1.0 if u < -1e-4 else 0.0)
            self.u_eff += self.RATE * max(-1.0, min(1.0, u)) * dt
            self.u_eff -= self.AUTOCENTER * self.u_eff * min(self.v / 10.0, 1.0) * dt
            self.u_eff = max(-1.0, min(1.0, self.u_eff))
        else:
            self.u_in = max(-1.0, min(1.0, u * self.INPUT_GAIN))
            rate = self.WHEEL_RATE * (1.0 + self.v / 10.0)
            step = max(-rate * dt, min(rate * dt, self.u_in - self.u_eff))
            self.u_eff += step
        self.delta = self.u_eff * self.LOCK
        a = throttle * 1.1 - brake * 5.0 - 0.015 * self.v
        if self.v <= 0 and a < 0:
            a = 0.0
        self.acc = a
        self.v = max(0.0, self.v + a * dt)
        self.yaw = self.v * math.tan(self.delta) / self.WB
        self.h += self.yaw * dt
        fx, fz = self.f
        self.rx += fx * self.v * dt
        self.rz += fz * self.v * dt
        self.frame += 1

    def state(self, speed_limit=0.0) -> TruckState:
        fx, fz = self.f
        x, z = self.rx + fx * self.REAR, self.rz + fz * self.REAR
        return TruckState(
            frame=self.frame, paused=False, x=x, y=0.0, z=z, heading=self.h % (2 * math.pi), pitch=0.0,
            speed=self.v, accel=self.acc, yaw_rate=self.yaw, steer_in=self.u_in, steer_eff=self.u_eff,
            throttle_in=0.0, brake_in=0.0, cruise=0.0, gear=1, speed_limit=speed_limit, nav_distance=0.0,
            lblinker=False, rblinker=False, parking_brake=False, engine_on=True,
            wheelbase=self.WB, front_axle=self.REAR - self.WB, rear_axle=self.REAR,
            trailer=False, trailer_x=0.0, trailer_z=0.0, trailer_heading=0.0, trailer_length=0.0,
            job_seq=0, dest_city="", dest_company="", device_active=True, control_alive=True,
        )


def pick_start(m: LaneMap, router: Router, city: str):
    c = [x for x in m.companies if x[0] == city][0]
    cands = [int(i) for i in m.segs_near(c[3], c[4], 600) if m.kind[i] == 0 and m.length[i] > 60]
    # с сегмента должно быть куда ехать
    for s in cands:
        if router.find(s, set(), 1) is None and m.successors(s):
            seen, stack = {s}, [s]
            while stack and len(seen) < 3000:
                for j in m.successors(stack.pop()):
                    if j not in seen:
                        seen.add(j)
                        stack.append(j)
            if len(seen) >= 3000:
                return s
    raise SystemExit("не нашёл стартовую полосу")


def run(args):
    t0 = time.time()
    m = LaneMap()
    router = Router(m)
    print(f"карта загружена за {time.time() - t0:.1f} с")
    if args.motorway:
        cands = np.nonzero((m.kind == 0) & (m.nlanes >= 3) & (m.length > 150))[0]
        planner_tmp = Planner(m, router)
        start = next(int(s) for s in cands if planner_tmp._has_future(int(s), 8000))
    else:
        start = pick_start(m, router, args.start)
    pts, dirs = m.points(start)
    x, z = pts[5]
    fx, fz = dirs[5]
    truck = SimTruck(x, z, fx, fz, v=0.0)
    planner = Planner(m, router)
    if not args.free:
        dest = [c for c in m.companies if c[0] == args.to][0]
        route = router.to_company(start, dest[0], dest[1])
        if route is None:
            raise SystemExit("маршрут не найден")
        planner.set_route(route)
        print(f"маршрут: {len(route)} сегментов, {sum(m.length[route]) / 1000:.1f} км, "
              f"перестроений {sum(1 for a, b in zip(route, route[1:]) if b in m.neighbors(a))}")
    if args.true_rate:
        SimTruck.RATE = args.true_rate
    ctl = Controller(Settings(max_speed_kmh=args.speed, steer_mode=SimTruck.MODE, steer_rate=0.8,
                              steer_input_gain=SimTruck.INPUT_GAIN if args.gain is None else args.gain))

    dt = 1.0 / 30.0
    travelled = 0.0
    errs = []
    worst = (0.0, None)
    lost = 0
    lc_done = 0
    sim_t = 0.0
    last_print = 0.0
    while travelled < args.km * 1000 and sim_t < args.km * 1000 / 3.0 + 120:
        ts = truck.state(speed_limit=args.limit / 3.6 if args.limit else 0.0)
        fx, fz = ts.heading_vec
        intent = 0
        if args.free and args.lane_change_every and int(travelled) // args.lane_change_every != int(travelled - ts.speed * dt) // args.lane_change_every:
            first = LEFT if (lc_done % 2 == 0) else RIGHT
            if planner.request_lane_change(first) or planner.request_lane_change(-first):
                lc_done += 1
        path = planner.plan(ts.x, ts.z, fx, fz, ts.speed, intent)
        while planner.events:
            print(f"  [{travelled / 1000:5.2f} км] {planner.events.pop(0)}")
        if getattr(args, "keep_right", False) and path is not None and not path.lane_change:
            planner.keep_right_step(ts.speed, sim_t)
        if path is None:
            lost += 1
            if lost > 30:
                print(f"потерял дорогу на {travelled:.0f} м: x={ts.x:.1f} z={ts.z:.1f}")
                break
            truck.step(0.0, 0.0, 0.3, dt)
            sim_t += dt
            continue
        lost = 0
        cmd = ctl.update(ts, path, dt)
        truck.step(cmd.steering, cmd.throttle, cmd.brake, dt)
        d = truck.v * dt
        travelled += d
        planner.advance_lane_change(d, truck.v)
        sim_t += dt
        if not path.lane_change:
            e = abs(path.lateral_error)
            errs.append(e)
            if e > worst[0]:
                worst = (e, (round(ts.x), round(ts.z), round(ts.speed * 3.6), planner.seg))
        if path.end_of_road < 15 and truck.v < 0.3:
            rp = planner._route_pos(planner.seg)
            done = planner.route is not None and rp is not None and rp >= len(planner.route) - 3
            print("доехали до конца пути" if done or planner.route is None else
                  f"ОСТАНОВКА: сегмент {planner.seg} (в маршруте: {rp}, пройдено до {planner.route_i} из "
                  f"{len(planner.route)}), дальше {m.successors(planner.seg)}, путь {path.segs[:6]}")
            break
        if sim_t - last_print > 60:
            last_print = sim_t
            print(f"  t={sim_t:5.0f} с  пройдено {travelled / 1000:5.2f} км  v={truck.v * 3.6:4.0f} км/ч  "
                  f"цель {cmd.target_speed * 3.6:4.0f} ({cmd.debug['why']})  откл {abs(path.lateral_error):.2f} м  "
                  f"усиление руля {ctl.steer_gain:.2f}")
    errs = np.array(errs) if errs else np.zeros(1)
    print(f"\nитог: {travelled / 1000:.2f} км за {sim_t / 60:.1f} мин игрового времени, "
          f"средняя {travelled / max(sim_t, 1) * 3.6:.0f} км/ч")
    print(f"отклонение от полосы: среднее {errs.mean():.2f} м, 95% {np.percentile(errs, 95):.2f} м, "
          f"макс {worst[0]:.2f} м {worst[1]}")
    print(f"усиление руля по скоростям: {[round(g, 2) for g in ctl.gain_bands]} "
          f"(истинное {1 / SimTruck.LOCK:.2f}); перестроений {lc_done}")
    print(f"расчёт: {time.time() - t0:.0f} с")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="berlin")
    ap.add_argument("--to", default="leipzig")
    ap.add_argument("--free", action="store_true")
    ap.add_argument("--keep-right", action="store_true")
    ap.add_argument("--km", type=float, default=20)
    ap.add_argument("--speed", type=float, default=80)
    ap.add_argument("--limit", type=float, default=0)
    ap.add_argument("--lane-change-every", type=int, default=0)
    ap.add_argument("--motorway", action="store_true", help="старт на трассе с 3+ полосами")
    ap.add_argument("--gain", type=float, default=None, help="усиление руля, которое знает автопилот")
    ap.add_argument("--true-rate", type=float, default=None, help="настоящая скорость руля в модели (автопилот думает 0.8)")
    run(ap.parse_args())
