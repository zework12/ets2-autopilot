"""Установщик «Автопилот ETS2» (собирается в один setup.exe, внутри — payload.tar.xz с программой).

Ставит программу без прав администратора в %LOCALAPPDATA%\\Programs\\ETS2 Autopilot, делает ярлыки,
запись «Установленные приложения» (удаление — «ETS2 Autopilot.exe --uninstall») и ставит плагин в игру.
Окно — в стиле меню автопилота: тёмное, без системной рамки, за шапку таскается.

Посмотреть окно, ничего не устанавливая: setup_app.py --preview options|progress|done|error
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tarfile
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog

APP_NAME = "Автопилот ETS2"
EXE = "ETS2 Autopilot.exe"
VERSION = "1.0.0"
REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ETS2Autopilot"
DEFAULT_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "ETS2 Autopilot"
NO_WINDOW = 0x08000000

# ---- цвета и шрифты — как в меню автопилота (autopilot/menu.py)
PANEL, SIDE, CARD, CARD_HI, EDGE, TRACK = "#14181e", "#0f1318", "#1b2129", "#252d38", "#2a313b", "#2b333d"
FG, DIM, FAINT = "#eef1f4", "#98a2ad", "#66727f"
GREEN, GREEN_DARK, RED = "#43d17a", "#1f6f43", "#ff4d4d"
BAD_BG, BAD_FG = "#2a1416", "#ffd0d0"
FONT, FONT_B, MONO = "Segoe UI", "Segoe UI Semibold", "Consolas"
BASE_W, BASE_H = 680, 520

try:                                    # чёткий текст на мониторах с масштабом 125–150%
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

K = 1.0


def P(v: float) -> int:
    return int(round(v * K))


def F(px: float, face: str = FONT):
    return (face, -max(8, int(round(px * K))))


def resource(name: str) -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / name


def rrect(c: tk.Canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


# ---------------------------------------------------------------- установка
def game_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq eurotrucks2.exe"], capture_output=True,
                             timeout=5, creationflags=NO_WINDOW).stdout
        return b"eurotrucks2.exe" in out
    except Exception:
        return False


def stop_running_app():
    subprocess.run(["taskkill", "/F", "/IM", EXE], capture_output=True, creationflags=NO_WINDOW)


def shortcut(lnk: Path, target: Path, workdir: Path, icon: Path):
    lnk.parent.mkdir(parents=True, exist_ok=True)
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
          "$s.TargetPath=$env:TGT;$s.WorkingDirectory=$env:WD;$s.IconLocation=$env:ICO;$s.Save()")
    env = {**os.environ, "LNK": str(lnk), "TGT": str(target), "WD": str(workdir), "ICO": f"{icon},0"}
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], env=env,
                   capture_output=True, creationflags=NO_WINDOW, timeout=60)


def register(dest: Path, size_kb: int):
    import winreg
    exe = dest / EXE
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as k:
        for name, val in (("DisplayName", APP_NAME), ("DisplayVersion", VERSION), ("Publisher", "zework"),
                          ("DisplayIcon", f'"{exe}"'), ("InstallLocation", str(dest)),
                          ("UninstallString", f'"{exe}" --uninstall')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, size_kb)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)


def install_plugin(dest: Path) -> str:
    sys.path.insert(0, str(resource("")))
    try:
        from autopilot.paths import find_game_dir
        game = find_game_dir()
    except Exception:
        game = ""
    if not game:
        return "Игру в Steam не нашёл — плагин поставится сам, когда программа её найдёт."
    if game_running():
        return "Игра открыта — плагин поставится сам, когда закроешь игру."
    src = dest / "_internal" / "plugin" / "ets2ap.dll"
    dst = Path(game) / "bin" / "win_x64" / "plugins" / "ets2ap.dll"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        return "Плагин поставлен в игру."
    except OSError as exc:
        return f"Плагин не поставился ({exc.strerror}) — программа поставит его сама, когда закроешь игру."


# ---------------------------------------------------------------- элементы окна
class Button(tk.Canvas):
    """Кнопка со скруглёнными углами — как в меню, но крупнее: по ней легко попасть."""

    # вид: (фон, рамка, текст, рамка под мышью, фон под мышью)
    STYLE = {"accent": (GREEN_DARK, GREEN, FG, "#7fe6a6", "#267f4e"),
             "normal": (CARD_HI, EDGE, FG, DIM, "#2d3642"),
             "ghost": (None, EDGE, DIM, DIM, CARD_HI)}

    def __init__(self, parent, text, cmd, kind="normal", bg=PANEL, min_w=0, height=44):
        self.h = P(height)
        f = F(14, FONT_B)
        self.w = max(P(min_w), tkfont.Font(root=parent, font=f).measure(text) + P(48))
        super().__init__(parent, width=self.w, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.text, self.kind, self.cmd, self.font, self.back = text, kind, cmd, f, bg
        self.hover = self.down = False
        self.bind("<ButtonPress-1>", lambda e: self._set(down=True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, down=False))
        self.draw()

    def _set(self, hover=None, down=None):
        if hover is not None:
            self.hover = hover
        if down is not None:
            self.down = down
        self.draw()

    def _release(self, e):
        fire = self.down and 0 <= e.x <= self.w and 0 <= e.y <= self.h
        self._set(down=False)
        if fire:
            self.cmd()

    def draw(self):
        fill, edge, fg, edge_hi, fill_hi = self.STYLE[self.kind]
        fill = fill or self.back
        self.delete("all")
        rrect(self, 1, 1, self.w - 1, self.h - 1, P(11), fill=fill_hi if self.hover else fill,
              outline=edge_hi if self.hover else edge)
        self.create_text(self.w // 2, self.h // 2 + (1 if self.down else 0), text=self.text,
                         fill=FG if self.hover else fg, font=self.font)


class Switch(tk.Canvas):
    def __init__(self, parent, var: tk.BooleanVar, bg=CARD):
        self.w, self.h = P(50), P(28)
        super().__init__(parent, width=self.w, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.var = var
        self.bind("<Button-1>", lambda e: self.toggle())
        self.draw()

    def toggle(self):
        self.var.set(not self.var.get())
        self.draw()

    def draw(self):
        on = bool(self.var.get())
        w, h = self.w, self.h
        self.delete("all")
        rrect(self, 1, 1, w - 1, h - 1, h // 2 - 1, fill=GREEN if on else TRACK, outline="")
        r = h // 2 - P(4)
        cx = w - h // 2 if on else h // 2
        self.create_oval(cx - r, h // 2 - r, cx + r, h // 2 + r, fill=FG if on else DIM, outline="")


class Card(tk.Canvas):
    """Скруглённая карточка; содержимое — в .body, высота подстраивается сама."""

    def __init__(self, parent, width, bg=PANEL, fill=CARD, pady=14):
        super().__init__(parent, width=width, height=P(40), bg=bg, highlightthickness=0, bd=0)
        self.w, self.fill = width, fill
        self.padx, self.pady = P(18), P(pady)
        self.inner_w = width - 2 * self.padx
        self.body = tk.Frame(self, bg=fill)
        self.create_window(self.padx, self.pady, window=self.body, anchor="nw", width=self.inner_w)
        self.body.bind("<Configure>", lambda e: self.fit())
        self.drawn = None

    def fit(self):
        h = self.body.winfo_reqheight() + 2 * self.pady
        if h == self.drawn:
            return
        self.drawn = h
        self.config(height=h)
        self.delete("bg")
        rrect(self, 1, 1, self.w - 1, h - 1, P(14), fill=self.fill, outline=EDGE, tags="bg")
        self.tag_lower("bg")


def label(parent, text, fg=FG, size=13, bold=False, bg=CARD, **kw):
    kw.setdefault("anchor", "w")
    kw.setdefault("justify", "left")
    kw.setdefault("font", F(size, FONT_B if bold else FONT))
    return tk.Label(parent, text=text, bg=bg, fg=fg, bd=0, padx=0, pady=0, highlightthickness=0, **kw)


class Progress(tk.Canvas):
    def __init__(self, parent, width, bg=CARD):
        self.w, self.h = width, P(12)
        super().__init__(parent, width=width, height=self.h, bg=bg, highlightthickness=0, bd=0)
        self.set(0.0)

    def set(self, frac):
        self.delete("all")
        rrect(self, 0, 0, self.w, self.h, self.h // 2, fill=TRACK, outline="")
        x = max(self.h, int(self.w * max(0.0, min(1.0, frac))))
        if frac > 0:
            rrect(self, 0, 0, x, self.h, self.h // 2, fill=GREEN, outline="")


def badge(parent, kind, bg=PANEL, size=52):
    """Круглый значок итога: галочка (ok) или крестик (bad)."""
    d = P(size)
    c = tk.Canvas(parent, width=d + 2, height=d + 2, bg=bg, highlightthickness=0, bd=0)
    r = d / 2
    lw = max(3, P(3.5))
    if kind == "ok":
        c.create_oval(1, 1, d, d, fill=GREEN_DARK, outline=GREEN, width=max(2, P(2)))
        c.create_line(r * 0.56, r * 1.04, r * 0.88, r * 1.36, r * 1.48, r * 0.70, fill=FG, width=lw,
                      capstyle="round", joinstyle="round")
    else:
        c.create_oval(1, 1, d, d, fill=BAD_BG, outline=RED, width=max(2, P(2)))
        k = r * 0.36
        c.create_line(r - k, r - k, r + k, r + k, fill=BAD_FG, width=lw, capstyle="round")
        c.create_line(r - k, r + k, r + k, r - k, fill=BAD_FG, width=lw, capstyle="round")
    return c


# ---------------------------------------------------------------- окно
class Setup:
    def __init__(self, preview: str | None = None):
        global K
        self.preview = preview                  # предпросмотр страницы: ничего не ставится
        self.root = tk.Tk()
        r = self.root
        try:
            K = max(1.0, min(2.0, float(r.winfo_fpixels("1i")) / 96.0))
        except Exception:
            K = 1.0
        K = min(K, max(0.8, (r.winfo_screenheight() - 80) / BASE_H))      # окно целиком влезает в экран
        self.W, self.H = P(BASE_W), P(BASE_H)
        self.PAD = P(28)
        self.cw = self.W - 2 - 2 * self.PAD
        r.title(f"{APP_NAME} — установка")
        r.overrideredirect(True)
        r.configure(bg=EDGE)
        r.geometry(f"{self.W}x{self.H}+{(r.winfo_screenwidth() - self.W) // 2}+{(r.winfo_screenheight() - self.H) // 3}")
        try:
            r.iconbitmap(str(resource("icon.ico")))
        except Exception:
            pass
        r.after(10, self._taskbar)
        self.inner = tk.Frame(r, bg=PANEL)
        self.inner.pack(fill="both", expand=True, padx=1, pady=1)
        self.title = "Установка"
        self.closable = True
        self.primary = None
        self.header = tk.Canvas(self.inner, width=self.W - 2, height=P(64), bg=PANEL, highlightthickness=0, bd=0)
        self.header.pack(side="top")
        self.header.bind("<Button-1>", self._press)
        self.header.bind("<B1-Motion>", self._move)
        self.header.bind("<Motion>", lambda e: self._hover_x(self._on_x(e)))
        self.header.bind("<Leave>", lambda e: self._hover_x(False))
        self.over_x = False
        self._draw_header()
        self.foot = tk.Frame(self.inner, bg=SIDE, height=P(84))
        self.foot.pack(side="bottom", fill="x")
        self.foot.pack_propagate(False)
        tk.Frame(self.inner, bg=EDGE, height=1).pack(side="bottom", fill="x")
        self.page = tk.Frame(self.inner, bg=PANEL)
        self.page.pack(side="top", fill="both", expand=True, padx=self.PAD, pady=(P(22), 0))
        self.dir = tk.StringVar(value=str(DEFAULT_DIR))
        self.desk = tk.BooleanVar(value=True)
        self.run = tk.BooleanVar(value=True)
        r.bind("<Escape>", lambda e: self._close())
        r.bind("<Return>", lambda e: self.primary and self.primary())
        if preview == "progress":
            self._start()
        elif preview == "done":
            self._page_done(DEFAULT_DIR / EXE, "Плагин поставлен в игру.")
        elif preview == "error":
            self._page_error("PermissionError(13, 'Отказано в доступе: "
                             r"C:\\Users\\User\\AppData\\Local\\Programs\\ETS2 Autopilot\\ETS2 Autopilot.exe')")
        else:
            self._page_options()

    # ---- окно без системной рамки, но в панели задач, за шапку таскается
    def _taskbar(self):
        u = ctypes.windll.user32
        hwnd = u.GetAncestor(self.root.winfo_id(), 2)
        st = u.GetWindowLongW(hwnd, -20)
        u.SetWindowLongW(hwnd, -20, (st & ~0x80) | 0x40000)          # без TOOLWINDOW, с APPWINDOW
        try:                                                         # скруглённые углы окна (Windows 11)
            val = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(val), 4)
        except Exception:
            pass
        self.root.withdraw()
        self.root.after(10, self.root.deiconify)

    def _on_x(self, e):
        return e.x >= self.W - P(60)

    def _hover_x(self, on):
        if on != self.over_x:
            self.over_x = on
            self.header.config(cursor="hand2" if on and self.closable else "")
            self._draw_header()

    def _press(self, e):
        if self._on_x(e):
            self.drag = None
            self._close()
            return
        self.drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def _move(self, e):
        if getattr(self, "drag", None):
            dx, dy = self.drag
            self.root.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")

    def _close(self):
        if self.closable:
            self.root.destroy()

    def _draw_header(self):
        c, w, h = self.header, self.W - 2, P(64)
        cy = h // 2
        c.delete("all")
        rrect(c, P(20), P(14), P(25), h - P(14), P(2), fill=GREEN, outline="")
        c.create_text(P(38), P(22), text="АВТОПИЛОТ ETS2", fill=DIM, anchor="w", font=F(11, FONT_B))
        c.create_text(P(38), P(42), text=self.title, fill=FG, anchor="w", font=F(19, FONT_B))
        x = w - P(20)
        if self.closable:
            cx, d = w - P(32), P(6)
            xc = FG if self.over_x else DIM
            if self.over_x:
                rrect(c, cx - P(18), cy - P(18), cx + P(18), cy + P(18), P(9), fill=CARD_HI, outline="")
            c.create_line(cx - d, cy - d, cx + d, cy + d, fill=xc, width=max(2, P(2)), capstyle="round")
            c.create_line(cx - d, cy + d, cx + d, cy - d, fill=xc, width=max(2, P(2)), capstyle="round")
            x = w - P(64)
        # плашка версии — как плашки состояния в меню
        f1, f2 = F(12), F(12, FONT_B)
        wc = tkfont.Font(root=c, font=f1).measure("версия ")
        wv = tkfont.Font(root=c, font=f2).measure(VERSION)
        ch = P(28)
        x1 = x - (P(12) + P(16) + wc + wv + P(13))
        rrect(c, x1, cy - ch // 2, x, cy + ch // 2, ch // 2, fill=CARD, outline=EDGE)
        dx = x1 + P(12)
        c.create_oval(dx, cy - P(4), dx + P(8), cy + P(4), fill=GREEN, outline="")
        c.create_text(dx + P(16), cy, text="версия", fill=DIM, anchor="w", font=f1)
        c.create_text(dx + P(16) + wc, cy, text=VERSION, fill=FG, anchor="w", font=f2)
        c.create_line(0, h - 1, w, h - 1, fill=EDGE)

    def _set_title(self, title, closable=True):
        self.title, self.closable = title, closable
        self._draw_header()

    def _clear(self):
        self.primary = None
        for fr in (self.page, self.foot):
            for ch in fr.winfo_children():
                ch.destroy()

    def _section(self, text, top=0):
        label(self.page, text.upper(), fg=FAINT, size=11, bold=True, bg=PANEL).pack(anchor="w", padx=P(4),
                                                                                    pady=(P(top), P(8)))

    def _buttons(self, *specs):
        """Кнопки подвала справа налево: (текст, действие, вид). Первая — главная, она же на Enter."""
        for i, (text, cmd, kind) in enumerate(specs):
            Button(self.foot, text, cmd, kind=kind, bg=SIDE, min_w=168 if i == 0 else 120).pack(
                side="right", padx=(0, self.PAD if i == 0 else P(12)))
        self.primary = specs[0][1]

    def _note(self, text):
        label(self.foot, text, fg=FAINT, size=12, bg=SIDE).pack(side="left", padx=self.PAD)

    # ---- шаг 1: куда и что
    def _page_options(self):
        self._clear()
        self._set_title("Установка")
        cw = self.cw
        label(self.page, "Автопилот для Euro Truck Simulator 2 (1.62, одиночная игра): держит полосу, ведёт "
                         "по маршруту и сам тормозит за машинами.", fg=DIM, size=13, bg=PANEL,
              wraplength=cw - P(8)).pack(anchor="w", padx=P(4))
        self._section("Папка программы", top=20)
        card = Card(self.page, cw)
        card.pack(anchor="w")
        row = card.body
        Button(row, "Обзор…", self._browse, bg=CARD, height=40).pack(side="right", padx=(P(12), 0))
        self.field = tk.Frame(row, bg=SIDE, highlightthickness=1, highlightbackground=EDGE, highlightcolor=GREEN)
        self.field.pack(side="left", fill="x", expand=True)
        ent = tk.Entry(self.field, textvariable=self.dir, bg=SIDE, fg=FG, insertbackground=FG, relief="flat", bd=0,
                       selectbackground=GREEN_DARK, selectforeground=FG, font=F(13))
        ent.pack(fill="x", padx=P(12), ipady=P(9))
        self._section("Параметры", top=20)
        card2 = Card(self.page, cw, pady=6)
        card2.pack(anchor="w")
        rows = ((self.desk, "Ярлык на рабочем столе", "В меню «Пуск» ярлык появится в любом случае"),
                (self.run, "Запустить после установки", "Сразу откроется меню автопилота"))
        for i, (var, text, sub) in enumerate(rows):
            if i:
                tk.Frame(card2.body, bg=EDGE, height=1).pack(fill="x")
            line = tk.Frame(card2.body, bg=CARD, cursor="hand2")
            line.pack(fill="x")
            sw = Switch(line, var)
            sw.pack(side="right", pady=P(14))
            txt = tk.Frame(line, bg=CARD)
            txt.pack(side="left", pady=P(10))
            head = label(txt, text, size=14)
            head.pack(anchor="w")
            hint = label(txt, sub, fg=DIM, size=12)
            hint.pack(anchor="w", pady=(P(2), 0))
            for wdg in (line, txt, head, hint):                 # вся строка — одна большая кнопка
                wdg.bind("<Button-1>", lambda e, s=sw: s.toggle())
        self._note("Права администратора не нужны.\nНастройки и карта сохранятся при обновлении.")
        self._buttons(("Установить", self._start, "accent"), ("Отмена", self._close, "ghost"))

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.dir.get(), parent=self.root)
        if d:
            p = Path(d)
            self.dir.set(str(p if p.name == "ETS2 Autopilot" else p / "ETS2 Autopilot"))

    # ---- шаг 2: распаковка
    def _start(self):
        if not self.dir.get().strip():
            self.field.config(highlightbackground=RED)
            return
        self._clear()
        self._set_title("Устанавливаю…", closable=False)
        tk.Frame(self.page, bg=PANEL, height=P(46)).pack()
        card = Card(self.page, self.cw, pady=22)
        card.pack(anchor="w")
        top = tk.Frame(card.body, bg=CARD)
        top.pack(fill="x")
        self.pct = label(top, "0%", size=30, bold=True)
        self.pct.pack(side="right")
        self.msg = label(top, "Готовлю…", size=15, bold=True)
        self.msg.pack(side="left", anchor="s", pady=(0, P(6)))
        self.bar = Progress(card.body, card.inner_w)
        self.bar.pack(anchor="w", pady=(P(14), P(16)))
        label(card.body, "КУДА", fg=FAINT, size=11, bold=True).pack(anchor="w")
        label(card.body, self.dir.get(), fg=DIM, size=12, wraplength=card.inner_w).pack(anchor="w", pady=(P(2), 0))
        self._note("Не закрывай окно — обычно это меньше минуты.")
        if self.preview:
            self._fake(0.0)
        else:
            threading.Thread(target=self._work, daemon=True).start()

    def _fake(self, frac):
        """Предпросмотр: полоса едет сама, ничего не ставится."""
        if frac >= 1.0:
            self._say("Готово", 1.0)
            self.root.after(400, self._page_done, Path(self.dir.get()) / EXE, "Плагин поставлен в игру.")
            return
        text = "Закрываю запущенный автопилот…" if frac < 0.04 else (
            "Распаковываю программу…" if frac < 0.95 else "Ярлыки и плагин…")
        self._say(text, frac)
        self.root.after(40, self._fake, frac + 0.012)

    def _ui(self, fn, *a):
        self.root.after(0, lambda: fn(*a))

    def _say(self, text, frac=None):
        def f():
            self.msg.config(text=text)
            if frac is not None:
                self.bar.set(frac)
                self.pct.config(text=f"{int(frac * 100)}%")
        self.root.after(0, f)

    def _work(self):
        try:
            dest = Path(self.dir.get())
            self._say("Закрываю запущенный автопилот…", 0.0)
            stop_running_app()
            dest.mkdir(parents=True, exist_ok=True)
            with tarfile.open(resource("payload.tar.xz"), "r:xz") as tar:
                members = tar.getmembers()
                total = sum(m.size for m in members) or 1
                done = 0
                for i, m in enumerate(members):
                    tar.extract(m, dest, filter="data")
                    done += m.size
                    if i % 8 == 0:
                        self._say("Распаковываю программу…", 0.95 * done / total)
            exe = dest / EXE
            self._say("Ярлыки и плагин…", 0.97)
            start_menu = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            shortcut(start_menu / f"{APP_NAME}.lnk", exe, dest, exe)
            if self.desk.get():
                shortcut(Path(os.environ["USERPROFILE"]) / "Desktop" / f"{APP_NAME}.lnk", exe, dest, exe)
            register(dest, total // 1024)
            plug = install_plugin(dest)
            self._say("Готово", 1.0)
            self._ui(self._page_done, exe, plug)
        except Exception as exc:
            self._ui(self._page_error, repr(exc))

    # ---- шаг 3: готово
    def _result_head(self, kind, title, sub):
        top = tk.Frame(self.page, bg=PANEL)
        top.pack(anchor="w", pady=(P(2), P(22)))
        badge(top, kind).pack(side="left")
        txt = tk.Frame(top, bg=PANEL)
        txt.pack(side="left", padx=(P(16), 0))
        label(txt, title, size=20, bold=True, bg=PANEL).pack(anchor="w")
        label(txt, sub, fg=DIM, size=13, bg=PANEL).pack(anchor="w", pady=(P(2), 0))

    def _page_done(self, exe: Path, plug: str):
        self._clear()
        self._set_title("Готово")
        self._result_head("ok", "Автопилот установлен",
                          "Ярлык — в меню «Пуск»" + (" и на рабочем столе." if self.desk.get() else "."))
        self._section("Что дальше")
        card = Card(self.page, self.cw, pady=8)
        card.pack(anchor="w")
        steps = (plug,
                 "При первом запуске игра спросит про «расширенные возможности SDK» — нажми ОК.",
                 "Меню автопилота — Insert, вкл/выкл — F8. Значок программы — у часов.")
        d = P(26)
        for i, t in enumerate(steps):
            if i:
                tk.Frame(card.body, bg=EDGE, height=1).pack(fill="x")
            line = tk.Frame(card.body, bg=CARD)
            line.pack(fill="x", pady=P(11))
            n = tk.Canvas(line, width=d, height=d, bg=CARD, highlightthickness=0, bd=0)
            n.create_oval(1, 1, d - 1, d - 1, fill=CARD_HI, outline=EDGE)
            n.create_text(d // 2, d // 2, text=str(i + 1), fill=GREEN, font=F(12, FONT_B))
            n.pack(side="left", anchor="n")
            label(line, t, size=13, wraplength=card.inner_w - P(44)).pack(side="left", padx=(P(14), 0))

        def finish():
            if self.run.get() and not self.preview:
                subprocess.Popen([str(exe), "--menu"], cwd=str(exe.parent), creationflags=0x00000008)
            self.root.destroy()
        if self.run.get():
            self._buttons(("Запустить", finish, "accent"), ("Закрыть", self.root.destroy, "ghost"))
        else:
            self._buttons(("Закрыть", finish, "accent"))

    def _page_error(self, err: str):
        self._clear()
        self._set_title("Не получилось")
        self._result_head("bad", "Установка не удалась", "Закрой игру и автопилот, потом попробуй ещё раз.")
        self._section("Что случилось")
        card = Card(self.page, self.cw, fill=SIDE)
        card.pack(anchor="w")
        shown = err if len(err) <= 420 else err[:420] + "…"
        label(card.body, shown, fg=DIM, bg=SIDE, wraplength=card.inner_w, font=F(12, MONO)).pack(anchor="w")

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(err)
            done.config(text="Скопировано")
        self._buttons(("Попробовать снова", self._page_options, "accent"), ("Закрыть", self.root.destroy, "ghost"),
                      ("Скопировать", copy, "ghost"))
        done = label(self.foot, "", fg=FAINT, size=12, bg=SIDE)
        done.pack(side="left", padx=self.PAD)


if __name__ == "__main__":
    mode = None
    if "--preview" in sys.argv:
        i = sys.argv.index("--preview")
        mode = sys.argv[i + 1] if len(sys.argv) > i + 1 else "options"
        if mode not in ("options", "progress", "done", "error"):
            sys.exit("--preview options|progress|done|error")
    Setup(preview=mode).root.mainloop()
