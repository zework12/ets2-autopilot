"""Сборка: программа (dist\\ETS2 Autopilot\\) и установщик (dist\\ETS2-Autopilot-Setup.exe).

    .venv\\Scripts\\python.exe packaging\\build.py          всё
    .venv\\Scripts\\python.exe packaging\\build.py app      только программа
    .venv\\Scripts\\python.exe packaging\\build.py setup    только установщик (программа уже собрана)

Нужно: .venv (setup.bat) + pip install pyinstaller pystray pillow cryptography; plugin\\build\\ets2ap.dll.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PK = ROOT / "packaging"
DIST = ROOT / "dist"
WORK = ROOT / "build"
APP_DIR = DIST / "ETS2 Autopilot"


def pyinstaller(*args):
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(DIST),
           "--workpath", str(WORK / "pyi"), "--specpath", str(WORK), *args]
    subprocess.run(cmd, cwd=ROOT, check=True)


def build_app():
    sep = ";"
    data = [(ROOT / "models" / "yolox_s.onnx", "models"), (ROOT / "models" / "yolop-640-640.onnx", "models"),
            (ROOT / "plugin" / "build" / "ets2ap.dll", "plugin"), (PK / "seed" / "obstacles.json", "data")]
    args = ["--windowed", "--name", "ETS2 Autopilot", "--icon", str(PK / "icon.ico"),
            "--hidden-import", "pystray._win32", "--hidden-import", "segno", "--collect-all", "webview", "--hidden-import", "clr", "--hidden-import", "clr_loader", "--collect-binaries", "onnxruntime",
            "--exclude-module", "matplotlib", "--exclude-module", "scipy", "--exclude-module", "pandas"]
    for src, dst in data:
        if not src.exists():
            raise SystemExit(f"нет {src}")
        args += ["--add-data", f"{src}{sep}{dst}"]
    pyinstaller(*args, str(PK / "launcher.py"))
    print("программа:", APP_DIR / "ETS2 Autopilot.exe")


def build_setup():
    if not (APP_DIR / "ETS2 Autopilot.exe").exists():
        raise SystemExit("сначала программа: build.py app")
    payload = WORK / "payload.tar.xz"
    t0 = time.time()
    print("упаковываю программу (xz, пара минут)…")
    with tarfile.open(payload, "w:xz", preset=6) as tar:
        for p in sorted(APP_DIR.rglob("*")):
            if p.is_file():
                tar.add(p, arcname=str(p.relative_to(APP_DIR)))
    print(f"payload {payload.stat().st_size / 1e6:.0f} МБ за {time.time() - t0:.0f} с")
    sep = ";"
    pyinstaller("--onefile", "--windowed", "--name", "ETS2-Autopilot-Setup", "--icon", str(PK / "icon.ico"),
                "--add-data", f"{payload}{sep}.", "--add-data", f"{PK / 'icon.ico'}{sep}.",
                "--add-data", f"{ROOT / 'autopilot' / 'paths.py'}{sep}autopilot",
                "--exclude-module", "numpy", str(PK / "setup_app.py"))
    print("установщик:", DIST / "ETS2-Autopilot-Setup.exe")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("all", "app"):
        build_app()
    if what in ("all", "setup"):
        build_setup()
