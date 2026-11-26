"""Где лежат файлы программы.

Из исходников (python -m autopilot) — всё в папке проекта, как раньше.
Установленная программа (exe из установщика) — разделено:
  * APP — то, что поставил установщик и что не меняется: модели, плагин, начальные данные;
  * HOME — %LOCALAPPDATA%\\ETS2 Autopilot: настройки, карта, журналы (туда можно писать без прав
    администратора, и обновление программы их не стирает).
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
SRC = Path(__file__).resolve().parents[1]

if FROZEN:
    APP = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    HOME = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ETS2 Autopilot"
else:
    APP = SRC
    HOME = SRC

DATA = HOME / "data"
LOGS = HOME / "logs"
CONFIG = HOME / "config.json"
MODELS = APP / "models"
PLUGIN_DLL = (APP / "plugin" / "ets2ap.dll") if FROZEN else (SRC / "plugin" / "build" / "ets2ap.dll")


def ensure_dirs() -> None:
    """Папки для записи; при первом запуске установленной программы — начальные данные из установки."""
    DATA.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    if FROZEN:
        seed = APP / "data"
        if seed.is_dir():
            for f in seed.iterdir():
                if f.is_file() and not (DATA / f.name).exists():
                    try:
                        shutil.copy2(f, DATA / f.name)
                    except OSError:
                        pass


def find_game_dir() -> str:
    """Папка ETS2 по библиотекам Steam (реестр + libraryfolders.vdf). '' — не нашли."""
    steam = []
    try:
        import winreg
        for root, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            try:
                with winreg.OpenKey(root, key) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            steam.append(Path(winreg.QueryValueEx(k, name)[0]))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    steam.append(Path(r"C:\Program Files (x86)\Steam"))
    libs = []
    for s in steam:
        libs.append(s)
        vdf = s / "steamapps" / "libraryfolders.vdf"
        try:
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace")):
                libs.append(Path(m.group(1).replace("\\\\", "\\")))
        except OSError:
            pass
    for lib in libs:
        d = lib / "steamapps" / "common" / "Euro Truck Simulator 2"
        if (d / "bin" / "win_x64").is_dir():
            return str(d)
    return ""
