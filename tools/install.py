"""Поставить (или убрать) плагин ets2ap.dll в папку игры.

    python -m tools.install            поставить
    python -m tools.install --remove   убрать
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autopilot.config import ROOT, Config  # noqa: E402


def main():
    cfg = Config.load()
    plugins = Path(cfg.game_dir) / "bin" / "win_x64" / "plugins"
    target = plugins / "ets2ap.dll"
    if "--remove" in sys.argv:
        if target.exists():
            target.unlink()
            print(f"убрал {target}")
        else:
            print("плагина и так нет")
        return
    src = ROOT / "plugin" / "build" / "ets2ap.dll"
    if not src.exists():
        raise SystemExit("нет plugin\\build\\ets2ap.dll — сначала plugin\\build.bat")
    plugins.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, target)
    except PermissionError:
        raise SystemExit("файл занят — закрой игру и повтори")
    print(f"поставил {target}")
    print("При запуске игра спросит про «расширенные возможности SDK» — нажми OK.")


if __name__ == "__main__":
    main()
