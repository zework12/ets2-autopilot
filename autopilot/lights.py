"""Свет как у водителя: ближний в темноте, дальний на пустой дороге, аварийка при резком торможении.

Кнопки жмёт плагин (semantical lightoff/lightpark/lighton, hblight, flasher4way, wipers0/1) —
программа только говорит, какое состояние нужно (ApControl.want_*). 0 — не трогать: пока автопилот
выключен, свет остаётся, как оставил водитель. Плагин старой сборки света не умеет (бит 31 в
light_state не стоит) — тогда здесь ничего не делаем.

Дворники: погоды в телеметрии игры нет, поэтому сами их не включаем (только выключить_дворники()).
"""

from __future__ import annotations

import time

PARK, LOW, HIGH, BEACON, WIPERS, HAZARD = 1, 2, 4, 8, 16, 32
SUPPORTED = 0x80000000

# фары: 1 выкл / 2 габариты / 3 ближний;  остальное: 1 выкл / 2 вкл
L_OFF, L_PARK, L_LOW = 1, 2, 3
OFF, ON = 1, 2


def day_minute(game_minutes: int) -> int:
    """Минута суток игры (телеметрия считает минуты с понедельника 00:00)."""
    return int(game_minutes) % 1440


def is_dark(game_minutes: int, dusk: int = 20 * 60 + 15, dawn: int = 6 * 60 + 30) -> bool:
    m = day_minute(game_minutes)
    return m >= dusk or m < dawn


class Lights:
    HIGH_MIN_KMH = 55.0          # дальний только за городом и на скорости
    HIGH_CLEAR_S = 3.0           # столько дорога должна быть пустой, прежде чем включить дальний
    ONCOMING_M = 450.0           # встречная ближе — переключаем на ближний
    AHEAD_M = 250.0              # догоняем попутную ближе — тоже ближний
    HAZARD_BRAKE = 0.75          # резкий тормоз на скорости — аварийка
    HAZARD_KMH = 60.0

    def __init__(self, bridge, log=None):
        self.b = bridge
        self.log = log or (lambda s: None)
        self._clear_since = None
        self._hazard_until = 0.0
        self._last = None

    def supported(self) -> bool:
        return bool(self.b.ctl.light_state & SUPPORTED)

    def state(self) -> int:
        return int(self.b.ctl.light_state)

    def release(self):
        """Автопилот выключен — свет больше не трогаем (оставляем как есть)."""
        c = self.b.ctl
        c.want_lights = c.want_highbeam = c.want_hazard = c.want_wipers = 0
        self._clear_since = None

    def update(self, ts, game_minutes: int, rels, sent_brake: float, city: bool, now: float | None = None):
        if not self.supported():
            return
        now = time.time() if now is None else now
        kmh = ts.speed * 3.6
        dark = is_dark(game_minutes)
        want_lights = L_LOW if dark else L_OFF

        # дальний: темно, за городом, едем быстро, впереди и навстречу никого
        busy = False
        for r in rels or ():
            if r.s < 0 or abs(r.e) > 25:
                continue
            if r.along < -0.5 and r.s < self.ONCOMING_M:
                busy = True
            elif r.along > 0.5 and r.s < self.AHEAD_M and abs(r.e) < 6:
                busy = True
        can_high = dark and not city and kmh > self.HIGH_MIN_KMH and not busy
        if can_high:
            if self._clear_since is None:
                self._clear_since = now
        else:
            self._clear_since = None
        high = can_high and now - self._clear_since >= self.HIGH_CLEAR_S

        # аварийка: резко тормозим на скорости — предупредить тех, кто сзади; гасим, когда снова едем
        if sent_brake >= self.HAZARD_BRAKE and kmh > self.HAZARD_KMH:
            self._hazard_until = now + 6.0
        if ts.throttle_eff > 0.3 and sent_brake < 0.1 and kmh > 20:
            self._hazard_until = min(self._hazard_until, now)      # снова разгоняемся — гасим
        hazard = now < self._hazard_until

        c = self.b.ctl
        c.want_lights = want_lights
        c.want_highbeam = ON if high else OFF
        c.want_hazard = ON if hazard else OFF
        c.want_wipers = 0
        cur = (want_lights, high, hazard)
        if cur != self._last:
            names = {L_OFF: "выкл", L_PARK: "габариты", L_LOW: "ближний"}
            self.log(f"свет: фары {names[want_lights]}, дальний {'да' if high else 'нет'}, "
                     f"аварийка {'да' if hazard else 'нет'}")
            self._last = cur
