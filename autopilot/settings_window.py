"""Окно настроек — обычное окно программы на движке WebView2 (pywebview), страница desk_page.py.

Окно живёт в своём процессе (pywebview должен владеть главным потоком, а он у программы занят Tk):
  ETS2 Autopilot.exe --settings-window <адрес>      (из исходников: python -m autopilot --settings-window …)
Процесс запускается сразу после старта программы, окно грузится спрятанным — Insert показывает уже
готовое окно. Команды — строками в stdin: show, hide, nav <адрес>, quit. В stdout окно пишет ready / hidden.
Крестик окна только прячет его. Закрылась программа — у окна закрывается stdin, и оно выходит само.

Если WebView2 или pywebview недоступны, SettingsUI открывает прежнее меню на Tk (menu.py).
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time

TITLE = "Автопилот ETS2 — настройки"
PANEL = "#14181e"


# ---------------------------------------------------------------- процесс окна
def child_main(url: str):
    import webview
    from .paths import HOME

    def out(msg):
        try:
            print(msg, flush=True)
        except Exception:
            pass

    w, h = 1080, 780
    pos = {}
    if os.environ.get("ETS2AP_WIN_POS"):                # для проверок: окно за краем экрана, без фокуса
        x, y = (int(v) for v in os.environ["ETS2AP_WIN_POS"].split(","))
        pos = {"x": x, "y": y}
    win = webview.create_window(TITLE, url, width=w, height=h, min_size=(900, 620), hidden=True,
                                background_color=PANEL, text_select=False, **pos)
    state = {"hwnd": 0}

    def hwnd():
        if not state["hwnd"]:
            u = ctypes.windll.user32
            pid = os.getpid()
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def cb(h_, _):
                p = ctypes.c_ulong()
                u.GetWindowThreadProcessId(ctypes.c_void_p(h_), ctypes.byref(p))
                if p.value == pid:
                    buf = ctypes.create_unicode_buffer(256)
                    u.GetWindowTextW(ctypes.c_void_p(h_), buf, 256)
                    if buf.value == TITLE:
                        found.append(h_)
                return True
            u.EnumWindows(cb, 0)
            state["hwnd"] = found[0] if found else 0
            if state["hwnd"]:
                try:                               # тёмная рамка окна, как сама страница
                    val = ctypes.c_int(1)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(state["hwnd"]), 20,
                                                              ctypes.byref(val), 4)
                except Exception:
                    pass
        return state["hwnd"]

    def closing():
        win.hide()
        out("hidden")
        return False                               # крестик только прячет окно

    win.events.closing += closing

    def front():
        h_ = hwnd()
        if not h_ or pos:
            return
        u = ctypes.windll.user32
        if u.IsIconic(ctypes.c_void_p(h_)):
            u.ShowWindow(ctypes.c_void_p(h_), 9)                       # SW_RESTORE
        u.SetForegroundWindow(ctypes.c_void_p(h_))

    def reader():
        for line in sys.stdin:
            cmd = line.strip()
            try:
                if cmd == "show":
                    win.show()
                    front()
                    out("shown")
                elif cmd == "hide":
                    win.hide()
                    out("hidden")
                elif cmd.startswith("nav "):
                    win.load_url(cmd[4:])
                elif cmd == "quit":
                    break
            except Exception as exc:
                out(f"error {exc!r}")
        try:
            win.destroy()
        except Exception:
            pass
        os._exit(0)

    def started():
        hwnd()
        out("ready")
        threading.Thread(target=reader, daemon=True).start()

    storage = HOME / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    webview.start(started, gui="edgechromium", private_mode=False, storage_path=str(storage))


# ---------------------------------------------------------------- сторона программы
class SettingsUI:
    """Открыть / спрятать окно настроек. Если окно на WebView2 не поднялось — прежнее меню на Tk."""

    def __init__(self, root, app, url_fn):
        self.root, self.app, self.url_fn = root, app, url_fn
        self.proc: subprocess.Popen | None = None
        self.ready = False
        self.shown = False
        self.failed = False
        self.menu = None                       # запасное меню на Tk
        self._t0 = 0.0
        self._lock = threading.Lock()
        root.after(200, self._poll)

    # ---- процесс
    def start(self):
        if self.failed or (self.proc is not None and self.proc.poll() is None):
            return
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--settings-window", self.url_fn()]
            cwd = None
        else:
            from .paths import SRC
            cmd = [sys.executable, "-m", "autopilot", "--settings-window", self.url_fn()]
            cwd = str(SRC)
        try:
            self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, creationflags=0x08000000, bufsize=0)
        except OSError:
            self._fail()
            return
        self.ready = False
        self._t0 = time.time()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line == "ready":
                self.ready = True
            elif line == "hidden":
                self.shown = False
            elif line == "shown":
                self.shown = True

    def _send(self, cmd: str) -> bool:
        p = self.proc
        if p is None or p.poll() is not None:
            return False
        try:
            with self._lock:
                p.stdin.write((cmd + "\n").encode("utf-8"))
                p.stdin.flush()
            return True
        except OSError:
            return False

    def _fail(self):
        self.failed = True
        print("окно настроек на WebView2 не запустилось — открываю меню на Tk")

    def _tk_menu(self):
        if self.menu is None:
            from .menu import Menu
            self.menu = Menu(self.root, self.app, on_exit=self.root.quit)
        return self.menu

    # ---- команды
    def prebuild(self):
        if not self.failed:
            self.start()
        else:
            self._tk_menu().prebuild()

    def open(self):
        if self.failed:
            self._tk_menu().open()
            return
        if self.proc is None or self.proc.poll() is not None:
            self.start()
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(self.proc.pid)
        except Exception:
            pass
        if self._send("show"):
            self.shown = True

    def hide(self, focus_game: bool = False):
        if self.failed:
            if self.menu is not None:
                self.menu.close()
            return
        self._send("hide")
        self.shown = False
        if focus_game:
            from .app import focus_game as _fg
            self.root.after(200, _fg)

    def toggle(self):
        if self.failed:
            self._tk_menu().toggle()
        elif self.shown:
            self.hide()
        else:
            self.open()

    def navigate(self, url: str):
        self._send("nav " + url)

    def quit(self):
        self._send("quit")

    # ---- раз в 0,2 с: клавиша меню, «меню открыто», окно поднялось ли
    def _poll(self):
        try:
            app = self.app
            if not self.failed:
                if app.menu_request:
                    app.menu_request = False
                    self.toggle()
                p = self.proc
                if p is not None and not self.ready and (p.poll() is not None or time.time() - self._t0 > 25):
                    # окно не поднялось (нет WebView2, нет .NET) — дальше прежнее меню
                    want = self.shown
                    try:
                        p.kill()
                    except Exception:
                        pass
                    self._fail()
                    if want:
                        self._tk_menu().open()
                if p is not None and p.poll() is not None and self.ready:
                    self.proc, self.ready, self.shown = None, False, False      # окно упало — поднимем заново
                # автопилот не возвращает фокус игре, пока активно окно настроек
                open_ = False
                if self.shown and p is not None:
                    fg = ctypes.windll.user32.GetForegroundWindow()
                    pid = ctypes.c_ulong()
                    ctypes.windll.user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
                    open_ = pid.value == p.pid
                app.menu_open = open_
        except Exception:
            pass
        self.root.after(200, self._poll)
