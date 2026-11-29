"""Проверка меню на телефоне и вспомогательного экрана без игры: поддельный автопилот.

    .venv\\Scripts\\python.exe tools\\remote_demo.py [--lan] [--port 47990] [--snap ПАПКА]

Настройки — в памяти (config.json не трогается), мод игры и ремонт — понарошку.
--lan   — слушать всю домашнюю сеть (иначе только 127.0.0.1)
--snap  — окна ставятся за краем экрана и снимаются в PNG (панель, вопрос, меню «Телефон», QR)
Ссылка печатается в консоль; stop.txt в папке --snap — выйти.
"""
from __future__ import annotations

import math
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

args = sys.argv[1:]
SNAP = Path(args[args.index("--snap") + 1]) if "--snap" in args else None
PORT = int(args[args.index("--port") + 1]) if "--port" in args else 47990
OFFX = 0                                      # «второй монитор» — поверх первого, но невидимый (см. ниже)
if SNAP:
    os.environ["ETS2AP_FAKE_MONITORS"] = f"0,0,1920,1080;{OFFX},0,1920,1080"

import tkinter as tk                          # noqa: E402

from autopilot import actions                 # noqa: E402
from autopilot import menu as M               # noqa: E402
from autopilot.app import FULL, OFF, STEER, Status  # noqa: E402
from autopilot.config import Config           # noqa: E402

cfg = Config()
cfg.save = lambda: None
cfg.remote_key = "demo-key-AbCdEf0123456789"
cfg.remote_port = PORT
cfg.second_screen = "да" if SNAP else ""

MOD = {"money": 1, "power": 1.0, "physics": False, "top": 140, "stable": False, "grip": False, "grip_k": 1.0}
actions.mod_get = lambda key: MOD[key]


def _mod_set(app, key, v):
    MOD[key] = v
    app.status.message = f"мод: {key} = {v} (понарошку)"


actions.mod_set = _mod_set
actions.repair = lambda app, to_road=False: setattr(app.status, "message",
                                                    "понарошку: " + ("на дорогу" if to_road else "ремонт"))


class FakeApp:
    def __init__(self):
        self.cfg = cfg
        self.status = Status(max_kmh=90)
        self.status.game = True
        self.status.device_active = True
        self.status.message = "готов"
        self.mode = OFF
        self.mode_request = None
        self.ctl = SimpleNamespace(cfg=SimpleNamespace(max_speed_kmh=90.0, overspeed_kmh=0.0, lat_accel=1.5,
                                                       time_gap=2.2, truck_limit_kmh=0.0))
        self.vision = None
        self.traffic = None
        self.check_lines = []
        self.check_request = False
        self.menu_open = False
        self.menu_request = False
        self.kb = SimpleNamespace(paused=False, block=set())
        self.watch = SimpleNamespace(axis_threshold=0.08)
        self.log = []

    def set_vision(self, on):
        self.cfg.vision = on

    def _event(self, m):
        self.log.append(m)

    def show_banner(self, text, warn=False, seconds=2.5):
        self.status.banner, self.status.banner_until, self.status.banner_warn = text, time.time() + seconds, warn

    def sim(self):
        t0 = time.time()
        while True:
            s = self.status
            req, self.mode_request = self.mode_request, None
            if req is not None:
                self.mode = OFF if (req == OFF or req == self.mode) else req
                self.log.append(f"режим: {self.mode}")
                self.show_banner("Автопилот: " + self.mode if self.mode != OFF else "Автопилот выключен")
            if self.check_request:
                self.check_request = False
                self.check_lines = ["связь есть", "руль: ok", "поворотник: ok"]
            t = time.time() - t0
            s.mode = self.mode
            s.limit_kmh = 90.0
            s.target_kmh = min(self.ctl.cfg.max_speed_kmh, 90.0) if self.mode != OFF else 0.0
            s.speed_kmh = 72 + 10 * math.sin(t / 3)
            s.why = "держу знак 90" if self.mode == FULL else "рулю, газ твой" if self.mode == STEER else ""
            s.lead = "впереди машина 48 м" if int(t / 5) % 2 else ""
            s.route = "до поворота 1,2 км"
            s.max_kmh = self.ctl.cfg.max_speed_kmh
            import numpy as np
            f = np.linspace(-5, 120, 60)
            s.path_fwd, s.path_right = f, 0.0012 * f ** 2 * math.sin(t / 7)
            s.lead_m = 48.0 if s.lead else 0.0
            s.turn_ahead, s.turn_distance = 1, 70.0
            s.roll_deg = 2.5 * math.sin(t / 2)
            s.pitch_deg = 2.0
            time.sleep(0.1)


def snap_window(hwnd, path):
    """Снимок окна (даже за краем экрана) через PrintWindow."""
    import ctypes
    from ctypes import wintypes
    from PIL import Image
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    hdc = u.GetWindowDC(hwnd)
    mdc = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    g.SelectObject(mdc, bmp)
    u.PrintWindow(hwnd, mdc, 2)
    class BMI(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("a", ctypes.c_long), ("b", ctypes.c_long),
                    ("c", wintypes.DWORD), ("d", wintypes.DWORD)]
    bi = BMI(ctypes.sizeof(BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    g.DeleteObject(bmp)
    g.DeleteDC(mdc)
    u.ReleaseDC(hwnd, hdc)


def main():
    app = FakeApp()
    threading.Thread(target=app.sim, daemon=True).start()
    root = tk.Tk()
    root.withdraw()
    from autopilot.remote import Remote
    rem = Remote(app, root)
    if "--lan" not in args:
        rem.host = "127.0.0.1"
    app.remote = rem
    print("сервер:", rem.start(), rem.error, flush=True)
    print("ссылка:", rem.url(), flush=True)
    print("окно настроек:", rem.local_url(), flush=True)
    (Path(__file__).resolve().parents[1] / "logs" / "_desk_url.txt").write_text(rem.local_url(), encoding="utf-8")
    missing = [it["id"] for sec in __import__("autopilot.desk", fromlist=["layout"]).layout()
               for cd in sec["cards"] for it in cd["items"] if it["t"] == "ctl" and it["id"] not in rem.by_id]
    print("нет настроек для строк:", missing, flush=True)
    app.settings_ui = None
    if "--window" in args:
        from autopilot.settings_window import SettingsUI
        app.settings_ui = SettingsUI(root, app, rem.local_url)
        app.settings_ui.prebuild()
        out = Path(__file__).resolve().parents[1] / "logs"

        def shot(step=0):
            ui = app.settings_ui
            if step == 0:
                print("окно готово:", ui.ready, "не вышло:", ui.failed, flush=True)
                t0 = time.perf_counter()
                ui.open()
                ui._t_open = t0
                root.after(1200, lambda: shot(1))
            elif step == 1:
                import ctypes
                from autopilot.settings_window import TITLE
                h = ctypes.windll.user32.FindWindowW(None, TITLE)
                print("окно:", h, flush=True)
                if h:
                    snap_window(h, out / "_desk_window.png")
                    for sec in ("driving", "service"):
                        pass
                ui.hide()
                print("спрятано", flush=True)
        root.after(9000, shot)
    if SNAP:
        SNAP.mkdir(parents=True, exist_ok=True)
        # окна невидимые (прозрачность 0), щелчки проходят сквозь них, фокус не берут — экран
        # пользователя не трогаем; PrintWindow всё равно снимает их содержимое
        M._to_front = lambda h: None
        tk.Misc.focus_force = lambda self: None
        _orig = tk.Toplevel.__init__

        def _init(self, *a, **k):
            _orig(self, *a, **k)
            self.attributes("-alpha", 0.0)
            self.update_idletasks()
            M._add_exstyle(int(self.frame(), 16), M.WS_EX_LAYERED | M.WS_EX_TRANSPARENT | M.WS_EX_NOACTIVATE
                           | M.WS_EX_TOOLWINDOW)
        tk.Toplevel.__init__ = _init
        import autopilot.overlay as ov
        ov.monitor_rect = lambda i: (OFFX, 0, 1920, 1080)
    from autopilot.panel import AskWindow, Screens
    app.screens = Screens(root, app)

    def shots():
        if not SNAP:
            return
        try:
            snap_window(app.screens.panel.hwnd, SNAP / "panel.png")
            a = AskWindow(root, app, (OFFX, 0, 1920, 1080), lambda v: print("ответ:", v))
            root.update()
            snap_window(int(a.top.frame(), 16), SNAP / "ask.png")
            a.top.destroy()
            app.screens.show_qr()
            root.update()
            snap_window(int(app.screens.qr.top.frame(), 16), SNAP / "qr.png")
            app.screens.qr.close()
            menu = M.Menu(root, app, on_exit=root.quit)
            t = time.perf_counter()
            menu.prebuild()
            print(f"сборка окна меню: {(time.perf_counter() - t) * 1000:.0f} мс", flush=True)
            t = time.perf_counter()
            menu.open()
            root.update()
            print(f"открытие: {(time.perf_counter() - t) * 1000:.0f} мс", flush=True)
            snap_window(int(menu.win.frame(), 16), SNAP / "menu_functions.png")
            menu.close()
            t = time.perf_counter()
            menu.open()
            root.update()
            print(f"повторное открытие: {(time.perf_counter() - t) * 1000:.0f} мс", flush=True)
            menu.show("phone")
            def fin():
                snap_window(int(menu.win.frame(), 16), SNAP / "menu_phone.png")
                menu.close()
                app.screens.set_enabled(False)
                print("снимки готовы", flush=True)
            root.after(1500, fin)
        except Exception:
            import traceback
            traceback.print_exc()

    root.after(6500, shots)

    def watch():
        if SNAP and (SNAP / "stop.txt").exists():
            root.quit()
            return
        root.after(500, watch)
    watch()
    root.mainloop()
    rem.stop()


if __name__ == "__main__":
    main()
