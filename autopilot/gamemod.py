"""Один мод автопилота для игры: деньги, мощность тягача, руль и тормоза. Настройки — из меню автопилота.

Мод — один файл autopilot_mod.scs в папке модов игры; он всегда на месте (включается в менеджере модов
один раз), а меню переписывает его содержимое. Игра читает эти файлы при запуске — новая настройка
действует со следующего запуска игры. Пока игра запущена и держит файл, запись откладывается
(data/mod_pending.json) и делается при следующем запуске автопилота.

Что внутри (только то, что включено):
  * def/economy_data.sii        — доход за заказы ×N (биржа, быстрые заказы, нанятые водители, доплата);
  * def/vehicle/truck/*/engine/*.sii — тяга всех двигателей ×K (разгон и подъёмы);
  * def/vehicle/physics.sii     — «руль и тормоза»: игра на скорости сильно урезает поворот руля
    (steering_speed_coef 4 — на 100 км/ч доступна 1/8 руля; из-за этого автопилот срезал и
    выносило повороты), а тормоза слабоваты. Мягче урезание, чуть сильнее тормоза.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

MOD_DIR = Path.home() / "Documents" / "Euro Truck Simulator 2" / "mod"
MOD_FILE = MOD_DIR / "autopilot_mod.scs"
OLD_FILES = [MOD_DIR / "money_autopilot.scs"]          # прежний мод только денег — заменён этим
from .paths import DATA as _DATA, PLUGIN_DLL as _PLUGIN_DLL
PENDING = _DATA / "mod_pending.json"

MONEY = (1, 2, 5, 10)
POWER = (1.0, 15.0)                  # от и до (ползунок в меню)
TOP = (140, 400)                     # км/ч: от «как в игре» до
DEFAULTS = {"money": 1, "power": 1.0, "physics": False, "top": 140, "stable": False, "grip": False, "grip_k": 1.0}

MONEY_KEYS = ("revenue_coef_per_km", "cargo_market_revenue_coef_per_km", "driver_revenue_coef_per_km",
              "driver_cargo_market_revenue_coef_per_km", "fixed_revenue")
# «руль и тормоза»: (ключ, новое значение) — было 4.0 / 0.4 / 1.0
PHYSICS = (("steering_speed_coef", 2.0),
           ("steering_sensitivity_multiplier_100kmh", 0.6),
           ("brake_torque_factor", 1.4))
# «устойчивость»: колёса держатся за дорогу, фура не валится на бок. Центр тяжести в файлах игры не
# меняется, поэтому — что есть: стабилизатор поперечной устойчивости ×6, амортизаторы жёстче, кабина и
# прицеп почти не кренятся отдельно от рамы (было 1 / 1 / 0,8 / 0,5 / 2,25° / 3° / 3°)
STABLE = (("sway_bar_stiffness_factor", 6.0),
          # амортизаторы: на 200+ км/ч фуру подбрасывало на стыках дороги (26.11) — гасим раскачку сильнее
          ("damping_scaling_front_factor", 4.0),
          ("damping_scaling_rear_factor", 3.5),
          ("damping_scaling_trailer_factor", 3.0),
          ("cabin_sway_bar_factor", 3.0),
          ("cabin_max_roll_angle", 1.0),
          ("fifth_wheel_roll", 0.5),
          ("trailer_joint_roll", 0.5))
# «сцепление колёс в повороте» (grip_k, ползунок; в игре 1): меньше — на большой скорости фуру сносит
# вбок раньше, чем она ляжет на бок (25.11: на 190+ км/ч ложилась даже в плавном повороте; центр тяжести
# модом не поменять). Тяга вперёд — чуть крепче, чтобы мощность ×5 не буксовала; руль с клавиатуры на
# очень большой скорости — вдвое медленнее (было 0,2), чтобы короткое нажатие не раскачивало фуру
GRIP_FIXED = (("slip_longitudinal_factor", 1.5),
              ("steering_sensitivity_multiplier_minimum", 0.1))


_CACHE = {"t": 0.0, "v": None}


def current() -> dict:
    """Настройки мода (или ждущие записи). Меню спрашивает много раз в секунду — читаем файл
    не чаще раза в 3 с (25.11: меню подлагивало, каждый раз открывался архив мода)."""
    import time as _t
    if _CACHE["v"] is not None and _t.time() - _CACHE["t"] < 3.0:
        return dict(_CACHE["v"])
    v = _read_current()
    _CACHE["t"], _CACHE["v"] = _t.time(), v
    return dict(v)


def _read_current() -> dict:
    try:
        return {**DEFAULTS, **json.loads(PENDING.read_text(encoding="utf-8"))}
    except Exception:
        pass
    try:
        with zipfile.ZipFile(MOD_FILE) as z:
            return {**DEFAULTS, **json.loads(z.read("autopilot_mod.json").decode("utf-8"))}
    except Exception:
        return dict(DEFAULTS)


def apply_pending() -> str:
    """Если в прошлый раз игра держала файл мода — записать сейчас. → что сделано ('' — нечего)."""
    if not PENDING.exists():
        return ""
    try:
        st = json.loads(PENDING.read_text(encoding="utf-8"))
    except Exception:
        PENDING.unlink(missing_ok=True)
        return ""
    try:
        _build(st)
        PENDING.unlink(missing_ok=True)
        return "мод автопилота записан: " + describe(st)
    except PermissionError:
        return ""


def describe(st: dict) -> str:
    parts = [f"деньги ×{st['money']}", f"мощность ×{st['power']:g}", f"максималка ~{int(st.get('top', 140))} км/ч",
             "руль и тормоза улучшены" if st["physics"] else "руль и тормоза как в игре"]
    if st.get("stable"):
        parts.append("устойчивость")
    if abs(float(st.get("grip_k", 1.0)) - 1.0) > 1e-3:
        parts.append(f"сцепление ×{float(st['grip_k']):g}")
    return ", ".join(parts)


def set_option(**kw) -> str:
    """Поменять настройку (money=…, power=…, physics=…) и переписать мод. → сообщение для табло.
    Игра держит файл — запомнить и записать при следующем запуске автопилота."""
    st = {**current(), **kw}
    _CACHE["t"], _CACHE["v"] = __import__("time").time(), dict(st)
    if not _writable():
        # игра держит файл: не собирать зря (сборка ~1–2 с), сразу отложить (25.11 меню «не отвечало»)
        PENDING.parent.mkdir(parents=True, exist_ok=True)
        PENDING.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        return "запишу, когда игра отпустит мод: выйди в главное меню к выбору профиля и зайди снова (или перезапусти игру)"
    try:
        _build(st)
        PENDING.unlink(missing_ok=True)
        return f"мод записан ({describe(st)}) — действует со следующего запуска игры"
    except PermissionError:
        PENDING.parent.mkdir(parents=True, exist_ok=True)
        PENDING.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        return "запишу, когда игра отпустит мод: выйди к выбору профиля и зайди снова"


import threading as _th
_BUILD_LOCK = _th.Lock()


def _writable() -> bool:
    """Игра сейчас отпустила файл мода (выход к выбору профиля, менеджер модов, игра закрыта)."""
    if not MOD_FILE.exists():
        return True
    try:
        with open(MOD_FILE, "r+b"):
            return True
    except OSError:
        return False


def start_watcher(event=None):
    """Фоном раз в 2 с: есть отложенные настройки и игра отпустила файл — записать мод.
    Так настройки меняются без перезапуска игры: выйти в главное меню к выбору профиля и зайти снова."""
    def loop():
        import time as _t
        n = 0
        while True:
            _t.sleep(2.0)
            n += 1
            if n % 5 == 0:
                try:
                    _while_game_closed(event)
                except Exception:
                    pass
            if not PENDING.exists() or not _writable():
                continue
            try:
                st = json.loads(PENDING.read_text(encoding="utf-8"))
                _build(st)
                PENDING.unlink(missing_ok=True)
                if event:
                    event("мод записан: " + describe({**DEFAULTS, **st}) + " — зайди в профиль заново")
            except PermissionError:
                pass
            except Exception as exc:
                if event:
                    event(f"мод не записался: {exc!r}")
                _t.sleep(30.0)
    _th.Thread(target=loop, daemon=True).start()


PLUGIN_BUILD = _PLUGIN_DLL


def _while_game_closed(event=None):
    """Игра закрыта: поставить свежий плагин и включить сохранения текстом (для ремонта)."""
    if _game_running():
        return
    from .map.build import DEFAULT_GAME
    from .repair import ensure_text_saves
    dst = Path(DEFAULT_GAME) / "bin" / "win_x64" / "plugins" / "ets2ap.dll"
    if PLUGIN_BUILD.exists() and dst.parent.exists() and (
            not dst.exists() or PLUGIN_BUILD.read_bytes() != dst.read_bytes()):
        import shutil
        shutil.copy2(PLUGIN_BUILD, dst)
        if event:
            event("плагин автопилота обновлён")
    if ensure_text_saves() and event:
        event("сохранения игры теперь текстом (нужно для ремонта)")


def _game_running() -> bool:
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq eurotrucks2.exe"], capture_output=True,
                             timeout=3, creationflags=0x08000000).stdout
        return b"eurotrucks2.exe" in out
    except Exception:
        return False


# ---------------- сборка
def _fs(game_dir=None):
    from .map.build import DEFAULT_GAME
    from .scs.hashfs import GameFs
    return GameFs(game_dir or DEFAULT_GAME)


def _scale(txt: str, key: str, k: float, required: bool = True, every: bool = False) -> str:
    out, n = re.subn(rf"(^\s*{key}:\s*)([0-9.]+)", lambda mo: f"{mo.group(1)}{float(mo.group(2)) * k:g}",
                     txt, count=0 if every else 1, flags=re.M)
    if required and n < 1:
        raise RuntimeError(f"нет {key} — версия игры другая?")
    return out


def _economy(fs, mult: int) -> str:
    from .map.build import _read_text
    txt = _read_text(fs, "def/economy_data.sii")
    for key in MONEY_KEYS:
        txt = _scale(txt, key, mult)
    return txt


def _set_keys(txt: str, pairs) -> str:
    for key, val in pairs:
        txt, n = re.subn(rf"(^\s*{key}:\s*)([0-9.]+)", lambda mo: f"{mo.group(1)}{val:g}", txt, count=1, flags=re.M)
        if n != 1:
            raise RuntimeError(f"в physics.sii нет {key}")
    return txt


def _physics(fs, steer: bool, top_k: float, stable: bool = False, grip_k: float = 1.0) -> str:
    """steer — мягче урезание руля и сильнее тормоза; top_k > 1 — меньше сопротивление воздуха,
    чтобы тягач смог разогнаться до новой максималки."""
    from .map.build import _read_text
    txt = _read_text(fs, "def/vehicle/physics.sii")
    if steer:
        txt = _set_keys(txt, PHYSICS)
    if stable:
        txt = _set_keys(txt, STABLE)
    if abs(grip_k - 1.0) > 1e-3:
        txt = _set_keys(txt, (("slip_lateral_factor", grip_k),) + GRIP_FIXED)
    if top_k > 1.0:
        # сопротивление воздуха ÷k²: на новой максималке оно как у обычного тягача на 140
        txt = _scale(txt, "air_resistance", 1.0 / (top_k * top_k))
    return txt


def _transmissions(fs, k: float):
    """Максималка ×k: передаточное число моста ÷k во всех коробках (на каждой передаче быстрее,
    тяга на колёсах во столько же раз меньше — её возвращает «мощность»)."""
    from .map.build import _read_text
    trucks, _ = fs.listdir("def/vehicle/truck")
    for t in trucks:
        try:
            _, files = fs.listdir(f"def/vehicle/truck/{t}/transmission")
        except Exception:
            continue
        for f in files:
            if not f.endswith(".sii"):
                continue
            p = f"def/vehicle/truck/{t}/transmission/{f}"
            txt = _read_text(fs, p)
            if not re.search(r"^\s*differential_ratio:\s*[0-9.]+", txt, re.M):
                continue
            yield p, _scale(txt, "differential_ratio", 1.0 / k)


def _engines(fs, k: float):
    from .map.build import _read_text
    trucks, _ = fs.listdir("def/vehicle/truck")
    for t in trucks:
        try:
            _, files = fs.listdir(f"def/vehicle/truck/{t}/engine")
        except Exception:
            continue
        for f in files:
            if not f.endswith(".sii"):
                continue
            p = f"def/vehicle/truck/{t}/engine/{f}"
            txt = _read_text(fs, p)
            if not re.search(r"^\s*torque:\s*[0-9.]+", txt, re.M):
                continue
            txt = _scale(txt, "torque", k)
            txt = _scale(txt, "secondary_torque", k, required=False)
            yield p, txt


def _build(st: dict, game_dir: str | None = None) -> Path:
    with _BUILD_LOCK:
        return _build_locked(st, game_dir)


def _build_locked(st: dict, game_dir: str | None = None) -> Path:
    st = {**DEFAULTS, **st}
    fs = _fs(game_dir)
    manifest = """SiiNunit
{
mod_package : .ap_mod
{
	package_version: "2.0"
	display_name: "Автопилот: деньги, мощность, руль"
	author: "ETS2 Autopilot"
	category[]: "economy"
	category[]: "physics"
	compatible_versions[]: "1.62.*"
	description_file: "description.txt"
}
}
"""
    desc = ("Мод программы-автопилота. Настройки меняются в её меню (Insert → Сервис) и действуют "
            "со следующего запуска игры.\nСейчас: " + describe(st) + "\n")
    MOD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MOD_FILE.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.sii", manifest)
        z.writestr("description.txt", desc)
        z.writestr("autopilot_mod.json", json.dumps(st, ensure_ascii=False))
        if int(st["money"]) > 1:
            z.writestr("def/economy_data.sii", _economy(fs, int(st["money"])))
        if float(st["power"]) > 1.0:
            for p, txt in _engines(fs, float(st["power"])):
                z.writestr(p, txt)
        top_k = float(st.get("top", 140)) / 140.0
        if st["physics"] or st.get("stable") or abs(float(st.get("grip_k", 1.0)) - 1.0) > 1e-3 or top_k > 1.0:
            z.writestr("def/vehicle/physics.sii", _physics(fs, bool(st["physics"]), top_k, bool(st.get("stable")),
                                                           float(st.get("grip_k", 1.0))))
        if top_k > 1.0:
            for p, txt in _transmissions(fs, top_k):
                z.writestr(p, txt)
    tmp.replace(MOD_FILE)                      # игра держит файл — PermissionError
    for old in OLD_FILES:
        try:
            old.unlink(missing_ok=True)
        except OSError:
            pass
    return MOD_FILE
