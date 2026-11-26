"""Связь с плагином ets2ap.dll через общую память Windows (раскладка — plugin/shared.h)."""

from __future__ import annotations

import ctypes as C
import math
import mmap
import time
from dataclasses import dataclass

MAGIC = 0x50415445
VERSION = 2
MAX_WHEELS = 16

f3 = C.c_float * 3
d3 = C.c_double * 3


class ApTelemetry(C.Structure):
    _pack_ = 8
    _fields_ = [
        ("magic", C.c_uint32), ("version", C.c_uint32), ("seq", C.c_uint32), ("paused", C.c_uint32),
        ("frame", C.c_uint64), ("sim_time_us", C.c_uint64),
        ("game_minutes", C.c_uint32), ("local_scale", C.c_float),
        ("pos", d3), ("heading", C.c_float), ("pitch", C.c_float), ("roll", C.c_float),
        ("lin_vel", f3), ("ang_vel", f3), ("lin_acc", f3),
        ("speed", C.c_float), ("gear", C.c_int32), ("displayed_gear", C.c_int32),
        ("in_steer", C.c_float), ("in_throttle", C.c_float), ("in_brake", C.c_float), ("in_clutch", C.c_float),
        ("eff_steer", C.c_float), ("eff_throttle", C.c_float), ("eff_brake", C.c_float), ("eff_clutch", C.c_float),
        ("cruise", C.c_float), ("parking_brake", C.c_uint32), ("motor_brake", C.c_uint32), ("retarder", C.c_uint32),
        ("engine_on", C.c_uint32), ("electric_on", C.c_uint32),
        ("lblinker", C.c_uint32), ("rblinker", C.c_uint32),
        ("light_lblinker", C.c_uint32), ("light_rblinker", C.c_uint32), ("hazard", C.c_uint32),
        ("nav_distance", C.c_float), ("nav_time", C.c_float), ("nav_speed_limit", C.c_float),
        ("config_seq", C.c_uint32),
        ("cabin_pos", f3), ("head_pos", f3), ("hook_pos", f3),
        ("wheel_count", C.c_uint32), ("wheel_pos", f3 * MAX_WHEELS), ("wheel_radius", C.c_float * MAX_WHEELS),
        ("wheel_steerable_mask", C.c_uint32), ("_pad0", C.c_uint32),
        ("trailer_connected", C.c_uint32), ("trailer_wheel_count", C.c_uint32),
        ("trailer_pos", d3), ("trailer_heading", C.c_float), ("trailer_pitch", C.c_float), ("trailer_roll", C.c_float),
        ("trailer_hook", f3), ("trailer_wheel_pos", f3 * MAX_WHEELS),
        ("job_seq", C.c_uint32), ("job_active", C.c_uint32),
        ("dest_city", C.c_char * 32), ("dest_company", C.c_char * 32),
        ("trailer_length", C.c_float), ("events_sent", C.c_uint32),
        ("device_active", C.c_uint32), ("control_alive", C.c_uint32), ("control_heartbeat_seen", C.c_uint64),
        ("rest_stop_min", C.c_int32), ("activate_sent", C.c_uint32),
        ("wear_engine", C.c_float), ("wear_transmission", C.c_float), ("wear_cabin", C.c_float),
        ("wear_chassis", C.c_float), ("wear_wheels", C.c_float),
        ("trailer_wear_chassis", C.c_float), ("trailer_wear_body", C.c_float), ("trailer_wear_wheels", C.c_float),
        ("cargo_damage", C.c_float), ("quicksave_sent", C.c_uint32), ("quickload_sent", C.c_uint32),
    ]


class ApControl(C.Structure):
    _pack_ = 8
    _fields_ = [
        ("magic", C.c_uint32), ("version", C.c_uint32), ("heartbeat", C.c_uint64),
        ("enabled", C.c_uint32), ("steering", C.c_float), ("throttle", C.c_float), ("brake", C.c_float),
        ("want_lblinker", C.c_int32), ("want_rblinker", C.c_int32), ("want_drive", C.c_int32),
        ("want_parkbrake", C.c_int32), ("want_activate", C.c_uint32),
        # свет (0 — не трогать): фары 1 выкл / 2 габариты / 3 ближний; остальное 1 выкл / 2 вкл
        ("want_lights", C.c_uint32), ("want_highbeam", C.c_uint32), ("want_hazard", C.c_uint32),
        ("want_wipers", C.c_uint32),
        ("light_state", C.c_uint32),     # пишет плагин; бит 31 — новый плагин со светом
        ("want_quicksave", C.c_uint32), ("want_quickload", C.c_uint32),   # растут — нажать один раз
    ]


@dataclass
class TruckState:
    """Снимок телеметрии в удобном виде. Координаты мира игры: x — восток, z — юг, y — высота."""
    frame: int
    paused: bool
    x: float
    y: float
    z: float
    heading: float       # радианы, направление движения в плоскости x/z (см. heading_vec)
    pitch: float
    speed: float         # м/с
    accel: float         # продольное ускорение, м/с²
    yaw_rate: float      # рад/с
    steer_in: float
    steer_eff: float
    throttle_in: float
    brake_in: float
    cruise: float
    gear: int
    speed_limit: float   # м/с, 0 — неизвестно
    nav_distance: float
    lblinker: bool
    rblinker: bool
    parking_brake: bool
    engine_on: bool
    wheelbase: float
    front_axle: float    # продольная координата передней оси (в осях тягача, вперёд = −z)
    rear_axle: float
    trailer: bool
    trailer_x: float
    trailer_z: float
    trailer_heading: float
    trailer_length: float
    job_seq: int
    dest_city: str
    dest_company: str
    device_active: bool
    control_alive: bool
    throttle_eff: float = 0.0
    brake_eff: float = 0.0
    roll: float = 0.0                 # крен тягача, рад (+ на правый борт?)
    lat_acc: float = 0.0              # боковое ускорение, м/с²
    lat_vel: float = 0.0              # боковая скорость (вправо +), м/с — занос

    @property
    def heading_vec(self) -> tuple[float, float]:
        # В ETS2 при heading = 0 тягач смотрит на север (−z), heading растёт против часовой.
        return -math.sin(self.heading), -math.cos(self.heading)


def _heading_rad(turns: float) -> float:
    return turns * 2.0 * math.pi


class Bridge:
    def __init__(self):
        self._tel_mm = mmap.mmap(-1, C.sizeof(ApTelemetry), tagname="Local\\ETS2AP_Telemetry")
        self._ctl_mm = mmap.mmap(-1, C.sizeof(ApControl), tagname="Local\\ETS2AP_Control")
        self.tel = ApTelemetry.from_buffer(self._tel_mm)
        self.ctl = ApControl.from_buffer(self._ctl_mm)
        self.ctl.magic = MAGIC
        self.ctl.version = VERSION
        self.ctl.enabled = 0
        self.ctl.want_lblinker = -1
        self.ctl.want_rblinker = -1
        self.ctl.want_parkbrake = -1
        self.ctl.want_lights = self.ctl.want_highbeam = self.ctl.want_hazard = self.ctl.want_wipers = 0

    def game_connected(self) -> bool:
        return self.tel.magic == MAGIC and self.tel.version == VERSION

    def read(self, timeout: float = 0.05) -> TruckState | None:
        """Согласованный снимок (seqlock). None — игра не запущена или плагин не загружен."""
        if not self.game_connected():
            return None
        end = time.perf_counter() + timeout
        while True:
            s1 = self.tel.seq
            if s1 % 2 == 0:
                snap = ApTelemetry.from_buffer_copy(self._tel_mm)
                if self.tel.seq == s1:
                    return self._convert(snap)
            if time.perf_counter() > end:
                return self._convert(ApTelemetry.from_buffer_copy(self._tel_mm))
            time.sleep(0)

    @staticmethod
    def _convert(t: ApTelemetry) -> TruckState:
        zs = [t.wheel_pos[i][2] for i in range(min(t.wheel_count, MAX_WHEELS))]
        steer = [t.wheel_pos[i][2] for i in range(min(t.wheel_count, MAX_WHEELS))
                 if t.wheel_steerable_mask & (1 << i)]
        rigid = [t.wheel_pos[i][2] for i in range(min(t.wheel_count, MAX_WHEELS))
                 if not t.wheel_steerable_mask & (1 << i)]
        front = min(steer) if steer else (min(zs) if zs else -3.8)
        rear = (sum(rigid) / len(rigid)) if rigid else (max(zs) if zs else 0.0)
        return TruckState(
            frame=t.frame, paused=bool(t.paused),
            x=t.pos[0], y=t.pos[1], z=t.pos[2],
            heading=_heading_rad(t.heading), pitch=_heading_rad(t.pitch),
            speed=t.speed, accel=-t.lin_acc[2], yaw_rate=t.ang_vel[1] * 2 * math.pi,
            steer_in=t.in_steer, steer_eff=t.eff_steer, throttle_in=t.in_throttle, brake_in=t.in_brake,
            throttle_eff=t.eff_throttle, brake_eff=t.eff_brake,
            roll=_heading_rad(t.roll), lat_acc=float(t.lin_acc[0]), lat_vel=float(t.lin_vel[0]),
            cruise=t.cruise, gear=t.gear, speed_limit=t.nav_speed_limit, nav_distance=t.nav_distance,
            lblinker=bool(t.lblinker), rblinker=bool(t.rblinker), parking_brake=bool(t.parking_brake),
            engine_on=bool(t.engine_on),
            wheelbase=max(rear - front, 2.5), front_axle=front, rear_axle=rear,
            trailer=bool(t.trailer_connected), trailer_x=t.trailer_pos[0], trailer_z=t.trailer_pos[2],
            trailer_heading=_heading_rad(t.trailer_heading),
            trailer_length=float(t.trailer_length) if t.trailer_connected else 0.0,
            job_seq=t.job_seq,
            dest_city=t.dest_city.decode("ascii", "replace") if t.job_active else "",
            dest_company=t.dest_company.decode("ascii", "replace") if t.job_active else "",
            device_active=bool(t.device_active), control_alive=bool(t.control_alive),
        )

    def send(self, *, enabled: bool, steering: float = 0.0, throttle: float = 0.0, brake: float = 0.0,
             lblinker: int = -1, rblinker: int = -1, drive: bool = False, parkbrake: int = -1):
        c = self.ctl
        c.steering = max(-1.0, min(1.0, steering))
        c.throttle = max(0.0, min(1.0, throttle))
        c.brake = max(0.0, min(1.0, brake))
        c.want_lblinker = lblinker
        c.want_rblinker = rblinker
        c.want_drive = 1 if drive else 0
        c.want_parkbrake = parkbrake
        c.enabled = 1 if enabled else 0
        c.heartbeat = (c.heartbeat + 1) & 0xFFFFFFFFFFFFFFFF

    def activate(self):
        """Нажать в игре «действие» (Enter) один раз."""
        self.ctl.want_activate = (self.ctl.want_activate + 1) & 0xFFFFFFFF

    def quicksave(self):
        self.ctl.want_quicksave = (self.ctl.want_quicksave + 1) & 0xFFFFFFFF

    def quickload(self):
        self.ctl.want_quickload = (self.ctl.want_quickload + 1) & 0xFFFFFFFF

    def wear(self) -> dict:
        """Износ тягача и прицепа, % (новый плагин; у старого — нули)."""
        t = self.tel
        return {k: round(float(getattr(t, k)) * 100.0, 1) for k in
                ("wear_engine", "wear_transmission", "wear_cabin", "wear_chassis", "wear_wheels",
                 "trailer_wear_chassis", "trailer_wear_body", "trailer_wear_wheels", "cargo_damage")}

    def release(self):
        self.send(enabled=False)

    def close(self):
        try:
            self.release()
        finally:
            del self.tel, self.ctl
            for mm in (self._tel_mm, self._ctl_mm):
                try:
                    mm.close()
                except BufferError:   # на память ещё ссылаются (тесты) — закроется при выходе
                    pass
