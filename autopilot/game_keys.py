"""Какие клавиши заняты в игре: читаем controls.sii профиля (последнего, в котором играли).

Учитываем только клавиши без модификаторов и только действия, нужные в поездке, —
отладку, редактирование текста и альбом пропускаем.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

DOCS = Path.home() / "Documents" / "Euro Truck Simulator 2"

# имена клавиш игры → наши (как в app.VK)
_NAME = {"space": "SPACE", "enter": "ENTER", "tab": "TAB", "backspace": "BACKSPACE", "esc": "ESC",
         "larrow": "LEFT", "rarrow": "RIGHT", "uarrow": "UP", "darrow": "DOWN", "pgup": "PAGEUP",
         "pgdn": "PAGEDOWN", "home": "HOME", "end": "END", "ins": "INSERT", "del": "DELETE", "pause": "PAUSE",
         "scrollock": "SCROLL", "semicolon": "SEMICOLON", "apostrophe": "QUOTE", "equal": "PLUS",
         "grave": "TILDE", "lbracket": "LBRACKET", "rbracket": "RBRACKET", "numplus": "ADD",
         "numminus": "SUBTRACT", "nummultiply": "MULTIPLY", "numslash": "DIVIDE", "numperiod": "DECIMAL",
         "comma": "COMMA", "period": "PERIOD", "slash": "SLASH", "minus": "MINUS", "backslash": "BACKSLASH"}
for _i in range(10):
    _NAME[f"key{_i}"] = str(_i)
    _NAME[f"num{_i}"] = f"NUMPAD{_i}"
for _i in range(1, 25):
    _NAME[f"f{_i}"] = f"F{_i}"

_SKIP_PREFIX = ("dbg", "album_", "wnd", "grading", "repcam", "camsave", "bugrep", "ui_", "j_", "scroll", "joy_",
                "shortcut_", "trs_", "mapzoom", "menu")
_SKIP = {"page_up", "page_down", "delete_c", "line_sta", "line_end", "insert", "copy", "paste", "cut", "select",
         "selectalt", "selectfcs", "back", "skip", "quit", "scrol_up", "scrol_dwn", "headreset", "activate"}

# понятные названия частых действий
_TITLES = {"screenshot": "скриншот", "radionext": "радио: следующая", "radioprev": "радио: предыдущая",
           "services": "службы", "showmirrors": "зеркала", "showhud": "интерфейс", "adjuster": "регулировки",
           "advmouse": "навигатор", "advzoomout": "маршрут", "advoptions": "меню навигатора",
           "parkingbrake": "ручник", "engine": "двигатель", "gearup": "передача вверх",
           "geardown": "передача вниз", "lblinker": "левый поворотник", "rblinker": "правый поворотник",
           "hazard": "аварийка", "cruectrl": "круиз-контроль", "light": "фары", "hblight": "дальний свет",
           "horn": "сигнал", "wipers": "дворники", "quickpark": "быстрая парковка", "trailer": "прицеп",
           "beacon": "маячки", "camera1": "камера 1", "camera2": "камера 2", "camera3": "камера 3",
           "camera4": "камера 4", "camera5": "камера 5", "camera6": "камера 6", "camera7": "камера 7",
           "camera8": "камера 8", "left": "руль влево", "right": "руль вправо", "forward": "газ",
           "backward": "тормоз", "dforward": "газ", "dbackward": "тормоз", "dsteering": "руль",
           "retarderup": "ретардер +", "retarderdown": "ретардер −", "infotainment": "мультимедиа"}

_MIX = re.compile(r'"mix (\w+) `(.*)`"')
_PLAIN = re.compile(r"(?<!\w)keyboard\.(\w+)\?")


def _controls_file() -> Path | None:
    files = list(DOCS.glob("steam_profiles/*/controls.sii")) + list(DOCS.glob("profiles/*/controls.sii"))
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


@lru_cache(maxsize=1)
def _load(path: str, mtime: float) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _MIX.search(line)
        if not m:
            continue
        mix, expr = m.group(1), m.group(2)
        if mix in _SKIP or mix.startswith(_SKIP_PREFIX):
            continue
        # части с модификатором ctrl/alt/shift — это другие сочетания, не просто клавиша
        expr = re.sub(r"modifier\((?!no_modifier)\w+,[^)]*\)", "", expr)
        for key in _PLAIN.findall(expr):
            name = _NAME.get(key, key.upper() if len(key) == 1 else None)
            if name:
                title = _TITLES.get(mix, mix)
                lst = out.setdefault(name, [])
                if title not in lst:
                    lst.append(title)
    return out


def bindings() -> dict[str, list[str]]:
    """{наша клавиша: [действия в игре]} — пусто, если профиль не нашёлся."""
    try:
        f = _controls_file()
        if f is None:
            return {}
        return _load(str(f), f.stat().st_mtime)
    except OSError:
        return {}


def conflict(name: str) -> str:
    """Что делает эта клавиша в игре ('' — свободна)."""
    acts = bindings().get((name or "").upper(), [])
    return ", ".join(acts[:3])
