"""Действия, общие для меню, телефона (remote.py) и вспомогательного экрана (panel.py).

Всё, что долго (камера, ремонт, запись мода), уходит в свой поток — окно и сервер не ждут.
"""
from __future__ import annotations

import threading
import time

from .app import FULL, OFF, STEER

MODE_IDS = {"full": FULL, "steer": STEER, "off": OFF}
MODE_NAMES = {v: k for k, v in MODE_IDS.items()}


def set_mode(app, mode: str) -> str:
    """Режим «как кнопкой»: full / steer / off. Повторное «вкл» не выключает."""
    want = MODE_IDS.get(mode, mode)
    if not app.status.game:
        return "игра не запущена — автопилот включится, когда она будет на связи"
    if want == app.mode:
        return ""
    if want == OFF:
        app.mode_request = OFF
    else:
        app.mode_request = want                 # app._tick сам выключит старый режим и включит новый
    return ""


def set_ceiling(app, v: float) -> None:
    v = float(max(10.0, min(130.0, v)))
    app.ctl.cfg.max_speed_kmh = v
    app.cfg.max_speed_kmh = v
    app.status.max_kmh = v


def speed_step(app, delta: float) -> str:
    set_ceiling(app, app.ctl.cfg.max_speed_kmh + delta)
    return f"потолок {app.ctl.cfg.max_speed_kmh:.0f} км/ч"


def apply_drive_preset(app, name: str) -> None:
    from .config import apply_preset
    cfg = app.cfg
    apply_preset(cfg, name)
    ctl = app.ctl.cfg
    ctl.max_speed_kmh, ctl.overspeed_kmh = cfg.max_speed_kmh, cfg.overspeed_kmh
    ctl.lat_accel, ctl.time_gap = cfg.lat_accel, cfg.time_gap


def set_vision(app, on: bool) -> None:
    app.cfg.vision = bool(on)                   # выключатель меняется сразу, камера — в фоне
    threading.Thread(target=app.set_vision, args=(bool(on),), daemon=True).start()


def set_truck_limit(app, v: float) -> str:
    app.cfg.truck_limit_kmh = float(v)
    msg = f"ограничитель тягача: {v:.0f} км/ч" if v else "ограничитель тягача выключен"
    app.status.message = msg
    return msg


# ---- мод автопилота для игры (gamemod.py)
def mod_get(key: str):
    from .gamemod import current
    return current()[key]


def mod_set(app, key: str, v) -> None:
    """Запись мода — в фоне: сборка занимает секунду-две."""
    from .gamemod import _CACHE, current, set_option
    st = {**current(), key: v}
    _CACHE["t"], _CACHE["v"] = time.time(), st        # сразу показываем новое значение

    def job():
        try:
            app.status.message = set_option(**{key: v})
        except Exception as exc:
            app.status.message = f"мод не записался: {exc}"
    threading.Thread(target=job, daemon=True).start()


# ---- сервис
def repair(app, to_road: bool = False) -> None:
    """Бесплатный ремонт / «на дорогу» (repair.py). Игра делает быстрое сохранение только в фокусе."""
    def say(m):
        app.status.message = m

    def work():
        try:
            from .repair import repair as _repair
            msg = (_repair(app.bridge, say, wear=False, upright=True, pose=app._road_pose) if to_road
                   else _repair(app.bridge, say, pose=app._road_pose))
        except Exception as exc:
            msg = f"ремонт не вышел: {exc!r}"
        say(msg)
        try:
            app._event("ремонт: " + msg)
            app.show_banner(msg, warn="починены" not in msg and "на колёсах" not in msg)
        except Exception:
            pass

    threading.Thread(target=work, daemon=True).start()


def run_check(app, where: str = "") -> None:
    app.check_lines = ["проверяю… результат будет здесь" + (f" ({where})" if where else "")]
    app.check_request = True


# ---- телефон или второй экран сейчас показывают панель автопилота
def aux_active(app) -> bool:
    """Панель автопилота сейчас видна на телефоне (страница открыта последние 6 с) или на втором мониторе."""
    scr = getattr(app, "screens", None)
    if scr is not None and getattr(scr, "panel", None) is not None:
        return True
    rem = getattr(app, "remote", None)
    lc = getattr(rem, "last_client", None) if rem is not None else None
    return bool(lc and time.time() - lc[1] < 6.0)


def overlay_moved(app) -> bool:
    """Панель оверлея ушла на телефон / второй экран — поверх игры её не рисовать."""
    return bool(getattr(app.cfg, "overlay_to_aux", True)) and aux_active(app)


# ---- откуда автопилот знает про машины вокруг
_TR = {"t": 0.0, "ok": False}


def traffic_ok(app) -> bool:
    now = time.time()
    if now - _TR["t"] > 2.0:                    # не чаще раза в две секунды
        _TR["t"] = now
        tr = getattr(app, "traffic", None)
        try:
            _TR["ok"] = bool(tr is not None and tr.ok())
        except Exception:
            _TR["ok"] = False
    return _TR["ok"]


def cars_source(app) -> str:
    if traffic_ok(app):
        return "memory"
    return "camera" if getattr(app, "vision", None) is not None else "none"
