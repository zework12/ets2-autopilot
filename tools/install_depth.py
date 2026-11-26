"""Поставить (или убрать) ReShade + дополнение глубины в папку игры.

    python -m tools.install_depth <путь к ReShade64.dll>    — поставить
    python -m tools.install_depth --remove                   — убрать (вернуть игру как было)

Меню ReShade закрыто: клавиши у него нет (KeyOverlay=0). Открыть — только временно вписав клавишу.
Кладёт в bin\\win_x64 игры: dxgi.dll (это ReShade64.dll), ReShade.ini, ReShadePreset.ini,
ap_depth.addon64 и reshade-shaders\\Shaders\\ApDepth.fx. Игра должна быть закрыта.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autopilot.config import Config  # noqa: E402

INI = """[GENERAL]
EffectSearchPaths=.\\reshade-shaders\\Shaders\\**
TextureSearchPaths=.\\reshade-shaders\\Textures\\**
PresetPath=.\\ReShadePreset.ini
PerformanceMode=1
NoReloadOnInit=0

[ADDON]
AddonPath=.\\

[INPUT]
KeyOverlay=0,0,0,0
KeyEffects=0,0,0,0

[OVERLAY]
TutorialProgress=4
ShowClock=0
ShowFPS=0
ShowFrameTime=0
ShowScreenshotMessage=0
ShowForceLoadEffectsButton=0

[SCREENSHOT]
SavePath=.\\
"""
PRESET = """Techniques=ApDepth@ApDepth.fx
TechniqueSorting=ApDepth@ApDepth.fx
"""
FILES = ["dxgi.dll", "ReShade.ini", "ReShadePreset.ini", "ap_depth.addon64", "reshade-shaders/Shaders/ApDepth.fx"]


def game_bin() -> Path:
    return Path(Config.load().game_dir) / "bin" / "win_x64"


def install(reshade_dll: Path):
    b = game_bin()
    if (b / "dxgi.dll").exists() and not (b / "ap_depth.addon64").exists():
        sys.exit(f"в {b} уже есть чужой dxgi.dll — не трогаю")
    shutil.copy2(reshade_dll, b / "dxgi.dll")
    shutil.copy2(ROOT / "depth" / "build" / "ap_depth.addon64", b / "ap_depth.addon64")
    (b / "reshade-shaders" / "Shaders").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "depth" / "ApDepth.fx", b / "reshade-shaders" / "Shaders" / "ApDepth.fx")
    (b / "ReShade.ini").write_text(INI, encoding="utf-8")
    (b / "ReShadePreset.ini").write_text(PRESET, encoding="utf-8")
    print(f"поставил ReShade и глубину в {b}")


def remove():
    b = game_bin()
    for f in FILES:
        p = b / f
        if p.exists():
            p.unlink()
    for d in (b / "reshade-shaders" / "Shaders", b / "reshade-shaders"):
        if d.exists() and not any(d.iterdir()):
            d.rmdir()
    print(f"убрал ReShade из {b}")


if __name__ == "__main__":
    if "--remove" in sys.argv:
        remove()
    else:
        install(Path(sys.argv[1]))
