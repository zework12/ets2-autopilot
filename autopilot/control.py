"""Руль и педали.

Руль — «преследование точки» (pure pursuit) от задней оси тягача с упреждением, растущим со
скоростью, плюс обратная связь по фактической скорости поворота. Как ход руля в игре
переводится в угол колёс — заранее неизвестно (зависит от тягача и настроек), поэтому
коэффициент подстраивается на ходу по телеметрии.

Скорость — желаемая скорость по ограничениям (знак, выставленный круиз, повороты впереди,
конец маршрута, машина впереди) и плавный регулятор газ/тормоз.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

from .bridge import TruckState
from .planner import Path


@dataclass
class Settings:
    max_speed_kmh: float = 80.0       # потолок, который задаёт водитель
    overspeed_kmh: float = 0.0        # насколько можно превышать знак
    lat_accel: float = 1.5            # допустимое боковое ускорение в повороте, м/с²
    decel: float = 1.3                # плановое замедление, м/с²
    time_gap: float = 2.2             # дистанция до машины впереди, с
    min_gap: float = 8.0              # дистанция на стоянке, м
    steer_lock_rad: float = 0.62      # начальная оценка максимального угла колёс
    # Как игра понимает наш руль (меряет check.bat):
    #  "rate"     — как клавиши A/D: значение = скорость поворота колёс (так в 1.62);
    #  "position" — как ось руля: значение × steer_input_gain = положение руля.
    steer_mode: str = "rate"
    steer_rate: float = 0.8           # ход руля в секунду на единицу команды (стоя на месте)
    steer_input_gain: float = 1.0
    fast_straights: bool = True       # на трассе разгоняться выше знака, где впереди прямо
    fast_max_kmh: float = 110.0       # до скольки разгоняться на прямых
    roll_acc_limit: float = 3.0       # боковое ускорение, после которого фуру кренит опасно, м/с²


@dataclass
class Command:
    steering: float = 0.0             # что отправить в игру (+ влево)
    steer_game: float = 0.0           # какой руль ожидаем увидеть в игре (truck.input.steering)
    throttle: float = 0.0
    brake: float = 0.0
    target_speed: float = 0.0
    debug: dict | None = None


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


class Controller:
    def __init__(self, settings: Settings | None = None):
        self.cfg = settings or Settings()
        # ход руля игры на радиан угла колёс; в игре он зависит от скорости,
        # поэтому подстраивается отдельно для полос скорости (0, 30, 60, 90+ км/ч)
        self.gain_bands = [1.0 / self.cfg.steer_lock_rad] * 4
        self.prev_u = 0.0
        self.steer_i = 0.0
        self.steer_ff = 0.0
        self.speed_i = 0.0
        self.prev_target = 0.0
        self.u_lp = 0.0                # сглаженная цель руля
        self.cmd_lp = 0.0              # сглаженная команда игре
        self.lead_distance: float | None = None
        self.lead_cutin = False           # машина только влезает в нашу полосу
        self.lead_speed: float | None = None

    BAND_KMH = (0.0, 30.0, 60.0, 90.0)

    def _band_gain(self, v: float) -> float:
        kmh = v * 3.6
        b = self.BAND_KMH
        if kmh <= b[0]:
            return self.gain_bands[0]
        for i in range(len(b) - 1):
            if kmh < b[i + 1]:
                w = (kmh - b[i]) / (b[i + 1] - b[i])
                return self.gain_bands[i] * (1 - w) + self.gain_bands[i + 1] * w
        return self.gain_bands[-1]

    def _adapt(self, v: float, g: float, rate: float):
        kmh = v * 3.6
        i = min(range(4), key=lambda j: abs(self.BAND_KMH[j] - kmh))
        self.gain_bands[i] += (g - self.gain_bands[i]) * rate
        # соседние полосы подтягиваются слабее, чтобы не стартовать с нуля
        for j in (i - 1, i + 1):
            if 0 <= j < 4:
                self.gain_bands[j] += (g - self.gain_bands[j]) * rate * 0.25

    @property
    def steer_gain(self) -> float:
        return self.gain_bands[1]

    def reset(self, ts: TruckState | None = None):
        self.prev_u = ts.steer_eff if ts else 0.0
        # цель скорости стартует с текущей скорости, иначе при включении на ходу — торможение в ноль
        self.prev_target = max(ts.speed, 0.0) if ts else 0.0
        self.steer_i = 0.0
        self.steer_ff = 0.0
        self.speed_i = 0.0
        self.u_lp = self.prev_u
        self.cmd_lp = 0.0

    # ---------------- руль
    def _steer(self, ts: TruckState, path: Path, dt: float) -> tuple[float, dict]:
        v = max(ts.speed, 0.0)
        fx, fz = ts.heading_vec
        # задняя ось в мире (в осях тягача «вперёд» — это −z)
        rx = ts.x - fx * ts.rear_axle
        rz = ts.z - fz * ts.rear_axle
        wb = ts.wheelbase

        xz = path.xz
        # прицеп срезает повороты — сдвигаем путь тягача наружу на часть «заноса» прицепа
        if ts.trailer and ts.trailer_length > 1.0:
            k = path.curvature
            shift = np.clip(0.35 * ts.trailer_length ** 2 * k / 2.0, -1.4, 1.4)
            # наружу (+ — влево) — не дальше, чем есть место до встречки (островки на развилках)
            rl, rr = getattr(path, "room_l", None), getattr(path, "room_r", None)
            if rl is not None and rr is not None and len(rl) == len(shift):
                shift = np.clip(shift, -rr, rl)
            d = np.gradient(xz, axis=0)
            d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
            # кривизна + = вправо, наружу — влево, то есть против правой нормали
            xz = xz - np.stack([-d[:, 1], d[:, 0]], axis=1) * shift[:, None]

        ld = _clamp(0.85 * v + 3.0 + wb * 0.35, 5.5, 38.0)
        # далеко от своей полосы (после аварии, ручного съезда): точку цели — дальше, чтобы
        # возвращаться под пологим углом (≈20°), а не выкручивать руль до упора и пролетать полосу
        e_lat = abs(path.lateral_error) if not path.lane_change else 0.0
        if e_lat > 1.0:
            ld = max(ld, min(2.8 * e_lat + 6.0, 45.0))
        dist = np.hypot(xz[:, 0] - rx, xz[:, 1] - rz)
        idx = np.nonzero(dist >= ld)[0]
        i = int(idx[0]) if len(idx) else len(xz) - 1
        tx, tz = xz[i]
        ld_real = max(float(dist[i]), 1.0)
        # угол на цель, + вправо
        cross = fx * (tz - rz) - fz * (tx - rx)
        dot = fx * (tx - rx) + fz * (tz - rz)
        alpha = math.atan2(cross, dot)
        kappa_right = 2.0 * math.sin(alpha) / ld_real
        kappa_left = -kappa_right
        # упреждение на скорости: руль игры там поворачивается медленно, и одна обратная связь по
        # точке цели запаздывает — фуру раскачивает. Добавляем руль «на изгиб дороги впереди»
        # (кривизна пути через ~FF_T секунд), а обратную связь ослабляем
        ff_w = float(getattr(self, "ff_weight", 0.0))   # на модели упреждение хуже — выключено, разбираюсь
        if v > 20.0 and ff_w > 0 and len(path.curvature) > 5:
            t_ff = float(getattr(self, "ff_time", 0.9))
            a0, a1 = v * t_ff * 0.6, v * t_ff * 1.4
            i0 = int(np.searchsorted(path.s, a0))
            i1 = max(int(np.searchsorted(path.s, a1)), i0 + 1)
            k_ff = -float(np.mean(path.curvature[i0:i1])) if i0 < len(path.curvature) else kappa_left
            w = ff_w * min(1.0, (v - 20.0) / 8.0)
            kappa_left = (1.0 - w) * kappa_left + w * k_ff
        delta = math.atan(wb * kappa_left)
        # на малой скорости погоня за точкой впереди недоворачивает: на R21 с прицепом кабина шла
        # на 0.4–0.7 м снаружи пути (порт Гамбурга, 12.11). Добавка по отклонению передней оси
        # от пути (как у Stanley), только медленно — на ходу её делает сама погоня
        e_front = 0.0
        if v < 8.0 and not path.lane_change and len(xz) > 3:
            fxp = ts.x - fx * ts.front_axle
            fzp = ts.z - fz * ts.front_axle
            dq = np.hypot(xz[:, 0] - fxp, xz[:, 1] - fzp)
            j = int(np.argmin(dq[: max(4, i + 1)]))
            j2 = min(j + 1, len(xz) - 1)
            j1 = max(j2 - 1, 0)
            tdx, tdz = xz[j2] - xz[j1]
            tn = math.hypot(tdx, tdz) or 1.0
            tdx, tdz = tdx / tn, tdz / tn
            # + — передняя ось правее пути
            e_front = float((fxp - xz[j, 0]) * -tdz + (fzp - xz[j, 1]) * tdx)
            if abs(e_front) < 3.0:
                k_st = float(getattr(self, "stanley_k", 0.8))
                fade = 1.0 - _clamp((v - 5.0) / 3.0, 0.0, 1.0)
                delta += fade * _clamp(math.atan(k_st * e_front / (v + 1.0)), -0.2, 0.2)

        # подстройка: какой угол колёс реально получился при прошлом ходе руля
        # подстройка: какой угол колёс реально получился при таком руле игры.
        # Только в установившемся режиме: колёса догоняют руль с задержкой.
        if v > 4.0 and abs(ts.steer_eff) > 0.03 and abs(ts.steer_eff - self.prev_u) < 0.04:
            delta_meas = math.atan(wb * ts.yaw_rate / v)
            if abs(delta_meas) > 0.01 and delta_meas * ts.steer_eff > 0:
                g = ts.steer_eff / delta_meas
                if 0.3 < g < 8.0:
                    self._adapt(v, g, min(1.0, dt * 0.3))

        gain = self._band_gain(v)
        u = gain * delta                       # в единицах руля игры
        # демпфирование по скорости поворота
        if v > 2.0:
            yaw_cmd = v * kappa_left
            u += 0.25 * gain * wb * (yaw_cmd - ts.yaw_rate) / max(v, 5.0)
        u = _clamp(u, -1.0, 1.0)
        # цель дрожит: точка преследования прыгает по метровым точкам пути, скорость
        # поворота шумит — сглаживаем (≈0.15 с), иначе руль подёргивается
        self.u_lp += (u - self.u_lp) * min(1.0, dt / 0.15)
        u = self.u_lp
        max_rate = 2.2 / (1.0 + v / 12.0)
        du = _clamp(u - self.prev_u, -max_rate * dt, max_rate * dt)
        u = self.prev_u + du
        self.steer_ff += (du / max(dt, 1e-3) - self.steer_ff) * min(1.0, dt / 0.15)
        self.prev_u = u
        return u, {"ld": ld, "alpha": alpha, "kappa": kappa_left, "gain": gain, "e_front": e_front}

    def _steer_command(self, target: float, ts: TruckState, dt: float) -> float:
        """Перевести нужное положение руля игры в команду для игры."""
        c = self.cfg
        if c.steer_mode == "position":
            k = c.steer_input_gain if c.steer_input_gain > 0.05 else 1.0
            return _clamp(target / k, -1.0, 1.0)
        # руль игры — интегратор: наша команда задаёт скорость поворота колёс.
        # Пропорционально ошибке + упреждение по желаемой скорости + интеграл (игра
        # на ходу сама подтягивает руль к центру, его надо перебарывать).
        rate = max(c.steer_rate, 0.1)
        e = target - ts.steer_eff
        # мелкую ошибку не трогаем: игра понимает команду как нажатую клавишу, и
        # «дотягивание» сотых долей превращается в постоянное тыканье влево-вправо
        db = 0.0015
        e_db = 0.0 if abs(e) < db else e - math.copysign(db, e)
        kp = 1.0 / (rate * 0.24)
        u = kp * e_db + self.steer_ff / rate + self.steer_i
        if e_db and (abs(u) < 1.0 or u * e < 0):
            self.steer_i = _clamp(self.steer_i + 1.0 * e_db * dt, -0.3, 0.3)
        u = _clamp(u, -1.0, 1.0)
        self.cmd_lp += (u - self.cmd_lp) * min(1.0, dt / 0.05)
        return self.cmd_lp

    # ---------------- скорость
    def target_speed(self, ts: TruckState, path: Path) -> tuple[float, str]:
        c = self.cfg
        why = "круиз"
        v_max = c.max_speed_kmh
        # трасса (знак 80+): разгоняемся до fast_max, ограничивают только повороты впереди
        # (их видно по пути на ~400 м) и машины. В городе и на загородных до 70 — по знаку
        highway = c.fast_straights and ts.speed_limit * 3.6 >= 79.0
        if highway:
            # выше ~120 руль игры не успевает за дорогой и фуру раскачивает по полосе на ±1.5 м
            # (11.11, журнал 23:55) — пока не сделано упреждение руля, на прямых не выше 120
            v_max = max(v_max, min(c.fast_max_kmh, 120.0))
        lim_ = float(getattr(c, "truck_limit_kmh", 0) or 0)
        if lim_ > 0:
            v_max = min(v_max, lim_)                 # свой ограничитель тягача (меню)
        v_t = v_max / 3.6
        if ts.speed_limit > 0.5 and not highway:
            lim = ts.speed_limit + c.overspeed_kmh / 3.6
            if lim < v_t:
                v_t, why = lim, "знак"
        # внешнее ограничение (app.py: картинка показывает, что путь по карте уходит с дороги)
        cap = getattr(self, "ext_cap", None)
        if cap is not None and time.time() < cap[2] and cap[0] < v_t:
            v_t, why = cap[0], cap[1]
        # устойчивость: сейчас фуру кренит/заносит (боковое ускорение по факту) — сбавляем, пока не
        # перевернуло. Плановое ускорение в поворотах (lat_accel) ниже, это — страховка поверх
        a_lat = max(abs(getattr(ts, "lat_acc", 0.0)), abs(ts.speed * ts.yaw_rate))
        self.a_lat = a_lat
        if a_lat > 0.8 * c.roll_acc_limit and ts.speed > 5.0:
            cap = max(ts.speed - 1.5 * (a_lat / c.roll_acc_limit), 3.0)
            if cap < v_t:
                v_t, why = cap, f"кренит ({a_lat:.1f} м/с²) — сбавляю"
        # прицеп складывается (угол между тягачом и прицепом большой и растёт) — не тормозить резко
        self.jackknife = False
        if ts.trailer and ts.speed > 8.0:
            art = (ts.trailer_heading - ts.heading + math.pi) % (2 * math.pi) - math.pi
            prev = getattr(self, "_art_prev", art)
            self._art_prev = art
            if abs(art) > 0.35 and abs(art) > abs(prev) + 0.002:
                self.jackknife = True
        # стоим далеко от своей полосы — возвращаемся шагом (≈15 км/ч, при 4+ м — 10)
        if not path.lane_change and abs(path.lateral_error) > 1.5:
            cap = 2.8 if abs(path.lateral_error) > 4.0 else 4.2
            if cap < v_t:
                v_t, why = cap, f"возвращаюсь в полосу ({abs(path.lateral_error):.1f} м)"
        # повороты впереди
        k = path.curv_speed if path.curv_speed is not None else path.curvature
        # стыки участков дороги дают короткие ложные «изломы» — сглаживаем на ~20 м;
        # настоящий поворот длиннее и остаётся
        if len(k) > 25:
            # короткий излом на 1–2 м (стык кусков полос под углом, крошечный кусок развязки) — не
            # поворот: сначала медиана по 5 точкам убирает такие всплески, потом среднее по 11.
            # Первые 4 м пути — от проекции тягача на полосу; на стыке участков там бывает излом на один
            # кадр (14.11 01:00:17 и 01:02:13: кривизна 0.073 в 0 м посреди прямой трассы, торможение
            # со 100 и 78 до 8 км/ч), а края дополняются копиями и медиана его не убирает — берём кривизну
            # с 4-го метра: у настоящего поворота она там та же
            k = np.array(k, dtype=float)
            k[:4] = k[4]
            kp = np.pad(k, 2, mode="edge")
            k = np.median(np.lib.stride_tricks.sliding_window_view(kp, 5), axis=1)
            k = np.convolve(np.pad(k, 5, mode="edge"), np.ones(11) / 11.0, mode="valid")
        k_signed = k
        k = np.abs(k)
        v_curve = np.sqrt(c.lat_accel / np.maximum(k, 1e-4))
        allowed = np.sqrt(v_curve ** 2 + 2.0 * c.decel * path.s)
        i = int(np.argmin(allowed))
        if allowed[i] < v_t:
            v_t, why = float(allowed[i]), f"поворот через {path.s[i]:.0f} м"
        # успеет ли руль: игра крутит руль медленно и на скорости не даёт его повернуть сильно
        # (модель — steer_reach). Скорость сейчас — такая, чтобы к повороту нужный руль был достижим
        # и руль успел до него дойти
        if len(k_signed) > 3 and ts.speed > 1.5:
            cap, s_cap = self._steer_cap(ts, path, k_signed)
            if cap < v_t:
                v_t, why = cap, f"руль не успеет к повороту через {s_cap:.0f} м"
        # у самого склада (порт, проезды между заборами) — шагом: 12.11 в порту Гамбурга после шлагбаума
        # разогнался до 28 км/ч перед крутым поворотом и въехал в столбики
        zc = getattr(self, "zone_cap", None)
        if zc is not None and zc < v_t:
            v_t, why = zc, "рядом со складом — медленно"
        # закрытый шлагбаум / красный светофор впереди — плавно встать у стоп-линии
        sd = getattr(self, "stop_distance", None)
        if sd is not None:
            # плановое замедление 1.2 м/с² и запас: педаль и фура отвечают с запаздыванием ~1 с,
            # без запаса нос уезжал за стоп-линию (на модели — на 4 м за стрелу шлагбаума)
            room = sd - 3.0 - 0.8 * max(ts.speed, 0.0)
            stop = math.sqrt(2.0 * 1.2 * max(0.0, room))
            if room < 0.5:
                stop = 0.0
            # у шлагбаума подползти вплотную: в 8 м от стрелы игра не даёт оплатить (Enter не срабатывал),
            # в ~4.5 м — открывает. Ползком 4 км/ч, встать за 0.8 м до точки остановки
            if getattr(self, "stop_why", "") == "шлагбаум" and sd > 0.8:
                stop = max(stop, min(1.1, 0.5 * sd))
            if stop < v_t:
                v_t, why = stop, f"{getattr(self, 'stop_why', 'стоп')} через {max(sd, 0.0):.0f} м"
        # конец маршрута или дороги
        if path.end_of_road < 1e8:
            stop = math.sqrt(2.0 * c.decel * max(0.0, path.end_of_road - 12.0))
            if stop < v_t:
                v_t, why = stop, f"конец пути через {path.end_of_road:.0f} м"
        # машина впереди: модель IDM — подстраиваемся под её скорость и держим дистанцию,
        # тормозим не сильнее, чем нужно, чтобы сравнять скорости (без «в пол» из-за того,
        # что кто-то перестроился перед нами с такой же скоростью)
        self.free_speed = v_t                 # с какой ехали бы без машины впереди (для обгона)
        self.lead_acc = 0.0
        self.lead_urgent = False
        if self.lead_distance is not None and self.lead_distance < 200.0:
            v = max(ts.speed, 0.0)
            v_lead = max(self.lead_speed if self.lead_speed is not None else v, 0.0)
            a_lead = float(getattr(self, "lead_accel", 0.0) or 0.0)
            # ускорение машины из памяти игры скачет (14.11: перед нами перестроилась машина на 118,
            # передняя на 90 на миг «затормозила» — мы с 97 тормозили в пол до 68 при дистанции 63 м):
            # не сильнее −3 м/с², а пока дистанция больше нужной — только треть
            a_lead = max(min(a_lead, 0.0), -3.0)
            if self.lead_distance > c.min_gap + v_lead * c.time_gap:
                a_lead *= 0.33
            gap = self.lead_distance
            gap_des = c.min_gap + v_lead * c.time_gap        # нужная дистанция при ЕЁ скорости
            dv = v - v_lead                                  # + догоняем
            if gap > gap_des:
                # далеко: тормозим ровно столько, чтобы к нужной дистанции сравнять скорости.
                # Нужное замедление растёт плавно по мере приближения — без рывка «вошла в зону»
                room = gap - gap_des
                if dv > 0:
                    acc = -1.25 * dv * dv / (2.0 * max(room, 1.0))
                    # у границы нужной дистанции room → 0 и формула давала «в пол» (14.11: дистанция
                    # 63 м, догоняем на 7 км/ч — тормоз 1.0 с 97 до 68); не сильнее, чем ближе нужного
                    need = dv * dv / (2.0 * max(gap - c.min_gap, 1.0))
                    acc = max(acc, -max(1.6 * need, 1.5))
                elif room > 35.0:
                    acc = 9.0                        # она быстрее и далеко — не мешает, едем как хотим
                else:
                    # держимся за ней: подтягиваемся плавно, без «газ в пол — тормоз» пилой
                    acc = min(0.6, 0.04 * room + 0.4 * (-dv))
                acc += 0.5 * min(a_lead, 0.0)                # она сама тормозит — раньше и мы
            else:
                # ближе нужного: держим дистанцию (ошибка дистанции + разница скоростей), но не в пол —
                # не сильнее, чем нужно, чтобы сравнять скорости, не подъехав ближе min_gap (с запасом)
                acc = 0.12 * (gap - gap_des) - 0.6 * dv + 0.5 * min(a_lead, 0.0)
                if dv > 0:
                    need = dv * dv / (2.0 * max(gap - c.min_gap, 1.0))
                    acc = max(acc, -max(1.6 * need, 1.5))
                else:
                    acc = max(acc, -1.5)
            if (self.lead_cutin or getattr(self, "lead_young", False)) and gap > 10.0:
                # ещё не на нашей полосе, уходит из неё или только что замечена — сначала мягко
                acc = max(acc, -2.0)
            if gap < 10.0 and dv > -2.0:
                # (быстрее нас на 7+ км/ч — сама уходит вперёд, тормозить не надо: 12.11 00:57
                # обгоняющая на 98 км/ч перестроилась перед нами — затормозили в пол зря)
                # вплотную перед носом (влезла на развязке, 12.11 00:14 — удар) — тормозить сильно,
                # чем ближе, тем сильнее, даже если скорости равны: иначе её зад въезжает в наш нос
                acc = min(acc, -1.0 - 0.45 * (10.0 - gap))
            # совсем близко и догоняем — время до столкновения: тормозим сколько нужно всегда,
            # даже если она «влезает» или «уходит» (мягкость выше этого не отменяет)
            if dv > 0.5 and gap / dv < 3.0:
                acc = min(acc, -dv * dv / (2.0 * max(gap - 2.0, 0.5)))
            free = acc >= 0.8                     # нам не мешает — скорость не ограничивает
            acc = _clamp(acc, -7.0, 0.8)
            self.lead_acc = acc
            self.lead_urgent = acc < -2.5
            v_acc = max(0.0, v + acc * 1.0)
            # стоим в пробке, впереди свободно: «+0.6 м/с» с места — это 2 км/ч, фура не трогается
            # и стоит в 20 м от передней (12.11 16:05) — подъезжаем со скоростью, с которой успеем встать
            if v_lead < 1.0 and gap > gap_des + 3.0:
                v_acc = max(v_acc, min(math.sqrt(2.0 * 0.6 * (gap - gap_des - 2.0)), 4.0))
            if not free and v_acc < v_t:
                v_t, why = v_acc, f"машина впереди {self.lead_distance:.0f} м"
        if "approach" in path.notes and v_t > 2.2:
            v_t, why = 2.2, "выезд к дороге"        # двор: шагом, ≈8 км/ч
        if "parking" in path.notes and v_t > 2.0:
            v_t, why = 2.0, "заезд на стоянку"
        return max(v_t, 0.0), why

    def _pedals(self, ts: TruckState, v_t: float, dt: float) -> tuple[float, float]:
        v = ts.speed
        # не даём цели прыгать вверх слишком быстро
        # от текущей скорости, а не от прошлой цели: короткий «стоп» (14.11, уступание 0.7 с) оставлял
        # цель у нуля, и фура тормозила с 39 до 5 км/ч уже без причины
        base = max(self.prev_target, v - 0.5)
        if v_t > base:
            v_t = min(v_t, base + 1.5 * dt)
        self.prev_target = v_t
        err = v_t - v
        if err > -0.6:
            self.speed_i = _clamp(self.speed_i + err * dt * 0.08, -0.2, 0.6)
            throttle = _clamp(0.18 * err + self.speed_i + (0.15 if v_t > 1 else 0.0), 0.0, 1.0)
            brake = 0.0
            if v_t < 0.3 and v < 0.8:
                # дотормаживаем, пока катимся; стоя тормоз НЕ держим: на простом автомате
                # тормоз на месте включает заднюю передачу
                throttle, brake = 0.0, (0.35 if abs(v) > 0.15 else 0.0)
        else:
            self.speed_i = max(self.speed_i - dt * 0.2, 0.0)
            throttle = 0.0
            # обычно тормозим мягко; сильно — только если впереди правда опасно
            # за машиной впереди — мягко; перед поворотом, концом пути, знаком — сколько нужно
            bmax = 0.35 if getattr(self, "why_kind", "") == "lead" else 0.8
            if getattr(self, "lead_urgent", False):
                bmax = 1.0
            # в сильном повороте и когда складывается прицеп резкий тормоз — занос
            if getattr(self, "a_lat", 0.0) > 2.5 or getattr(self, "jackknife", False):
                bmax = min(bmax, 0.45)
            if v_t < 0.3:
                bmax = 1.0                 # конец пути: остановиться надо обязательно
            brake = _clamp(-(err + 0.6) * 0.22, 0.0, bmax)
            if v_t < 0.3 and abs(v) > 0.15:
                # надо встать, а катимся 2–3 км/ч: формула выше даёт ~0.02 — фура ползла 8 с
                # за машиной у светофора (14.11 02:13). Дожимаем, как в ветке выше
                brake = max(brake, 0.35)
        return throttle, brake

    # Как руль игры (1.62, semantical.steering) отвечает на команду — по журналам 11–14.11, ~450 тыс.
    # точек «полного». Это не «скорость руля», а положение с запаздыванием и потолком по скорости:
    #     d eff/dt = (G(v)·cmd − eff) / τ(v),   G ≈ 12.5 / (км/ч),   τ ≈ max(40 / (км/ч), 1.7) с
    # Установившийся руль на команду 1.0: 15 км/ч — 0.71…0.87, 25 — 0.48…0.58, 35 — 0.35…0.40,
    # 45 — 0.28…0.33, 55 — 0.22, 70 — 0.17, 90 — 0.14. С нуля при команде 1.0 руль идёт 0.31/с до
    # 30 км/ч, 0.2/с на 30–50 и ~0.13/с выше, и чем ближе к потолку, тем медленнее. Угол колёс на
    # единицу руля от скорости не зависит (кривизна ≈ 0.175 1/м на 1.0), то есть самый крутой
    # поворот «по силам рулю» — R ≈ (км/ч)/2.2 м: на 38 км/ч ≈ 17 м, и до него руль идёт секунды.
    # 14.11 02:10: на 38 км/ч команда 0.44 → руль 0.07 через 2 с (потолок 0.14 при такой команде),
    # левый изгиб (в самом крутом месте R≈20 м), вынесло на тротуар; старая модель «R/с до упора»
    # потолка не знала и почти не тормозила.
    STEER_G_KMH = 12.5
    STEER_TAU_KMH = 40.0
    STEER_TAU_MIN = 1.7
    STEER_CMD_USE = 0.85          # регулятор руля не держит команду 1.0 — считаем на 85%

    def steer_reach(self, v):
        """(потолок руля при команде 1.0, постоянная времени, с) на скорости v, м/с; v — число или массив."""
        kmh = np.maximum(np.asarray(v, dtype=float) * 3.6, 4.0)
        g = np.minimum(self.STEER_G_KMH / kmh, 2.5)
        tau = np.maximum(self.STEER_TAU_KMH / kmh, self.STEER_TAU_MIN)
        return g, tau

    _V_GRID = np.arange(1.5, 40.01, 0.5)

    def _steer_cap(self, ts: TruckState, path: Path, k_signed: np.ndarray) -> tuple[float, float]:
        """Скорость сейчас, при которой руль успеет к каждой точке поворота впереди: (скорость, где)."""
        c = self.cfg
        v = max(ts.speed, 0.0)
        u_need = -self._band_gain(v) * np.arctan(ts.wheelbase * k_signed)   # + влево
        # +15%: в Роттердаме и 0.6 руля не хватило — нужное положение часто больше расчётного
        need = np.abs(u_need) * 1.15
        sgn = np.where(u_need >= 0.0, 1.0, -1.0)
        e0 = ts.steer_eff * sgn                  # + руль уже повёрнут в нужную сторону, − в обратную
        c0 = 3.0 + 0.35 * ts.wheelbase
        ld_now = 0.85 * v + c0
        # к дальней точке руль ещё успеет выпрямиться: текущий поворот «в нужную сторону» не засчитываем,
        # «в обратную» (S-образный изгиб) — засчитываем
        e0 = np.where(path.s <= ld_now, e0, np.minimum(e0, 0.0))
        # точки ближе половины текущего упреждения уже «догоняются» рулём — тормозить ради них
        # поздно и незачем (14.11: на стыке кусков трассы со сдвигом полос 0.5 м руль на миг
        # довернул, и «поворот через 0 м» сбросил с 78 до 17 км/ч посреди трассы)
        # …но только на почти прямой: в самом повороте (нужен большой руль) ближние точки важны —
        # без них 14.11 01:19 перекрёсток прошёл на 25 км/ч, руль не довернул, вынесло на 3 м на знаки
        mask = (need - e0 > 0.04) & ((path.s > 0.5 * ld_now) | (np.abs(u_need) > 0.2))
        if not mask.any():
            return 1e9, 0.0
        need, e0, s_m = need[mask], e0[mask], path.s[mask]
        # для каждой точки и каждой скорости из сетки: за сколько руль дойдёт от e0 до need при
        # команде STEER_CMD_USE (первый порядок: t = τ·ln((G − e0)/(G − need))) и успеет ли за
        # упреждение погони ld = 0.85·v + 3 + 0.35·база, с которого она начинает крутить к точке
        vg = self._V_GRID[:, None]
        g, tau = self.steer_reach(vg)
        g = g * self.STEER_CMD_USE
        e0c = np.minimum(e0[None, :], need[None, :])
        reach = g > need[None, :] + 1e-3          # на этой скорости руль вообще дотянется
        t = tau * np.log(np.maximum(g - e0c, 1e-3) / np.maximum(g - need[None, :], 1e-3))
        ld = np.clip(0.85 * vg + c0, 5.5, 38.0)
        ok = reach & (vg * t <= ld)
        # самая большая скорость, до которой «успевает» на всех меньших
        bad = ~ok
        first_bad = np.where(bad.any(axis=0), bad.argmax(axis=0), len(self._V_GRID))
        v_w = np.where(first_bad > 0, self._V_GRID[np.maximum(first_bad - 1, 0)], 1.6)
        v_w = np.maximum(v_w, 1.6)
        # до самого поворота ещё можно ехать быстрее и затормозить
        ld_w = np.clip(0.85 * v_w + c0, 5.5, 38.0)
        v_wind = np.sqrt(v_w ** 2 + 2.0 * c.decel * np.maximum(s_m - ld_w, 0.0))
        j = int(np.argmin(v_wind))
        return float(v_wind[j]), float(s_m[j])

    # как быстро игра реально крутит руль при команде «до упора» (по полосам скорости)
    RATE_KMH = (0.0, 20.0, 40.0, 70.0)
    RATE_INIT = (0.35, 0.22, 0.19, 0.15)     # медианы по журналам 12.11 (0–10, 10–20, 20–40, 40+ км/ч)

    def steer_rate_at(self, v: float) -> float:
        r = getattr(self, "rate_bands", None)
        if r is None:
            r = self.rate_bands = list(self.RATE_INIT)
        kmh = v * 3.6
        b = self.RATE_KMH
        for i in range(len(b) - 1):
            if kmh < b[i + 1]:
                w = max(0.0, (kmh - b[i]) / (b[i + 1] - b[i]))
                return r[i] * (1 - w) + r[i + 1] * w
        return r[-1]

    def _measure_rate(self, ts: TruckState, dt: float):
        prev = getattr(self, "_se_prev", None)
        self._se_prev = ts.steer_eff
        if prev is None or dt <= 1e-3 or abs(getattr(self, "cmd_lp", 0.0)) < 0.95:
            return
        rate = (ts.steer_eff - prev) / dt
        if rate * self.cmd_lp <= 0 or abs(ts.steer_eff) > 0.9:
            return                                  # крутим не туда или упёрлись в край
        if not hasattr(self, "rate_bands"):
            self.rate_bands = list(self.RATE_INIT)
        kmh = max(ts.speed, 0.0) * 3.6
        i = min(range(4), key=lambda j: abs(self.RATE_KMH[j] - kmh))
        r = float(np.clip(abs(rate), 0.08, 1.5))
        self.rate_bands[i] += (r - self.rate_bands[i]) * min(1.0, dt * 1.5)

    def _learn_ceiling(self, ts: TruckState, dt: float):
        """Сколько руля игра на самом деле даёт на скорости (потолок G/км·ч). По умолчанию 12.5 —
        как в игре (physics.sii steering_speed_coef 4); с модом «руль и тормоза» потолок выше. Меряем:
        команда держится у упора ≥0.6 с, а руль встал — это и есть потолок на этой скорости.
        Только на время работы программы: выключат мод — после перезапуска снова осторожно."""
        u_prev = getattr(self, "_u_prev", 0.0)
        eff = abs(ts.steer_eff)
        d_eff = abs(eff - getattr(self, "_eff_prev", eff)) / max(dt, 1e-3)
        self._eff_prev = eff
        kmh = ts.speed * 3.6
        if abs(u_prev) >= 0.95 and kmh > 30.0 and d_eff < 0.01:
            self._sat_t = getattr(self, "_sat_t", 0.0) + dt
        else:
            self._sat_t = 0.0
        if self._sat_t >= 0.6:
            g_obs = eff * kmh
            g_new = float(np.clip(0.9 * g_obs, 12.5, 60.0))
            if abs(g_new - self.STEER_G_KMH) > 1.0:
                self.STEER_G_KMH = g_new
                self.events_g = f"потолок руля по факту: {g_obs:.0f}/км·ч (беру {g_new:.0f})"
            self._sat_t = 0.0

    def update(self, ts: TruckState, path: Path, dt: float, steer_only: bool = False) -> Command:
        self._measure_rate(ts, dt)
        self._learn_ceiling(ts, dt)
        u_game, dbg = self._steer(ts, path, dt)
        u = self._steer_command(u_game, ts, dt)
        v_t, why = self.target_speed(ts, path)
        self.why_kind = "lead" if why.startswith("машина") else "other"
        if steer_only:
            throttle = brake = 0.0
        else:
            throttle, brake = self._pedals(ts, v_t, dt)
        dbg["why"] = why
        self._u_prev = u
        return Command(steering=u, steer_game=u_game, throttle=throttle, brake=brake, target_speed=v_t, debug=dbg)
