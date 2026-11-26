"""Мод «Деньги»: один файл в папке модов игры, множитель дохода выбирается в меню автопилота.

Доход за заказы игра берёт из def/economy_data.sii при запуске. Мод подменяет этот файл: берём
оригинал из архивов игры и умножаем коэффициенты дохода (биржа грузов, быстрые заказы, нанятые
водители) и фиксированную доплату за заказ. Новый множитель действует со следующего запуска игры.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

MOD_DIR = Path.home() / "Documents" / "Euro Truck Simulator 2" / "mod"
MOD_FILE = MOD_DIR / "money_autopilot.scs"
KEYS = ("revenue_coef_per_km", "cargo_market_revenue_coef_per_km", "driver_revenue_coef_per_km",
        "driver_cargo_market_revenue_coef_per_km", "fixed_revenue")
CHOICES = (1, 2, 5, 10)


def _original(game_dir: str | None = None) -> str:
    from .map.build import DEFAULT_GAME, _read_text
    from .scs.hashfs import GameFs
    return _read_text(GameFs(game_dir or DEFAULT_GAME), "def/economy_data.sii")


def current() -> int:
    """Какой множитель сейчас записан в мод (1 — мода нет)."""
    try:
        with zipfile.ZipFile(MOD_FILE) as z:
            txt = z.read("manifest.sii").decode("utf-8")
        m = re.search(r'display_name:\s*"Деньги x(\d+)"', txt)
        return int(m.group(1)) if m else 1
    except Exception:
        return 1


from .paths import DATA as _DATA
PENDING = _DATA / "money_pending.txt"


def apply_pending() -> str:
    """Если в прошлый раз игра держала файл мода — записать сейчас. → что сделано ('' — нечего)."""
    try:
        mult = int(PENDING.read_text().strip())
    except Exception:
        return ""
    try:
        build(mult)
        PENDING.unlink(missing_ok=True)
        return f"мод «Деньги» ×{mult} записан"
    except PermissionError:
        return ""


def build(mult: int, game_dir: str | None = None) -> Path:
    """Записать мод с этим множителем. mult=1 — мод убирается из папки модов.
    Если игра держит файл (мод включён и игра запущена) — PermissionError; желаемое запоминается
    и записывается при следующем запуске программы."""
    try:
        return _build(mult, game_dir)
    except PermissionError:
        PENDING.parent.mkdir(parents=True, exist_ok=True)
        PENDING.write_text(str(int(mult)))
        raise


def _build(mult: int, game_dir: str | None = None) -> Path:
    if mult <= 1:
        if MOD_FILE.exists():
            MOD_FILE.unlink()
        return MOD_FILE
    src = _original(game_dir)
    txt = src
    for k in KEYS:
        txt, n = re.subn(rf"(^\s*{k}:\s*)([0-9.]+)", lambda mo: f"{mo.group(1)}{float(mo.group(2)) * mult:g}",
                         txt, count=1, flags=re.M)
        if n != 1:
            raise RuntimeError(f"в economy_data.sii нет {k} — версия игры другая?")
    manifest = f"""SiiNunit
{{
mod_package : .money_autopilot
{{
	package_version: "1.0"
	display_name: "Деньги x{mult}"
	author: "ETS2 Autopilot"
	category[]: "economy"
	compatible_versions[]: "1.62.*"
	description_file: "description.txt"
}}
}}
"""
    desc = (f"Доход за заказы x{mult}: биржа грузов, быстрые заказы, нанятые водители.\n"
            "Множитель меняется в меню автопилота (Insert → Сервис), действует со следующего запуска игры.\n")
    MOD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MOD_FILE.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.sii", manifest)
        z.writestr("description.txt", desc)
        z.writestr("def/economy_data.sii", txt)
    tmp.replace(MOD_FILE)
    return MOD_FILE
