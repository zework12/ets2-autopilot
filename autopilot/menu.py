"""Меню поверх игры (Insert). Изменения применяются сразу и сохраняются в config.json.

Устройство окна:
  * шапка — название и строка состояния (режим, связь с игрой, откуда данные о машинах);
    за шапку окно можно таскать;
  * слева — вкладки разделов, справа — раздел: карточки с настройками, прокрутка колесом;
  * внизу — подсказки про клавиши.

Во вкладке «Функции» у каждой функции выключатель и клавиша: щёлкни по клавише и нажми новую
(Esc — отмена, правая кнопка мыши — убрать).

С 27.11 меню — обычное окно программы (с рамкой, в панели задач), а не слой поверх игры: так
оно не лагает при открытии. Окно собирается один раз (заранее, после запуска) и при закрытии
только прячется — следующее открытие мгновенное. Пока окно меню активно, игра автопилот не слушает
(об этом пишет оранжевая полоса под шапкой). Клавиша меню и Esc закрывают меню.
Старый режим «без фокуса» (mousegrab.py, menu_no_focus) больше не включается.

Стиль общий с оверлеем (overlay.py): те же цвета, шрифты и скруглённые панели.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
import tkinter as tk
import tkinter.font as tkfont

from types import SimpleNamespace

from .app import FULL, OFF, STEER, VK, focus_game, key_label, vk_code, vk_name
from .config import ROOT, Config, Keys
from .paths import DATA, LOGS
from .game_keys import bindings as game_bindings
from .game_keys import conflict as game_conflict
from .mousegrab import Grab

# ---- цвета — как у оверлея
PANEL = "#14181e"        # фон окна
SIDE = "#0f1318"         # боковая колонка, поле вывода
CARD = "#1b2129"         # карточка
CARD_HI = "#252d38"      # кнопка, наведение
EDGE = "#2a313b"
TRACK = "#2b333d"
FG = "#eef1f4"
DIM = "#98a2ad"
FAINT = "#66727f"
GREEN = "#43d17a"
GREEN_DARK = "#1f6f43"
BLUE = "#4fb3ff"
ORANGE = "#ff9f2e"
RED = "#ff4d4d"
WARN_BG = "#2b2114"
PILL_BG = "#2a1416"
PILL_FG = "#ffd0d0"
MODE_COLOR = {OFF: DIM, FULL: GREEN, STEER: BLUE}

FONT = "Segoe UI"
FONT_B = "Segoe UI Semibold"
MONO = "Consolas"

MOD_HINT = 'Для полного функционала включи мод «Автопилот: деньги, мощность, руль» в менеджере модов игры (главное меню игры → «Моды» → двойной щелчок по моду → «Подтвердить изменения»). Мод собирает сама программа под твои настройки — в мастерской Steam его нет.'

# ---- размеры при масштабе 1.0 (в пикселях экрана)
BASE_W, BASE_H = 1000, 760
SIDE_W = 216

_K = 1.0                 # масштаб окна: по масштабу Windows, но не больше монитора


def P(v: float) -> int:
    return int(round(v * _K))


def F(px: float, face: str = FONT):
    """Размер в пикселях (отрицательный у tk) — как в оверлее."""
    return (face, -max(8, int(round(px * _K))))


_fonts: dict = {}


def _tw(widget, text: str, font) -> int:
    """Ширина текста в пикселях."""
    f = _fonts.get(font)
    if f is None:
        f = _fonts[font] = tkfont.Font(root=widget, font=font)
    return int(f.measure(text))


# какие клавиши можно назначить: всё, кроме левой/правой кнопки мыши и модификаторов
_SKIP = {0x01, 0x02, 0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
CAPTURE_VKS = [v for v in range(0x04, 0xFF) if v not in _SKIP]
VK_ESC = 0x1B
# такие клавиши почти наверняка заняты в игре
_GAME_KEYS = {k for k in VK if len(k) == 1} | {"SPACE", "ENTER", "TAB", "LEFT", "RIGHT", "UP", "DOWN",
                                                 "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F9", "F10", "F11",
                                                 "F12", "BACKSPACE"}

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32


def _key_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def _to_front(hwnd: int):
    """Вывести окно вперёд, даже если сейчас в фокусе игра (Windows иначе не даёт)."""
    if not hwnd:
        return
    fg = _user32.GetForegroundWindow()
    t_fg = _user32.GetWindowThreadProcessId(fg, None)
    t_me = _kernel32.GetCurrentThreadId()
    attached = t_fg and t_fg != t_me and _user32.AttachThreadInput(t_me, t_fg, True)
    try:
        _user32.ShowWindow(hwnd, 5)
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(t_me, t_fg, False)


GAME_TITLE = "Euro Truck Simulator 2"
GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = 0x80, 0x08000000, 0x8
_HIDE_CURSOR = False     # меню без фокуса: настоящий курсор над окном не показываем
POINTER_KEY = "#010203"  # «прозрачный» цвет окна-курсора


def _cur(name: str) -> str:
    return "none" if _HIDE_CURSOR else name


def _game_hwnd() -> int:
    return _user32.FindWindowW(None, GAME_TITLE) or 0


def _is_ours(hwnd: int) -> bool:
    """Окно принадлежит нашей программе."""
    if not hwnd:
        return False
    pid = ctypes.c_ulong()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == os.getpid()


def _add_exstyle(hwnd: int, bits: int):
    style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | bits)


class Pointer:
    """Свой курсор: маленькое окно со стрелкой поверх меню. Не активируется, клики идут сквозь него."""

    def __init__(self, root, x, y):
        s = P(24)
        t = tk.Toplevel(root, bg=POINTER_KEY)
        t.withdraw()
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.attributes("-transparentcolor", POINTER_KEY)
        c = tk.Canvas(t, width=s, height=s, bg=POINTER_KEY, highlightthickness=0, bd=0)
        c.pack()
        arrow = [(0, 0), (0, 17), (4, 13), (7.5, 20), (10.5, 18.5), (7, 12), (12.5, 12)]
        c.create_polygon([v * _K for pt in arrow for v in pt], fill=FG, outline="#0b0e12", width=1)
        t.geometry(f"{s}x{s}+{x + 1}+{y + 1}")
        t.deiconify()
        t.update_idletasks()
        self.top = t
        self.hwnd = _user32.GetParent(t.winfo_id()) or t.winfo_id()
        _add_exstyle(self.hwnd, WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
                     | WS_EX_TOPMOST)

    def move(self, x, y):
        # окно на пиксель правее и ниже острия: под самим остриём всегда виджет меню.
        # HWND_TOPMOST, SWP_NOSIZE | SWP_NOACTIVATE — держится поверх меню и не берёт фокус
        _user32.SetWindowPos(ctypes.c_void_p(self.hwnd), ctypes.c_void_p(-1), int(x) + 1, int(y) + 1, 0, 0,
                             0x0001 | 0x0010)

    def destroy(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass


def _round_window(hwnd: int):
    """Скруглённые углы окна (Windows 11; на старых просто ничего не будет)."""
    try:
        val = ctypes.c_int(2)                                 # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(val), 4)
    except Exception:
        pass


def _rrect(c: tk.Canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


def _lbl(parent, bg, text="", fg=FG, font=None, **kw):
    """Подпись без лишних полей."""
    kw.setdefault("anchor", "w")
    kw.setdefault("justify", "left")
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=font or F(13), bd=0, padx=0, pady=0,
                    highlightthickness=0, **kw)


# ---------------------------------------------------------------- элементы
class Switch(tk.Canvas):
    """Выключатель вкл/выкл."""

    def __init__(self, parent, get, set_, bg=CARD):
        self.w, self.h = P(46), P(26)
        super().__init__(parent, width=self.w, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor=_cur("hand2"))
        self.get, self.set_ = get, set_
        self.state = None
        self.bind("<Button-1>", lambda e: self._click())
        self.refresh()

    def _click(self):
        self.set_(not self.get())
        self.after(60, self.refresh)

    def refresh(self):
        on = bool(self.get())
        if on == self.state:
            return
        self.state = on
        self.delete("all")
        w, h = self.w, self.h
        _rrect(self, 1, 1, w - 1, h - 1, h // 2 - 1, fill=GREEN if on else TRACK, outline="")
        r = h // 2 - P(4)
        cx = w - h // 2 if on else h // 2
        cy = h // 2
        self.create_oval(cx - r, cy - r, cx + r, cy + r, fill=FG if on else DIM, outline="")


class Slider(tk.Canvas):
    """Ползунок с подписью значения справа."""

    def __init__(self, parent, lo, hi, step, get, set_, fmt, width=None, bg=CARD):
        self.tw = width or P(220)
        self.h = P(28)
        super().__init__(parent, width=self.tw + P(86), height=self.h, bg=bg, highlightthickness=0, bd=0,
                         cursor=_cur("hand2"))
        self.lo, self.hi, self.step, self.get, self.set_, self.fmt = lo, hi, step, get, set_, fmt
        self.pad = P(10)
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.shown = None
        self.refresh()

    def _drag(self, e):
        f = min(1.0, max(0.0, (e.x - self.pad) / (self.tw - 2 * self.pad)))
        v = self.lo + f * (self.hi - self.lo)
        v = round(round(v / self.step) * self.step, 6)
        self.set_(min(self.hi, max(self.lo, v)))
        self.refresh()

    def refresh(self):
        v = float(self.get())
        if v == self.shown:
            return
        self.shown = v
        self.delete("all")
        f = (v - self.lo) / (self.hi - self.lo) if self.hi > self.lo else 0
        f = min(1.0, max(0.0, f))
        pad, cy, r = self.pad, self.h // 2, P(8)
        x = pad + f * (self.tw - 2 * pad)
        lw = max(4, P(5))
        self.create_line(pad, cy, self.tw - pad, cy, fill=TRACK, width=lw, capstyle="round")
        if f > 0:
            self.create_line(pad, cy, x, cy, fill=GREEN, width=lw, capstyle="round")
        self.create_oval(x - r, cy - r, x + r, cy + r, fill=FG, outline="")
        self.create_text(self.tw + P(10), cy, text=self.fmt.format(v), fill=FG, anchor="w", font=F(13, FONT_B))


class Segmented(tk.Canvas):
    """Выбор одного из нескольких вариантов."""

    def __init__(self, parent, options, get, set_, bg=CARD):
        self.get, self.set_ = get, set_
        self.font = F(12, FONT_B)
        self.h = P(32)
        self.cells = []                    # (значение, подпись, x1, x2)
        x = P(3)
        super().__init__(parent, width=10, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor=_cur("hand2"))
        for value, label in options:
            w = max(P(40), _tw(self, str(label), self.font) + P(26))
            self.cells.append((value, str(label), x, x + w))
            x += w
        self.w = x + P(3)
        self.config(width=self.w)
        self.cur = object()
        self.bind("<Button-1>", self._click)
        self.refresh()

    def _click(self, e):
        for value, _label, x1, x2 in self.cells:
            if x1 <= e.x < x2:
                self.set_(value)
                break
        self.refresh()

    def refresh(self):
        cur = self.get()
        if cur == self.cur:
            return
        self.cur = cur
        self.delete("all")
        _rrect(self, 1, 1, self.w - 1, self.h - 1, P(9), fill=SIDE, outline=EDGE)
        for value, label, x1, x2 in self.cells:
            sel = value == cur
            if sel:
                _rrect(self, x1, P(3), x2, self.h - P(3), P(7), fill=GREEN_DARK, outline=GREEN)
            self.create_text((x1 + x2) // 2, self.h // 2, text=label, fill=FG if sel else DIM, font=self.font)


class CornerPicker(tk.Canvas):
    """Маленький «экран» с пятью местами для оверлея — щёлкни, куда его поставить."""

    NAMES = {"верх-центр": "сверху по центру", "лево-верх": "слева сверху", "право-верх": "справа сверху",
             "лево-низ": "слева снизу", "право-низ": "справа снизу"}

    def __init__(self, parent, get, set_, bg=CARD):
        self.w, self.h = P(170), P(92)
        super().__init__(parent, width=self.w, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor=_cur("hand2"))
        self.get, self.set_ = get, set_
        w, h = self.w, self.h
        bw, bh, m = P(34), P(11), P(9)
        cw = P(60)
        self.spots = {
            "лево-верх": (m, m, m + bw, m + bh),
            "верх-центр": ((w - cw) // 2, m, (w + cw) // 2, m + bh),
            "право-верх": (w - m - bw, m, w - m, m + bh),
            "лево-низ": (m, h - m - bh, m + bw, h - m),
            "право-низ": (w - m - bw, h - m - bh, w - m, h - m),
        }
        self.cur = None
        self.bind("<Button-1>", self._click)
        self.refresh()

    def _click(self, e):
        def dist(item):
            x1, y1, x2, y2 = item[1]
            return ((x1 + x2) / 2 - e.x) ** 2 + (((y1 + y2) / 2 - e.y) * 1.6) ** 2
        self.set_(min(self.spots.items(), key=dist)[0])
        self.refresh()

    def refresh(self):
        cur = self.get()
        if cur == self.cur:
            return
        self.cur = cur
        self.delete("all")
        _rrect(self, 1, 1, self.w - 1, self.h - 1, P(9), fill=SIDE, outline=EDGE)
        for name, (x1, y1, x2, y2) in self.spots.items():
            sel = name == cur
            _rrect(self, x1, y1, x2, y2, P(4), fill=GREEN if sel else TRACK, outline="")
        self.create_text(self.w // 2, self.h // 2, text=self.NAMES.get(cur, str(cur)), fill=FG, font=F(12))


class Button(tk.Canvas):
    """Кнопка со скруглёнными углами."""

    STYLE = {"normal": (CARD_HI, EDGE, FG, DIM), "accent": (GREEN_DARK, GREEN, FG, FG),
             "danger": (PILL_BG, RED, PILL_FG, PILL_FG), "ghost": (PANEL, EDGE, DIM, DIM)}

    def __init__(self, parent, text, cmd, kind="normal", bg=CARD):
        self.h = P(32)
        super().__init__(parent, width=10, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor=_cur("hand2"))
        self.cmd, self.kind, self.hover = cmd, kind, False
        self.bind("<Button-1>", lambda e: self.cmd())
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.set_text(text)

    def _hover(self, on):
        self.hover = on
        self.draw()

    def set_text(self, text, kind=None):
        self.text = text
        if kind:
            self.kind = kind
        self.w = _tw(self, text, F(12, FONT_B)) + P(30)
        self.config(width=self.w)
        self.draw()

    def draw(self):
        fill, edge, fg, edge_hi = self.STYLE[self.kind]
        self.delete("all")
        _rrect(self, 1, 1, self.w - 1, self.h - 1, P(9), fill=fill, outline=edge_hi if self.hover else edge)
        self.create_text(self.w // 2, self.h // 2, text=self.text, fill=FG if self.hover else fg,
                         font=F(12, FONT_B))


class BindButton(tk.Canvas):
    """Клавиша функции: щелчок — назначить, правая кнопка — убрать."""

    def __init__(self, parent, menu: "Menu", key: str, warn: tk.Label | None = None, bg=CARD):
        self.w, self.h = P(132), P(32)
        super().__init__(parent, width=self.w, height=self.h, bg=bg, highlightthickness=0, bd=0, cursor=_cur("hand2"))
        self.menu, self.key, self.warn = menu, key, warn
        self.hover = False
        self.capturing = False
        self.bind("<Button-1>", lambda e: menu.start_capture(self))
        self.bind("<Button-3>", lambda e: menu.assign(self.key, ""))
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.refresh()

    def _hover(self, on):
        self.hover = on
        self._draw()
        if on:
            name = getattr(self.menu.cfg.keys, self.key)
            busy = game_conflict(name) if name else ""
            if busy:
                self.menu.note(f"в игре на {key_label(name)} тоже есть действие: {busy}", 4)

    def refresh(self, capturing=False):
        self.capturing = capturing
        name = getattr(self.menu.cfg.keys, self.key)
        self.busy = (game_conflict(name) or "") if name else ""
        if self.warn is not None:                 # строка под названием функции
            text = f"В игре на {key_label(name)} тоже есть действие: {self.busy}" if self.busy else ""
            if self.warn.cget("text") != text:
                self.warn.config(text=text)
                if text:
                    self.warn.pack(fill="x", pady=(P(3), 0))
                else:
                    self.warn.pack_forget()
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.w, self.h
        if self.capturing:
            _rrect(self, 1, 1, w - 1, h - 1, P(9), fill=GREEN, outline=GREEN)
            self.create_text(w // 2, h // 2, text="нажми клавишу", fill=PANEL, font=F(12, FONT_B))
            return
        name = getattr(self.menu.cfg.keys, self.key)
        if self.busy:
            edge, fg, text = ORANGE, ORANGE, key_label(name) + "  !"
        elif name:
            edge, fg, text = (DIM if self.hover else EDGE), FG, key_label(name)
        else:
            edge, fg, text = (DIM if self.hover else EDGE), FAINT, "назначить"
        _rrect(self, 1, 1, w - 1, h - 1, P(9), fill=CARD_HI if name else SIDE, outline=edge)
        self.create_text(w // 2, h // 2, text=text, fill=fg, font=F(13, FONT_B) if name else F(12))


class Card(tk.Canvas):
    """Скруглённая карточка; строки кладутся в .body."""

    def __init__(self, parent, width, bg=PANEL):
        super().__init__(parent, width=width, height=P(40), bg=bg, highlightthickness=0, bd=0)
        self.w = width
        self.padx, self.pady = P(18), P(14)
        self.inner_w = width - 2 * self.padx
        self.body = tk.Frame(self, bg=CARD)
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
        _rrect(self, 1, 1, self.w - 1, h - 1, P(14), fill=CARD, outline=EDGE, tags="bg")
        self.tag_lower("bg")


class Tab(tk.Canvas):
    """Вкладка раздела в боковой колонке."""

    def __init__(self, parent, title, sub, cmd, width):
        self.w, self.h = width, P(54)
        super().__init__(parent, width=self.w, height=self.h, bg=SIDE, highlightthickness=0, bd=0, cursor=_cur("hand2"))
        self.title, self.sub = title, sub
        self.sel = self.hover = False
        self.bind("<Button-1>", lambda e: cmd())
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.draw()

    def _hover(self, on):
        self.hover = on
        self.draw()

    def set(self, sel):
        if sel != self.sel:
            self.sel = sel
            self.draw()

    def draw(self):
        self.delete("all")
        w, h = self.w, self.h
        if self.sel:
            _rrect(self, 1, 2, w - 1, h - 2, P(11), fill=CARD, outline=EDGE)
            _rrect(self, P(9), P(15), P(13), h - P(15), P(2), fill=GREEN, outline="")
        elif self.hover:
            _rrect(self, 1, 2, w - 1, h - 2, P(11), fill="#161b22", outline="")
        self.create_text(P(26), P(19), text=self.title, fill=FG if (self.sel or self.hover) else DIM, anchor="w",
                         font=F(14, FONT_B))
        self.create_text(P(26), P(37), text=self.sub, fill=DIM if self.sel else FAINT, anchor="w", font=F(11))


class Header(tk.Canvas):
    """Шапка: название, строка состояния, крестик. За неё окно таскается."""

    def __init__(self, parent, menu: "Menu", width):
        self.w, self.h = width, P(64)
        super().__init__(parent, width=self.w, height=self.h, bg=PANEL, highlightthickness=0, bd=0)
        self.menu = menu
        self.drag = None
        self.over_x = False
        self.sig = None
        self.color, self.chips = DIM, []
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_over(False))

    def _on_x(self, e):
        return False                     # окно с рамкой: закрывает родной крестик

    def _set_over(self, on):
        if on != self.over_x:
            self.over_x = on
            self.config(cursor=_cur("hand2" if on else ""))
            self.show(self.color, self.chips)

    def _motion(self, e):
        self._set_over(self._on_x(e))

    def _press(self, e):
        self.drag = None                 # окно таскают за родную рамку

    def _move(self, e):
        if self.drag and self.menu.win is not None:
            dx, dy = self.drag
            self.menu.win.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")

    def show(self, color, chips):
        """chips — [(подпись, значение, цвет точки)], слева направо."""
        sig = (color, tuple(chips), self.over_x)
        if sig == self.sig:
            return
        self.sig, self.color, self.chips = sig, color, list(chips)
        self.delete("all")
        w, h = self.w, self.h
        cy = h // 2
        _rrect(self, P(20), P(14), P(25), h - P(14), P(2), fill=color, outline="")
        self.create_text(P(38), P(22), text="АВТОПИЛОТ ETS2", fill=DIM, anchor="w", font=F(11, FONT_B))
        self.create_text(P(38), P(42), text="Настройки", fill=FG, anchor="w", font=F(19, FONT_B))
        # строка состояния — плашки справа налево
        f1, f2 = F(12), F(12, FONT_B)
        x = w - P(20)
        ch = P(28)
        for cap, val, col in reversed(self.chips):
            wc, wv = _tw(self, cap + " ", f1), _tw(self, val, f2)
            cw = P(12) + P(8) + P(8) + wc + wv + P(13)
            x1 = x - cw
            _rrect(self, x1, cy - ch // 2, x, cy + ch // 2, ch // 2, fill=CARD, outline=EDGE)
            dx = x1 + P(12)
            self.create_oval(dx, cy - P(4), dx + P(8), cy + P(4), fill=col, outline="")
            self.create_text(dx + P(16), cy, text=cap, fill=DIM, anchor="w", font=f1)
            self.create_text(dx + P(16) + wc, cy, text=val, fill=FG, anchor="w", font=f2)
            x = x1 - P(8)
        self.create_line(0, h - 1, w, h - 1, fill=EDGE)


# ---------------------------------------------------------------- меню
class Menu:
    # раздел: ключ, название, подпись на вкладке, пояснение наверху раздела
    SECTIONS = [
        ("functions", "Функции", "режимы и клавиши",
         "Быстрые выключатели и клавиши. Щёлкни по клавише и нажми новую: Esc — отмена, правая кнопка "
         "мыши — убрать. Оранжевая клавиша занята и в игре."),
        ("driving", "Вождение", "скорость, ряды, отдых",
         "Как автопилот ведёт: скорость, дистанция, ряды и отдых."),
        ("reading", "Считывание", "камера и зеркала",
         "Как автопилот видит машины вокруг и замечает тебя за рулём."),
        ("overlay", "Оверлей", "что видно на экране",
         "Что показывать поверх игры. Оверлей виден, когда игра в режиме «окно без рамки»."),
        ("phone", "Телефон", "и второй монитор",
         "Управляй автопилотом с телефона по Wi-Fi или со второго монитора — без этого окна."),
        ("service", "Сервис", "проверка, карта, выход",
         "Проверка связи с игрой, карта, журналы и выход из программы."),
    ]
    # «Сбросить раздел»: какие настройки возвращаются к значениям по умолчанию
    RESET = {
        "driving": ["max_speed_kmh", "overspeed_kmh", "fast_straights", "fast_max_kmh", "lat_accel", "time_gap",
                    "keep_right", "overtake", "rest_auto", "rest_sleep", "rest_threshold_min"],
        "reading": ["vision_fps", "vision_score", "vision_range_m", "camera_hfov_deg", "depth", "mirrors",
                    "override_axis"],
        "overlay": ["overlay", "overlay_detail", "overlay_corner", "overlay_scale", "overlay_alpha",
                    "overlay_minimap", "overlay_minimap_m", "overlay_tilt", "overlay_ar", "overlay_ar_fill", "overlay_ar_fps",
                    "overlay_boxes", "overlay_sign", "overlay_banner"],
    }
    CTL_ATTRS = ("max_speed_kmh", "overspeed_kmh", "lat_accel", "time_gap")   # эти живут ещё и в регуляторе

    def __init__(self, root: tk.Tk, app, on_exit):
        self.root = root
        self.app = app
        self.cfg = app.cfg
        self.on_exit = on_exit
        self.win: tk.Toplevel | None = None
        self.prev_fg = 0
        self.section = "functions"
        self.live: list = []           # элементы, которые обновляются сами (состояние меняют и клавиши)
        self.binds: dict[str, BindButton] = {}
        self.capturing: BindButton | None = None
        self.cap_base: set[int] = set()
        self.note_text = ""
        self.note_until = 0.0
        self.reset_btn: Button | None = None
        self.reset_armed = 0.0
        self.service_lbl = None
        self._rows: list = []
        self._cards: list = []
        self._tr_t = 0.0
        self._tr_ok = False
        self._warn_on = False
        self.page_w = 0
        # меню без фокуса (см. mousegrab.py)
        self.nofocus = False               # это открытие — без фокуса
        self.grab: Grab | None = None
        self.pointer: Pointer | None = None
        self._nofocus_broken = False       # перехват не поставился — до перезапуска открываем по-старому
        self._game = 0
        self._ptr_pos = None
        self._press_w = None               # виджет, на котором нажата левая кнопка (ему идёт перетаскивание)
        self._hover_w = None
        self._fg_bad = 0
        self._refocus_t = 0.0
        self._ignore_req = 0.0
        self.shown = False                 # окно собрано, но может быть спрятано
        self._k_built = None
        self._ref_token = 0
        root.after(150, self._poll)

    def note(self, text: str, seconds: float = 6):
        """Подсказка внизу окна на несколько секунд."""
        self.note_text = text
        self.note_until = time.time() + seconds

    # ---------------- открыть / закрыть
    def toggle(self):
        if self.shown and self.win is not None and self.win.winfo_exists():
            self.close()
        else:
            self.open()

    def _scale(self):
        from .overlay import monitor_rect
        mx, my, mw, mh = monitor_rect(self.cfg.monitor)
        try:
            dpi = float(self.root.winfo_fpixels("1i")) / 96.0
        except Exception:
            dpi = 1.0
        return (mx, my, mw, mh), max(0.7, min(dpi, 2.0, (mw - 40) / BASE_W, (mh - 60) / BASE_H))

    def prebuild(self):
        """Собрать окно заранее (спрятанным) — первое открытие тоже без задержки."""
        if self.win is None:
            try:
                self._build()
            except Exception:
                import traceback
                traceback.print_exc()

    def open(self):
        if self.shown and self.win is not None:
            _to_front(self._hwnd())
            return
        self.prev_fg = _user32.GetForegroundWindow()
        _rect, k = self._scale()
        if self.win is not None and k != self._k_built:        # масштаб поменялся — собрать заново
            self.win.destroy()
            self.win = None
        if self.win is None:
            self._build()
        elif self.section == "phone":
            self.show("phone")                                # там состав зависит от мониторов и сервера
        w = self.win
        self.shown = True
        self.app.menu_open = True
        w.deiconify()
        w.update_idletasks()
        _to_front(self._hwnd())
        try:
            w.focus_force()
        except tk.TclError:
            pass
        self._ref_token += 1
        self._refresh(self._ref_token)

    def _hwnd(self) -> int:
        try:
            return int(self.win.frame(), 16)
        except Exception:
            return 0

    def _build(self):
        """Собрать окно (спрятанным)."""
        global _K, _HIDE_CURSOR
        self.nofocus = False
        _HIDE_CURSOR = False
        (mx, my, mw, mh), _K = self._scale()
        self._k_built = _K
        ww, wh = P(BASE_W), P(BASE_H)

        w = tk.Toplevel(self.root, bg=EDGE)
        self.win = w
        w.withdraw()                              # показываем уже собранным, без мигания
        w.title("Автопилот ETS2 — настройки")
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.close)
        try:
            from .tray import icon_image
            import base64
            import io
            buf = io.BytesIO()
            icon_image(64).save(buf, format="PNG")
            self._icon = tk.PhotoImage(data=base64.b64encode(buf.getvalue()))
            w.iconphoto(False, self._icon)
        except Exception:
            pass
        w.geometry(f"{ww}x{wh}+{mx + (mw - ww) // 2}+{my + max(10, (mh - wh) // 3)}")
        w.bind("<Escape>", lambda e: self.close() if self.capturing is None else None)
        w.bind("<MouseWheel>", self._wheel)

        inner = tk.Frame(w, bg=PANEL)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        self.header = Header(inner, self, ww - 2)
        self.header.pack(side="top")

        # низ: подсказки
        foot = tk.Frame(inner, bg=PANEL, height=P(36))
        foot.pack(side="bottom", fill="x")
        foot.pack_propagate(False)
        tk.Frame(inner, bg=EDGE, height=1).pack(side="bottom", fill="x")
        _lbl(foot, PANEL, f"{key_label(self.cfg.keys.menu)} или Esc — закрыть", FAINT, F(12),
             anchor="e").pack(side="right", padx=(P(12), P(20)))
        self.note_lbl = _lbl(foot, PANEL, "", ORANGE, F(12))
        self.note_lbl.pack(side="left", padx=(P(20), 0))

        # предупреждение (появляется, когда автопилот включён)
        self.warn_lbl = tk.Label(inner, text="Автопилот включён — пока открыто меню, игра его не слушает. "
                                             "Закрой меню.", bg=WARN_BG, fg=ORANGE, font=F(13, FONT_B),
                                 anchor="w", bd=0, padx=P(22), pady=P(8), highlightthickness=0)
        self._warn_on = False

        body = tk.Frame(inner, bg=PANEL)
        body.pack(side="top", fill="both", expand=True)
        self.body = body

        # слева — вкладки
        side = tk.Frame(body, bg=SIDE, width=P(SIDE_W))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.tabs: dict[str, Tab] = {}
        for i, (key, title, sub, _desc) in enumerate(self.SECTIONS):
            tab = Tab(side, title, sub, lambda k=key: self.show(k), P(SIDE_W) - 2 * P(10))
            tab.pack(side="top", padx=P(10), pady=(P(14) if i == 0 else P(2), 0))
            self.tabs[key] = tab
        _lbl(side, SIDE, "Настройки применяются сразу\nи сохраняются сами.", FAINT, F(11)).pack(
            side="bottom", anchor="w", padx=P(20), pady=(0, P(16)))
        tk.Frame(body, bg=EDGE, width=1).pack(side="left", fill="y")

        # справа — раздел
        content = tk.Frame(body, bg=PANEL)
        content.pack(side="left", fill="both", expand=True)
        padl, padr, barw, bargap = P(22), P(8), P(6), P(8)
        self.page_w = (ww - 2) - P(SIDE_W) - 1 - padl - padr - barw - bargap

        head = tk.Frame(content, bg=PANEL)
        head.pack(side="top", fill="x", padx=(padl, padr + barw + bargap), pady=(P(16), P(12)))
        self.reset_box = tk.Frame(head, bg=PANEL)
        self.reset_box.pack(side="right", anchor="n", padx=(P(16), 0))
        hl = tk.Frame(head, bg=PANEL)
        hl.pack(side="left", fill="x", expand=True)
        self.sec_title = _lbl(hl, PANEL, "", FG, F(21, FONT_B))
        self.sec_title.pack(side="top", fill="x")
        self.sec_desc = _lbl(hl, PANEL, "", DIM, F(12), wraplength=self.page_w - P(210))
        self.sec_desc.pack(side="top", fill="x", pady=(P(3), 0))

        area = tk.Frame(content, bg=PANEL)
        area.pack(side="top", fill="both", expand=True, padx=(padl, padr), pady=(0, P(12)))
        self.bar = tk.Canvas(area, width=barw, height=10, bg=PANEL, highlightthickness=0, bd=0)
        self.bar.pack(side="right", fill="y", padx=(bargap, 0))
        self.bar.bind("<Button-1>", self._bar_drag)
        self.bar.bind("<B1-Motion>", self._bar_drag)
        self.bar.bind("<Configure>", lambda e: self._bar_draw())
        self.scroll = tk.Canvas(area, width=self.page_w, height=10, bg=PANEL, highlightthickness=0, bd=0,
                                yscrollincrement=P(30))
        self.scroll.pack(side="left", fill="both", expand=True)
        self.page = tk.Frame(self.scroll, bg=PANEL)
        self.scroll.create_window(0, 0, window=self.page, anchor="nw", width=self.page_w)
        self.page.bind("<Configure>", lambda e: self._scroll_update())
        self.scroll.configure(yscrollcommand=self._yview)
        self._view = (0.0, 1.0)

        self.show(self.section)
        w.update_idletasks()
        try:                                      # тёмная рамка окна, как само меню (Windows 10/11)
            hwnd = int(w.frame(), 16)
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(val), 4)
        except Exception:
            pass

    # ---------------- меню без фокуса: свой курсор и события из перехвата
    def _grab_start(self, hwnd: int) -> bool:
        """Окно не активируется, мышь перехвачена, фокус остаётся у игры."""
        w = self.win
        try:
            if hwnd:
                _add_exstyle(hwnd, WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
            x, y = w.winfo_rootx(), w.winfo_rooty()
            rect = (x, y, x + w.winfo_width(), y + w.winfo_height())
            mvk = vk_code(self.cfg.keys.menu)
            held = [mvk] if mvk and _key_down(mvk) else []       # клавишу меню ещё держат — ждём отпускания
            g = Grab(rect, mvk, held=held, cancel=bool(getattr(self.cfg, "menu_cancel_camera", True)))
            if not g.start():
                print("меню без фокуса:", g.reason or "перехват не поставился")
                return False
            self.grab = g
            self._ptr_pos = g.pos
            self._press_w = self._hover_w = None
            self._fg_bad = 0
            self.pointer = Pointer(self.root, *g.pos)
            self.note("мышь сейчас работает только в меню — игра слушает автопилот", 6)
            self._keep_game_focus()
            self._grab_pump()
            return True
        except Exception as exc:
            print("меню без фокуса:", exc)
            self._grab_stop()
            return False

    def _grab_stop(self):
        g, self.grab = self.grab, None
        if g is not None:
            try:
                g.stop()
            except Exception:
                pass
        p, self.pointer = self.pointer, None
        if p is not None:
            p.destroy()
        self._press_w = self._hover_w = None

    def _keep_game_focus(self):
        """Фокус ушёл к нашему окну — вернуть игре. Возвращает False, если фокус у чужого окна."""
        fg = _user32.GetForegroundWindow()
        if fg == self._game:
            return True
        if _is_ours(fg):
            if time.time() - self._refocus_t > 0.2:
                self._refocus_t = time.time()
                focus_game()
            return True
        return False

    def _grab_pump(self):
        """Раз в 10 мс: отметиться сторожу, подвинуть свой курсор, разобрать нажатия."""
        g = self.grab
        if g is None or self.win is None:
            return
        if g.dead:                               # сторож или ошибка сняли перехват — меню закрываем
            reason = g.reason or "перехват мыши снят"
            self.close()
            self.app.show_banner(f"Меню закрыто: {reason}", warn=True)
            return
        g.alive = g.clock()
        try:
            self._grab_step(g)
        except Exception as exc:
            print("меню без фокуса: ошибка —", exc)
            self.close()
            return
        if self.grab is g and self.win is not None:
            self.root.after(10, self._grab_pump)

    def _grab_step(self, g: Grab):
        # фокус: у игры — хорошо; у нас — вернуть игре; у чужого окна (Alt+Tab, Win) — закрыть меню,
        # чтобы мышь вернулась человеку
        if self._keep_game_focus():
            self._fg_bad = 0
        else:
            self._fg_bad += 1
            if self._fg_bad > 30:
                self.close()
                return
        if g.raw_reason and not getattr(g, "raw_noted", False):
            g.raw_noted = True                   # гашение камеры выключилось — меню работает, но сказать надо
            self.note(f"камера от мыши не гасится: {g.raw_reason}", 10)
        w = self.win
        x, y = w.winfo_rootx(), w.winfo_rooty()
        g.rect = (x, y, x + w.winfo_width(), y + w.winfo_height())
        pos = g.pos
        if pos != self._ptr_pos:
            self._ptr_pos = pos
            self.pointer.move(*pos)
            self._mouse_move(*pos)
        for _ in range(64):
            if not g.q or self.grab is not g or self.win is None:
                break
            self._grab_event(g.q.popleft())

    def _widget_at(self, x, y):
        """Виджет меню под точкой экрана."""
        try:
            w = self.win.winfo_containing(x, y)
            if w is not None and w.winfo_toplevel() is self.win:
                return w
        except (tk.TclError, KeyError):
            pass
        return None

    @staticmethod
    def _gen(w, seq, x, y):
        """Послать виджету событие мыши, как будто курсор в точке экрана (x, y)."""
        try:
            if w is None or not w.winfo_exists() or isinstance(w, tk.Text):
                return
            w.event_generate(seq, x=x - w.winfo_rootx(), y=y - w.winfo_rooty(), rootx=x, rooty=y)
        except tk.TclError:
            pass

    def _mouse_move(self, x, y):
        if self._press_w is not None:            # тянем: ползунок, шапку окна, полосу прокрутки
            self._gen(self._press_w, "<B1-Motion>", x, y)
            return
        w = self._widget_at(x, y)
        if w is not self._hover_w:
            self._gen(self._hover_w, "<Leave>", x, y)
            self._hover_w = w
            self._gen(w, "<Enter>", x, y)
        self._gen(w, "<Motion>", x, y)

    def _grab_event(self, ev):
        kind = ev[0]
        if kind == "ldown":
            self._press_w = self._widget_at(ev[1], ev[2])
            self._gen(self._press_w, "<Button-1>", ev[1], ev[2])
        elif kind == "lup":
            w, self._press_w = self._press_w, None
            self._gen(w, "<ButtonRelease-1>", ev[1], ev[2])
            if self.win is not None:
                self._mouse_move(ev[1], ev[2])   # под курсором мог оказаться другой виджет
        elif kind == "rdown":
            self._gen(self._widget_at(ev[1], ev[2]), "<Button-3>", ev[1], ev[2])
        elif kind == "wheel":
            self._wheel(SimpleNamespace(delta=ev[3]))
        elif kind == "menu":                     # клавиша меню закрывает всегда
            self.close()
        elif kind == "esc":
            if self.capturing is not None:
                self._stop_capture()
            else:
                self.close()
        elif kind == "key":
            self._capture_key(ev[1])

    def close(self):
        if self.win is None or not self.shown:
            return
        self._grab_stop()
        self._stop_capture()
        self.cfg.save()
        was_front = _is_ours(_user32.GetForegroundWindow())
        self.win.withdraw()                      # окно остаётся собранным — следующее открытие мгновенное
        self.shown = False
        self.app.menu_open = False
        self._ref_token += 1                     # остановить обновление
        self._ignore_req = time.time() + 0.4
        if was_front and self.prev_fg and not _is_ours(self.prev_fg):
            _to_front(self.prev_fg)

    def _exit(self):
        self.close()
        self.on_exit()

    def _poll(self):
        if self.app.menu_request:
            self.app.menu_request = False
            if self.capturing is None and time.time() > self._ignore_req:
                self.toggle()
        self.root.after(100, self._poll)

    # ---------------- прокрутка раздела
    def _scroll_update(self):
        if self.win is None:
            return
        self.scroll.configure(scrollregion=(0, 0, self.page_w, max(1, self.page.winfo_reqheight())))

    def _yview(self, lo, hi):
        self._view = (float(lo), float(hi))
        self._bar_draw()

    def _bar_draw(self):
        lo, hi = self._view
        self.bar.delete("all")
        if hi - lo >= 0.999:
            return
        h = max(1, self.bar.winfo_height())
        w = P(6)
        self.bar.create_line(w // 2, w // 2, w // 2, h - w // 2, fill=CARD, width=w, capstyle="round")
        y1, y2 = lo * h, max(hi * h, lo * h + P(24))
        self.bar.create_line(w // 2, y1 + w // 2, w // 2, y2 - w // 2, fill=FAINT, width=w, capstyle="round")

    def _bar_drag(self, e):
        lo, hi = self._view
        h = max(1, self.bar.winfo_height())
        self.scroll.yview_moveto(max(0.0, e.y / h - (hi - lo) / 2))

    def _wheel(self, e):
        if self.win is None:
            return
        lo, hi = self._view
        if hi - lo >= 0.999:
            return
        self.scroll.yview_scroll(-2 if e.delta > 0 else 2, "units")

    # ---------------- разделы
    def show(self, key):
        self._stop_capture()
        self.section = key
        for k, tab in self.tabs.items():
            tab.set(k == key)
        for ch in self.page.winfo_children():
            ch.destroy()
        for ch in self.reset_box.winfo_children():
            ch.destroy()
        self.live = []
        self.binds = {}
        self._rows = []
        self._cards = []
        self.reset_btn = None
        self.reset_armed = 0.0
        self.service_lbl = None
        _key, title, _sub, desc = next(s for s in self.SECTIONS if s[0] == key)
        self.sec_title.config(text=title)
        self.sec_desc.config(text=desc)
        getattr(self, "_sec_" + key)()
        reset_text = self._reset_text(key)
        if reset_text:
            self.reset_btn = Button(self.reset_box, reset_text, lambda: self._reset_click(key), kind="ghost",
                                    bg=PANEL)
            self.reset_btn.pack()
        self._finish()

    def _finish(self):
        """Подогнать перенос подписей под место слева от элементов и высоту карточек под содержимое."""
        self.win.update_idletasks()
        for card, right, labels in self._rows:
            avail = max(P(180), card.inner_w - right.winfo_reqwidth() - P(20))
            for lb in labels:
                lb.config(wraplength=avail)
        self.win.update_idletasks()
        for card in self._cards:
            card.fit()
        self.win.update_idletasks()
        self._scroll_update()
        self.scroll.yview_moveto(0)

    def _card(self, title=""):
        """Карточка с заголовком над ней."""
        top = P(2) if not self._cards else P(16)
        if title:
            _lbl(self.page, PANEL, title.upper(), FAINT, F(11, FONT_B)).pack(side="top", anchor="w",
                                                                           padx=P(4), pady=(top, P(7)))
            top = 0
        card = Card(self.page, self.page_w)
        card.pack(side="top", anchor="w", pady=(top, 0))
        self._cards.append(card)
        return card

    def _row(self, card, title, hint=""):
        """Строка карточки: слева название и пояснение, справа — место под элементы.

        Возвращает (правая часть, левая часть)."""
        body = card.body
        if body.winfo_children():
            tk.Frame(body, bg=EDGE, height=1).pack(side="top", fill="x", pady=P(11))
        row = tk.Frame(body, bg=CARD)
        row.pack(side="top", fill="x")
        right = tk.Frame(row, bg=CARD)          # первым — чтобы элементы справа стояли ровно
        right.pack(side="right", padx=(P(20), 0))
        left = tk.Frame(row, bg=CARD)
        left.pack(side="left", fill="x", expand=True)
        labels = [_lbl(left, CARD, title, FG, F(14))]
        labels[0].pack(side="top", fill="x")
        if hint:
            labels.append(_lbl(left, CARD, hint, DIM, F(12)))
            labels[1].pack(side="top", fill="x", pady=(P(3), 0))
        self._rows.append((card, right, labels))
        return right, left

    def _func(self, card, title, hint, get=None, set_=None, key=None, value=None):
        """Функция: выключатель (если есть) + клавиша."""
        right, left = self._row(card, title, hint)
        if key:
            warn = _lbl(left, CARD, "", ORANGE, F(12))      # «в игре на этой клавише…» — показывается сама
            self._rows[-1][2].append(warn)
            b = BindButton(right, self, key, warn)
            b.pack(side="right", padx=(P(14), 0))
            self.binds[key] = b
        if get is not None:
            sw = Switch(right, get, set_)
            sw.pack(side="right")
            self.live.append(sw)
        elif value is not None:
            lb = _lbl(right, CARD, "", DIM, F(12), anchor="e", justify="right")
            lb.pack(side="right")
            self.live.append(_Value(lb, value))

    def _slider(self, card, title, attr, lo, hi, step, fmt, hint="", apply=None, cast=float):
        right, _left = self._row(card, title, hint)

        def set_(v):
            setattr(self.cfg, attr, cast(v))
            if apply:
                apply(cast(v))

        sl = Slider(right, lo, hi, step, lambda: getattr(self.cfg, attr), set_, fmt)
        sl.pack(side="right")
        self.live.append(sl)

    def _switch(self, card, title, attr, hint="", get=None, set_=None):
        right, _left = self._row(card, title, hint)
        sw = Switch(right, get or (lambda: getattr(self.cfg, attr)),
                    set_ or (lambda v: setattr(self.cfg, attr, bool(v))))
        sw.pack(side="right")
        self.live.append(sw)

    def _preset_choice(self, card, options, hint=""):
        """Режим вождения: выбор ставит значения ползунков и переключателей этой вкладки."""
        right, _left = self._row(card, "Режим", hint)

        def set_(v):
            from . import actions
            actions.apply_drive_preset(self.app, v)
            try:
                self.cfg.save()
            except Exception:
                pass

        sg = Segmented(right, options, lambda: getattr(self.cfg, "drive_mode", "обычный"), set_)
        sg.pack(side="right")
        self.live.append(sg)

    def _choice(self, card, title, attr, options, hint=""):
        right, _left = self._row(card, title, hint)
        sg = Segmented(right, options, lambda: getattr(self.cfg, attr), lambda v: setattr(self.cfg, attr, v))
        sg.pack(side="right")
        self.live.append(sg)

    def _action(self, card, title, hint, text, cmd, kind="normal"):
        """Строка с кнопкой."""
        right, _left = self._row(card, title, hint)
        b = Button(right, text, cmd, kind=kind)
        b.pack(side="right")
        return b

    def _info(self, card, get, fg=DIM):
        """Строка состояния внутри карточки (текст берётся из функции)."""
        lb = _lbl(card.body, CARD, "", fg, F(12), wraplength=card.inner_w)
        lb.pack(side="top", fill="x", pady=(P(10) if card.body.winfo_children()[:-1] else 0, 0))
        self.live.append(_Value(lb, get))
        return lb

    # ---- Функции
    def _set_mode(self, mode, on):
        self.app.mode_request = mode if on else OFF

    def _set_vision(self, on):
        from . import actions
        actions.set_vision(self.app, on)         # выключатель меняется сразу, камера — в фоне

    def _sec_functions(self):
        a = self.app
        c = self._card()
        _lbl(c.body, CARD, MOD_HINT, ORANGE, F(13, FONT_B), wraplength=c.inner_w).pack(side="top", fill="x")
        c = self._card("Режим")
        self._func(c, "Автопилот: руль и скорость", "Ведёт по полосе, держит скорость и дистанцию.",
                   lambda: a.mode == FULL, lambda v: self._set_mode(FULL, v), "toggle")
        self._func(c, "Только руль", "Рулит сам, газ и тормоз твои.",
                   lambda: a.mode == STEER, lambda v: self._set_mode(STEER, v), "steer_only")

        c = self._card("Помощники")
        self._func(c, "Умный круиз по камере", "Видит машину впереди и держит до неё дистанцию.",
                   lambda: self.cfg.vision, self._set_vision, "vision_toggle")
        self._func(c, "Свои поворотники", "Сам мигает при перестроении и повороте по маршруту.",
                   lambda: self.cfg.auto_blinkers, lambda v: setattr(self.cfg, "auto_blinkers", bool(v)),
                   "blinkers_toggle")
        self._func(c, "Перестроение по твоему поворотнику", "Включил поворотник — перестроится или повернёт.",
                   lambda: self.cfg.driver_lane_change,
                   lambda v: setattr(self.cfg, "driver_lane_change", bool(v)), "lane_change_toggle")
        self._func(c, "Выезд со двора к дороге", "Со стоянки компании сам доедет до ближайшей дороги. "
                   "Заборов не видит — включай, только если путь к воротам свободен.",
                   lambda: self.cfg.yard_exit, lambda v: setattr(self.cfg, "yard_exit", bool(v)), "yard_toggle")
        self._func(c, "Оверлей", "Панель автопилота и разметка поверх игры.",
                   lambda: self.cfg.overlay, lambda v: setattr(self.cfg, "overlay", bool(v)), "overlay_toggle")

        c = self._card("Скорость и меню")
        self._func(c, "Потолок скорости +5 км/ч", "", key="speed_up",
                   value=lambda: f"сейчас {a.ctl.cfg.max_speed_kmh:.0f} км/ч")
        self._func(c, "Потолок скорости −5 км/ч", "", key="speed_down")
        self._func(c, "Это меню", "Клавишу меню убрать нельзя — только заменить.", key="menu")

    # ---- Вождение
    def _sec_driving(self):
        ctl = self.app.ctl.cfg
        c = self._card("Режим вождения")
        self._preset_choice(c, [("спокойный", "Спокойный"), ("обычный", "Обычный"), ("быстрый", "Быстрый")],
                     "Выбери — и настройки ниже встанут под режим, потом их можно подправить. "
                     "Спокойный: по знакам, мягко, далеко от машины, без обгонов. Обычный: до 110 на трассе. "
                     "Быстрый: до 140, меньше сбрасывает в поворотах, ближе к машине, обгоняет. "
                     "Крен и занос следит в любом режиме.")
        c = self._card("Скорость")
        self._slider(c, "Потолок скорости", "max_speed_kmh", 30, 130, 5, "{:.0f} км/ч",
                     "Быстрее не поедет, даже если знак разрешает.",
                     apply=lambda v: setattr(ctl, "max_speed_kmh", v))
        self._slider(c, "Превышение знака", "overspeed_kmh", 0, 15, 1, "+{:.0f} км/ч",
                     "На сколько можно ехать быстрее знака.",
                     apply=lambda v: setattr(ctl, "overspeed_kmh", v))
        self._switch(c, "Быстро на прямых", "fast_straights",
                     "На трассе (знак 80+) разгоняется выше знака, где впереди прямо; перед поворотами "
                     "сбрасывает.")
        self._slider(c, "Скорость на прямых", "fast_max_kmh", 80, 140, 5, "{:.0f} км/ч",
                     "До скольки разгоняться на трассе, когда впереди прямо.")
        self._slider(c, "Скорость в поворотах", "lat_accel", 0.8, 2.5, 0.1, "{:.1f} м/с²",
                     "Меньше — плавнее; с тяжёлым прицепом лучше 1.2–1.5.",
                     apply=lambda v: setattr(ctl, "lat_accel", v))

        c = self._card("Дистанция и ряды")
        self._slider(c, "Дистанция до машины впереди", "time_gap", 1.0, 4.0, 0.1, "{:.1f} с",
                     "Сколько секунд пути держать до неё.", apply=lambda v: setattr(ctl, "time_gap", v))
        self._switch(c, "Держаться правого ряда", "keep_right",
                     "На автобане едет в правом ряду, после обгона возвращается.")
        self._switch(c, "Обгонять медленных", "overtake",
                     "Машина впереди медленнее на 10+ км/ч и левый ряд свободен — обгонит и вернётся вправо.")

        c = self._card("Отдых")
        self._switch(c, "Сам искать стоянку, когда устал", "rest_auto",
                     "Заранее находит зону отдыха по пути, заезжает и встаёт так, чтобы влез прицеп.")
        self._switch(c, "На стоянке сам ложиться спать", "rest_sleep")
        self._slider(c, "Искать стоянку заранее", "rest_threshold_min", 30, 240, 10, "{:.0f} мин",
                     "За сколько игровых минут до обязательного отдыха.", cast=int)

    # ---- Считывание
    def _sec_reading(self):
        c = self._card("Машины вокруг")
        self._info(c, self._traffic_text)

        c = self._card("Камера")
        self._switch(c, "Камера (умный круиз)", "vision", "Ищет машины впереди на экране.",
                     get=lambda: self.cfg.vision, set_=self._set_vision)
        self._info(c, self._cam_text)
        self._slider(c, "Частота", "vision_fps", 5, 30, 1, "{:.0f} к/с",
                     "Чаще — точнее дистанция, но больше нагрузка на видеокарту.")
        self._slider(c, "Уверенность", "vision_score", 0.2, 0.8, 0.05, "{:.2f}",
                     "Ниже — замечает больше машин, но чаще ошибается.")
        self._slider(c, "Дальность", "vision_range_m", 60, 200, 10, "{:.0f} м",
                     "Машины дальше этого не учитываются.")
        self._slider(c, "Угол обзора камеры в игре", "camera_hfov_deg", 40, 110, 1, "{:.0f}°",
                     "Как в настройках камеры игры — от него зависит расстояние.")
        self._switch(c, "Расстояние по глубине кадра (ReShade)", "depth",
                     "Точное расстояние до машин. Нужен ReShade с дополнением автопилота в папке игры.")
        try:
            import mss
            with mss.mss() as s:
                n = max(1, len(s.monitors) - 1)
        except Exception:
            n = 1
        if n > 1:
            self._choice(c, "Монитор с игрой", "monitor", [(i, str(i)) for i in range(1, n + 1)])

        c = self._card("Зеркала")
        self._switch(c, "Смотреть в зеркала перед перестроением", "mirrors",
                     "Не перестроится, пока в зеркале с той стороны машина рядом или догоняет. "
                     "Камера в кабине (клавиша 1), голову не поворачивать.")
        self._action(c, "Где зеркала на экране",
                     "Если сдвинул сиденье или голову — обведи мышью левое, потом правое зеркало.",
                     "Отметить зеркала", self._calibrate_mirrors)

        c = self._card("Водитель")
        self._slider(c, "Чувствительность к водителю", "override_axis", 0.03, 0.3, 0.01, "{:.2f}",
                     "Насколько сдвинуть руль или педаль, чтобы забрать управление. "
                     "A/D, стрелки и S/↓ забирают сразу.")

    def _traffic_ok(self) -> bool:
        now = time.time()
        if now - self._tr_t > 2.0:               # не чаще раза в две секунды
            self._tr_t = now
            tr = getattr(self.app, "traffic", None)
            try:
                self._tr_ok = bool(tr is not None and tr.ok())
            except Exception:
                self._tr_ok = False
        return self._tr_ok

    def _traffic_text(self):
        if self._traffic_ok():
            return ("Данные из памяти игры есть: машины вокруг известны точно — расстояние, скорость, ряд. "
                    "Камера остаётся запасным способом.")
        if self.app.vision is not None:
            return ("Данных из памяти игры нет (не стоит плагин ets2la_plugin.dll или игра не запущена) — "
                    "машины ищет камера.")
        return ("Данных из памяти игры нет и камера выключена — автопилот не видит машины. "
                "Включи камеру ниже.")

    def _cam_text(self):
        v = self.app.vision
        if v is None:
            w = [x for x in self.app.status.warnings if x.startswith("камера")]
            return w[-1] if w else "Камера выключена."
        prov = v.det.provider.replace("ExecutionProvider", "")
        dep = "глубина есть" if getattr(v, "depth_ok", False) else "глубины нет"
        return f"Камера работает: {self.app.status.vision_fps:.0f} к/с на {prov}, {dep}."

    # ---- Оверлей
    def _sec_overlay(self):
        c = self._card("Панель")
        self._switch(c, "Показывать оверлей", "overlay", "Полоса с режимом, скоростью и тем, что происходит.")
        self._switch(c, "Панель на телефоне или втором экране — не поверх игры", "overlay_to_aux",
                     "Пока открыто меню на телефоне или включён вспомогательный экран, скорость, мини-карта и "
                     "состояние показываются только там. Поверх игры остаются разметка на дороге и рамки машин.")
        self._choice(c, "Подробность", "overlay_detail",
                     [("компактный", "Компактный"), ("обычный", "Обычный"), ("подробный", "Подробный")],
                     "Компактный — режим и скорость. Подробный — ещё руль, газ, отклонение от полосы.")
        right, _left = self._row(c, "Место на экране",
                                 "Щёлкни на схеме экрана. Сверху по центру — не закрывает зеркала и дорогу.")
        cp = CornerPicker(right, lambda: self.cfg.overlay_corner,
                          lambda v: setattr(self.cfg, "overlay_corner", v))
        cp.pack(side="right")
        self.live.append(cp)
        self._slider(c, "Размер", "overlay_scale", 0.7, 1.6, 0.05, "{:.2f}×")
        self._slider(c, "Непрозрачность", "overlay_alpha", 0.3, 1.0, 0.05, "{:.0%}")

        c = self._card("Мини-карта")
        self._switch(c, "Мини-карта пути", "overlay_minimap", "Путь впереди рядом с полосой: вперёд — вверх.")
        self._slider(c, "Метров вперёд", "overlay_minimap_m", 50, 200, 10, "{:.0f} м",
                     "На сколько метров вперёд показывать путь.")
        self._switch(c, "Наклон фуры", "overlay_tilt", "Окошко рядом с мини-картой: крен фуры (вид сзади) и уклон дороги.")

        c = self._card("На дороге и на экране")
        self._switch(c, "Путь и машины на дороге", "overlay_ar",
                     "Лента пути и рамки машин поверх игры: за кем едем — оранжевая, влезает — жёлтая.")
        self._switch(c, "Заливка ленты пути", "overlay_ar_fill", "Без неё — только края ленты (легче для видеокарты).")
        self._slider(c, "Разметка: кадров в секунду", "overlay_ar_fps", 30, 240, 10, "{:.0f} к/с",
                     "Сколько раз в секунду перерисовывать путь и рамки.", cast=int)
        self._switch(c, "Рамки вокруг машин", "overlay_boxes", "Рамки машин, найденных камерой, и в зеркалах.")
        self._switch(c, "Знак ограничения скорости", "overlay_sign")
        self._switch(c, "Крупные надписи при вкл/выкл", "overlay_banner")

    # ---- Сервис
    def _sec_service(self):
        c = self._card("Мод автопилота для игры")
        lb_mod = _lbl(c.body, CARD, MOD_HINT, ORANGE, F(13, FONT_B), wraplength=c.inner_w)
        lb_mod.pack(side="top", fill="x")

        def _bg_set(key, v):
            """Запись мода — в фоне: сборка занимает секунду-две, меню не должно ждать."""
            from . import actions
            actions.mod_set(self.app, key, v)

        def opt_row(title, hint, key, choices):
            right, _left = self._row(c, title, hint)

            def get():
                from .gamemod import current
                return current()[key]

            def put(v):
                _bg_set(key, v)

            sg = Segmented(right, choices, get, put)
            sg.pack(side="right")
            self.live.append(sg)

        right_l, _ = self._row(c, "Ограничитель скорости тягача",
                               "Свой ограничитель: и когда рулишь сам, и для автопилота. Встроенный в игре — "
                               "ровно 90 км/ч и не настраивается: выключи его в настройках игры (Геймплей → "
                               "ограничитель скорости), тогда работает этот.")

        def set_lim(v):
            self.cfg.truck_limit_kmh = float(v)
            self.cfg.save()
            self.app.status.message = (f"ограничитель тягача: {v:.0f} км/ч" if v else "ограничитель тягача выключен")

        sg_l = Segmented(right_l, [(0.0, "выкл"), (90.0, "90"), (130.0, "130"), (200.0, "200"), (300.0, "300"), (400.0, "400")],
                         lambda: float(getattr(self.cfg, "truck_limit_kmh", 0) or 0), set_lim)
        sg_l.pack(side="right")
        self.live.append(sg_l)
        opt_row("Деньги за заказы", "Доход за заказы: биржа грузов, быстрые заказы, нанятые водители. "
                "Мод — один файл autopilot_mod.scs: включи его один раз в менеджере модов профиля; "
                "всё, что меняется здесь, действует со следующего запуска игры.",
                "money", [(1, "×1"), (2, "×2"), (5, "×5"), (10, "×10")])
        def opt_slider(title, hint, key, lo, hi, step, fmt, cast):
            """Ползунок настройки мода: мод переписывается через 0,8 с после того, как отпустил."""
            right, _left = self._row(c, title, hint)
            want = {}

            def get():
                if key in want:
                    return want[key]
                from .gamemod import current
                return current()[key]

            def write():
                v = want.pop(key, None)
                if v is None:
                    return
                _bg_set(key, v)

            def put(v):
                want[key] = cast(v)
                job = want.get("_job")
                if job:
                    right.after_cancel(job)
                want["_job"] = right.after(800, write)

            sl = Slider(right, lo, hi, step, get, put, fmt)
            sl.pack(side="right")
            self.live.append(sl)

        opt_slider("Мощность тягача", "Тяга всех двигателей: быстрее разгон и подъёмы в горку. До ×15.",
                   "power", 1.0, 15.0, 0.5, "×{:g}", float)
        opt_slider("Максимальная скорость тягача", "Сколько тягач сможет разогнать на высшей передаче, до 400 км/ч. "
                   "Разгон на каждой передаче станет мягче — добавь мощность (примерно столько раз, во сколько "
                   "максималка выше 140: 300 — ×2,5, 400 — ×3 и больше).",
                   "top", 140, 400, 10, "{:.0f} км/ч", int)
        opt_row("Руль и тормоза", "Улучшено: на скорости игра меньше урезает поворот руля (автопилоту легче "
                "проходить повороты, клавиатурой рулится живее), тормоза на 40% сильнее.",
                "physics", [(False, "как в игре"), (True, "улучшено")])
        opt_row("Устойчивость", "Колёса держатся за дорогу: жёсткий стабилизатор и амортизаторы, прицеп и кабина "
                "почти не кренятся — фуру куда труднее положить на бок. Тормозить сам автопилот не будет.",
                "stable", [(False, "как в игре"), (True, "вкл")])
        opt_slider("Сцепление колёс в повороте", "Меньше — на большой скорости фуру сносит вбок, а не кладёт "
                   "на бок. Больше — держит дорогу крепче, но легче опрокинуться. В игре — ×1.",
                   "grip_k", 0.3, 3.0, 0.1, "×{:g}", float)
        self._action(c, "Починить тягач и прицеп", "Бесплатно и на месте: тягач, прицеп и груз — как новые. Нажми и сними игру с паузы "
                     "(Esc): игра быстро сохранится и загрузится на том же месте.", "Починить", self._repair, kind="accent")
        self._action(c, "Поставить на дорогу", "Застрял, съехал, упёрся в отбойник — фура с прицепом встанет на "
                     "ближайшую дорогу по пути, носом по ходу. Нажми и сними игру с паузы; когда откроется "
                     "список сохранений — «Загрузить» на верхнем.", "На дорогу", lambda: self._repair(to_road=True))
        self._switch(c, "Ставить на колёса сам", "auto_upright",
                     "Фура перевернулась и лежит 3 секунды — игра быстро сохранится и загрузится уже с фурой "
                     "на колёсах на ближайшей дороге по пути. Кнопка «Починить» тоже ставит на колёса, если фура лежит.",
                     get=lambda: bool(getattr(self.cfg, "auto_upright", True)))

        c = self._card("Проверка связи с игрой")
        self._action(c, "Проверить, слушает ли игра автопилот",
                     "Тягач на ручнике, автопилот выключен. Меню закроется, руль покачается, мигнёт "
                     "поворотник; итог появится здесь.", "Проверить", self._run_check, kind="accent")
        txt = tk.Text(c.body, height=7, width=10, bg=SIDE, fg=FG, bd=0, font=(MONO, -max(9, P(12))),
                      highlightthickness=1, highlightbackground=EDGE, highlightcolor=EDGE, wrap="word",
                      padx=P(10), pady=P(8), cursor=_cur("arrow"), state="disabled")
        txt.pack(side="top", fill="x", pady=(P(12), 0))
        self.live.append(_TextValue(txt, lambda: "\n".join(self.app.check_lines) or "Проверка ещё не запускалась."))

        c = self._card("Карта и журналы")
        self._action(c, "Карта", "Пересобрать после обновления игры или нового DLC с картой.",
                     "Пересобрать", self._rebuild)
        self.service_lbl = _lbl(c.body, CARD, "", BLUE, F(12), wraplength=c.inner_w)
        self._action(c, "Журналы поездок", "Пришли их, если что-то пошло не так.",
                     "Открыть папку", self._open_logs)

        c = self._card("Программа")
        self._action(c, "Закрыть программу автопилота", "Оверлей и автопилот выключатся, игра останется.",
                     "Выход", self._exit, kind="danger")

    # ---- Телефон и второй монитор
    def _sec_phone(self):
        rem = getattr(self.app, "remote", None)
        scr = getattr(self.app, "screens", None)
        c = self._card("Меню на телефоне")

        def set_remote(v):
            self.cfg.remote = bool(v)
            self.cfg.save()
            if rem is not None:
                if v:
                    rem.start()
                else:
                    rem.stop()
            self.win.after(200, lambda: self.show("phone") if self.win is not None else None)

        self._switch(c, "Меню на телефоне", "remote",
                     "Телефон в той же сети Wi-Fi управляет автопилотом и настройками. Всё идёт напрямую "
                     "ноутбук ↔ телефон, без интернета и чужих серверов.", set_=set_remote)
        if rem is None or not rem.running():
            self._info(c, lambda: (rem.error if rem is not None and rem.error and self.cfg.remote
                                   else "Выключено." if not self.cfg.remote else "Не запустилось."))
        else:
            if rem.net is None or time.time() - rem.net.get("t", 0) > 20:
                rem.refresh_net()                 # вдруг только что нажали «Разрешить» в брандмауэре
            tk.Frame(c.body, bg=EDGE, height=1).pack(side="top", fill="x", pady=P(11))
            row = tk.Frame(c.body, bg=CARD)
            row.pack(side="top", fill="x")
            qr = tk.Label(row, bg=CARD, bd=0)
            qr.pack(side="left", anchor="n")
            self.live.append(_QrValue(qr, rem.url, max(3, P(5))))
            txt = tk.Frame(row, bg=CARD)
            txt.pack(side="left", fill="both", expand=True, padx=(P(20), 0))
            wrap = c.inner_w - P(230)
            _lbl(txt, CARD, "Как открыть", FG, F(14)).pack(side="top", fill="x")
            _lbl(txt, CARD, "1. Телефон — в той же сети Wi-Fi, что и ноутбук.\n"
                            "2. Наведи камеру телефона на код и открой ссылку.\n"
                            "3. Поверни телефон боком и нажми квадратик слева сверху — на весь экран.\n"
                            "Ссылка только твоя: без неё страница не откроется.",
                 DIM, F(12), wraplength=wrap).pack(side="top", fill="x", pady=(P(3), P(10)))
            ent = tk.Entry(txt, bg=SIDE, fg=FG, bd=0, relief="flat", font=(MONO, -max(9, P(12))),
                           highlightthickness=1, highlightbackground=EDGE, highlightcolor=EDGE,
                           readonlybackground=SIDE, cursor=_cur("xterm"))
            ent.pack(side="top", fill="x", ipady=P(5))
            self.live.append(_EntryValue(ent, rem.url))
            btns = tk.Frame(txt, bg=CARD)
            btns.pack(side="top", fill="x", pady=(P(10), 0))

            def copy():
                self.win.clipboard_clear()
                self.win.clipboard_append(rem.url())
                self.note("ссылка скопирована", 3)

            Button(btns, "Скопировать ссылку", copy).pack(side="left")
            armed = {"t": 0.0}

            def new_link():
                if time.time() > armed["t"]:
                    armed["t"] = time.time() + 4
                    nb.set_text("Старая перестанет работать — ещё раз", kind="danger")
                    self.win.after(4000, lambda: nb.winfo_exists() and nb.set_text("Новая ссылка", kind="ghost"))
                    return
                rem.new_key()
                self.note("новая ссылка — открой её на телефоне заново", 6)
                self.show("phone")

            nb = Button(btns, "Новая ссылка", new_link, kind="ghost")
            nb.pack(side="left", padx=(P(10), 0))
            colors = {"ok": GREEN, "warn": ORANGE, "bad": RED}

            def fw():
                from .remote import fw_text
                if rem.net is None:
                    return "Проверяю брандмауэр Windows…", DIM
                t, k = fw_text(rem.net)
                return t, colors.get(k, ORANGE)
            lb = _lbl(c.body, CARD, "", ORANGE, F(12), wraplength=c.inner_w)
            lb.pack(side="top", fill="x", pady=(P(12), 0))
            self.live.append(_ColorValue(lb, fw))

            def seen():
                lc = rem.last_client
                if not lc:
                    return "Телефон ещё не заходил.", FAINT
                ago = time.time() - lc[1]
                if ago < 5:
                    return f"Телефон на связи ({lc[0]}).", GREEN
                if ago >= 60:
                    return f"Телефон заходил {int(ago // 60)} мин назад ({lc[0]}).", DIM
                return f"Телефон заходил {int(ago)} с назад ({lc[0]}).", DIM
            lb2 = _lbl(c.body, CARD, "", DIM, F(12), wraplength=c.inner_w)
            lb2.pack(side="top", fill="x", pady=(P(4), 0))
            self.live.append(_ColorValue(lb2, seen))

        c = self._card("Оверлей")
        self._switch(c, "Панель только на телефоне или втором экране", "overlay_to_aux",
                     "Пока телефон на связи или включён вспомогательный экран, скорость, мини-карта и состояние "
                     "автопилота — только там, поверх игры их нет. Выключи — будут и там, и поверх игры.")

        c = self._card("Второй монитор")
        n = scr.count() if scr is not None else 1
        if n < 2:
            self._info(c, lambda: "Второго монитора нет. Подключи его — программа сама спросит, сделать ли его "
                                  "вспомогательным экраном.")
        else:
            self._switch(c, "Вспомогательный экран", "second_screen",
                         "На втором мониторе — режим, скорость, что происходит и быстрые настройки. Щелчки по "
                         "нему не забирают фокус у игры, автопилот продолжает вести.",
                         get=lambda: self.cfg.second_screen == "да",
                         set_=lambda v: scr.set_enabled(bool(v)))
            if n > 2:
                right, _left = self._row(c, "Какой монитор", "Монитор с игрой — во вкладке «Считывание».")
                from .panel import second_index

                def set_mon(v):
                    self.cfg.second_screen_monitor = int(v)
                    scr.update()
                sg = Segmented(right, [(i, str(i)) for i in range(1, n + 1) if i != int(self.cfg.monitor)],
                               lambda: second_index(self.cfg, scr.mons), set_mon)
                sg.pack(side="right")
                self.live.append(sg)

    # ---- сброс раздела
    def _reset_text(self, key):
        if key == "functions":
            return "Клавиши по умолчанию"
        return "Сбросить раздел" if key in self.RESET else ""

    def _reset_click(self, key):
        btn = self.reset_btn
        if btn is None:
            return
        if time.time() > self.reset_armed:          # первое нажатие — переспросить
            self.reset_armed = time.time() + 4
            btn.set_text("Точно? Нажми ещё раз", kind="danger")
            self.win.after(4000, lambda: self._reset_disarm(btn, key))
            return
        self.reset_armed = 0.0
        if key == "functions":
            d = Keys()
            for name in d.__dataclass_fields__:
                setattr(self.cfg.keys, name, getattr(d, name))
            self.note("клавиши возвращены к начальным")
        else:
            d = Config()
            ctl = self.app.ctl.cfg
            for name in self.RESET.get(key, []):
                val = getattr(d, name)
                setattr(self.cfg, name, val)
                if name in self.CTL_ATTRS:
                    setattr(ctl, name, val)
            self.note("настройки раздела возвращены к начальным")
        self.cfg.save()
        self.show(key)

    def _reset_disarm(self, btn, key):
        if self.reset_btn is btn and btn.winfo_exists() and self.reset_armed:
            self.reset_armed = 0.0
            btn.set_text(self._reset_text(key), kind="ghost")

    # ---- зеркала
    def _calibrate_mirrors(self):
        """Снимок экрана без меню: пользователь обводит левое и правое зеркало."""
        import cv2
        import mss
        import numpy as np
        via_grab = self.grab is not None
        if via_grab:
            if self.app.mode != OFF:
                self.note("зеркала отмечают настоящей мышью — сначала останови тягач и выключи автопилот", 8)
                return
            # дальше нужна настоящая мышь и фокус: перехват снимаем, меню после разметки закроется
            self._grab_stop()
            self.nofocus = False
            self.app.menu_open = True
        win = self.win
        win.withdraw()
        self.root.update()
        time.sleep(0.35)
        from .overlay import monitor_rect
        mx, my, mw, mh = monitor_rect(self.cfg.monitor)
        with mss.mss() as sct:
            img = np.asarray(sct.grab({"left": mx, "top": my, "width": mw, "height": mh}))[:, :, :3]
        scale = 2 if mw > 1400 else 1
        small = cv2.resize(img, (mw // scale, mh // scale), interpolation=cv2.INTER_AREA)
        path = LOGS / "_mirrors.png"
        path.parent.mkdir(exist_ok=True)
        cv2.imwrite(str(path), small)
        if not via_grab:
            win.deiconify()

        top = tk.Toplevel(self.root, bg=PANEL)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        cw, ch = mw // scale, mh // scale
        top.geometry(f"{cw}x{ch + 44}+{mx + (mw - cw) // 2}+{my + (mh - ch - 44) // 2}")
        photo = tk.PhotoImage(file=str(path))
        cv = tk.Canvas(top, width=cw, height=ch, highlightthickness=0, bd=0, cursor="crosshair")
        cv.pack()
        cv.create_image(0, 0, image=photo, anchor="nw")
        cv.photo = photo
        hint = tk.Label(top, text="", bg=PANEL, fg=FG, font=(FONT_B, -16))
        hint.pack(fill="x", pady=8)
        sides = ["left", "right"]
        names = {"left": "ЛЕВОЕ", "right": "ПРАВОЕ"}
        state = {"i": 0, "start": None, "rect": None, "done": {}}
        for side in sides:                                  # текущие области — пунктиром
            fr = getattr(self.cfg, f"mirror_{side}")
            cv.create_rectangle(fr[0] * cw, fr[1] * ch, fr[2] * cw, fr[3] * ch, outline="#7f8b98", dash=(4, 4))

        def show_hint():
            if state["i"] < len(sides):
                hint.config(text=f"Обведи {names[sides[state['i']]]} зеркало (зажми и тяни). Esc — отмена, "
                                 f"пробел — оставить как было")
        show_hint()

        def press(e):
            state["start"] = (e.x, e.y)
            state["rect"] = cv.create_rectangle(e.x, e.y, e.x, e.y, outline=GREEN, width=2)

        def drag(e):
            if state["rect"] is not None:
                x0, y0 = state["start"]
                cv.coords(state["rect"], x0, y0, e.x, e.y)

        def release(e):
            if state["start"] is None:
                return
            x0, y0 = state["start"]
            x1, x2 = sorted((x0, e.x))
            y1, y2 = sorted((y0, e.y))
            state["start"] = None
            if x2 - x1 < 15 or y2 - y1 < 15:
                cv.delete(state["rect"])
                return
            state["done"][sides[state["i"]]] = [round(x1 / cw, 4), round(y1 / ch, 4), round(x2 / cw, 4), round(y2 / ch, 4)]
            nxt()

        def nxt(_=None):
            state["i"] += 1
            if state["i"] >= len(sides):
                for side, fr in state["done"].items():
                    setattr(self.cfg, f"mirror_{side}", fr)
                self.cfg.save()
                self.note("зеркала отмечены" if state["done"] else "зеркала без изменений", 5)
                top.destroy()
            else:
                show_hint()

        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", drag)
        cv.bind("<ButtonRelease-1>", release)
        top.bind("<space>", nxt)
        top.bind("<Escape>", lambda e: top.destroy())
        if via_grab:
            top.bind("<Destroy>", lambda e: self.root.after(0, self.close) if e.widget is top else None)
            top.update_idletasks()
            _to_front(_user32.GetParent(top.winfo_id()) or top.winfo_id())
        top.focus_force()

    # ---- сервис
    def _run_check(self):
        # игра слушает устройство автопилота только в фокусе — закрываем меню и возвращаемся в игру
        self.app.check_lines = [f"проверяю… результат будет здесь ({key_label(self.cfg.keys.menu)} → Сервис)"]
        self.app.check_request = True
        self.close()

    def _repair(self, to_road: bool = False):
        """Бесплатный ремонт (repair.py). Игра берёт быстрое сохранение только в фокусе — меню закрываем."""
        from . import actions
        actions.repair(self.app, to_road=to_road)
        self.close()

    def _rebuild(self):
        self._service_note("Собираю карту…")

        def work():
            try:
                from .map.build import build
                build(self.cfg.game_dir)
                msg = "Карта собрана — перезапусти программу."
            except Exception as exc:
                msg = f"Ошибка: {exc}"
            self.root.after(0, lambda: self._service_note(msg))

        threading.Thread(target=work, daemon=True).start()

    def _service_note(self, text):
        lb = self.service_lbl
        if lb is None or self.win is None or not lb.winfo_exists():
            return
        lb.config(text=text)
        # строка стоит сразу под «Карта»: первые три элемента карточки — строка, черта, строка
        kids = lb.master.winfo_children()
        after = kids[0] if kids and kids[0] is not lb else None
        if after is not None:
            lb.pack(side="top", fill="x", pady=(P(6), 0), after=after)
        else:
            lb.pack(side="top", fill="x", pady=(P(6), 0))

    def _open_logs(self):
        d = LOGS
        d.mkdir(exist_ok=True)
        os.startfile(d)

    # ---------------- клавиши
    def start_capture(self, btn: BindButton):
        self._stop_capture()
        self.capturing = btn
        self.app.kb.paused = True
        self.cap_base = {v for v in CAPTURE_VKS if _key_down(v)}
        btn.refresh(capturing=True)
        self.note("нажми новую клавишу · Esc — отмена", 30)
        if self.grab is not None:
            self.grab.capture = True             # клавишу отдаст перехват (и не пустит её в игру)
        else:
            self.win.after(30, self._capture_tick)

    def _capture_tick(self):
        btn = self.capturing
        if btn is None or self.win is None:
            return
        if _key_down(VK_ESC):
            self._stop_capture()
            return
        down = {v for v in CAPTURE_VKS if _key_down(v)}
        self.cap_base &= down                    # отпущенные больше не мешают
        new = sorted(down - self.cap_base - {VK_ESC})
        if new:
            self._capture_done(btn, new[0])
            return
        self.win.after(20, self._capture_tick)

    def _capture_done(self, btn: BindButton, vk: int):
        self.app.kb.block.add(vk)                # не сработать сразу, пока её держат
        self.capturing = None
        if self.grab is not None:
            self.grab.capture = False
        self.assign(btn.key, vk_name(vk))
        self._wait_release(vk)

    def _capture_key(self, vk: int):
        """Клавиша из перехвата (меню без фокуса)."""
        btn = self.capturing
        if btn is None or self.win is None:
            return
        if vk == VK_ESC:
            self._stop_capture()
        elif vk in CAPTURE_VKS and btn.winfo_exists():
            self._capture_done(btn, vk)

    def _wait_release(self, vk):
        # пока клавишу держат, горячие клавиши молчат — иначе она тут же сработает
        if _key_down(vk):
            self.root.after(30, lambda: self._wait_release(vk))
        else:
            self.root.after(150, lambda: setattr(self.app.kb, "paused", False))

    def _stop_capture(self):
        if self.grab is not None:
            self.grab.capture = False
        if self.capturing is not None:
            btn, self.capturing = self.capturing, None
            if btn.winfo_exists():
                btn.refresh()
            self.note("", 0)
        self.root.after(150, lambda: setattr(self.app.kb, "paused", self.capturing is not None))

    def assign(self, key: str, name: str):
        keys = self.cfg.keys
        note = ""
        if name:
            if name == keys.menu and key != "menu":
                self.note(f"{key_label(name)} открывает меню — выбери другую")
                for b in self.binds.values():
                    b.refresh()
                return
            for other in keys.__dataclass_fields__:
                if other != key and getattr(keys, other) == name:
                    setattr(keys, other, "")
                    note = f"{key_label(name)} была у другой функции — там клавиша снята"
            busy = game_conflict(name)
            if not note and busy:
                note = f"в игре на {key_label(name)} тоже есть действие: {busy}"
            elif not note and name in _GAME_KEYS and not game_bindings():
                note = f"{key_label(name)} скорее всего занята в игре — проверь её настройки управления"
        if key == "menu" and not name:
            name = keys.menu                     # без клавиши меню не открыть
            note = "у меню клавиша должна быть"
        setattr(keys, key, name)
        if key == "menu" and self.grab is not None:
            self.grab.menu_vk = vk_code(name)    # закрывать меню теперь будет новая клавиша
        self.cfg.save()
        self.note(note)
        for b in self.binds.values():
            b.refresh()

    # ---------------- обновление
    def _chips(self, s):
        if not s.game:
            game = ("игра", "не запущена", FAINT)
        elif not s.device_active:
            game = ("игра", "устройство не активно", ORANGE)
        else:
            game = ("игра", "на связи", GREEN)
        if self._traffic_ok():
            cars = ("машины", "из памяти игры", GREEN)
        elif self.app.vision is not None:
            cars = ("машины", "по камере", BLUE)
        else:
            cars = ("машины", "нет данных", ORANGE)
        return [("режим", s.mode, MODE_COLOR.get(s.mode, DIM)), game, cars]

    def _refresh(self, token=None):
        if token is not None and token != self._ref_token:
            return
        token = self._ref_token
        if self.win is None or not self.win.winfo_exists() or not self.shown:
            return
        s = self.app.status
        # автопилот не возвращает фокус игре, пока активно окно меню (пользователь в нём работает)
        self.app.menu_open = _is_ours(_user32.GetForegroundWindow())
        try:
            self.header.show(MODE_COLOR.get(s.mode, DIM), self._chips(s))
            warn = s.mode != OFF and self.app.menu_open
            if warn != self._warn_on:
                self._warn_on = warn
                if warn:
                    self.warn_lbl.pack(side="top", fill="x", before=self.body)
                else:
                    self.warn_lbl.pack_forget()
            note = self.note_text if time.time() < self.note_until else ""
            if self.note_lbl.cget("text") != note:
                self.note_lbl.config(text=note)
        except tk.TclError:
            pass
        for item in self.live:
            try:
                item.refresh()
            except tk.TclError:
                pass
        self.win.after(250, lambda: self._refresh(token))


class _Value:
    """Подпись, текст которой берётся из функции."""

    def __init__(self, label, get):
        self.label, self.get = label, get

    def refresh(self):
        t = self.get()
        if self.label.cget("text") != t:
            self.label.config(text=t)


class _ColorValue(_Value):
    """Подпись, у которой из функции берутся и текст, и цвет."""

    def refresh(self):
        t, col = self.get()
        if self.label.cget("text") != t:
            self.label.config(text=t)
        if self.label.cget("fg") != col:
            self.label.config(fg=col)


class _EntryValue(_Value):
    """Поле со ссылкой (только для чтения, можно выделить и скопировать)."""

    shown = None

    def refresh(self):
        t = self.get()
        if t != self.shown:
            self.shown = t
            self.label.config(state="normal")
            self.label.delete(0, "end")
            self.label.insert(0, t)
            self.label.config(state="readonly")


class _QrValue(_Value):
    """QR-код ссылки; рисуется заново, если ссылка поменялась (адрес ноутбука, новый ключ)."""

    shown = None

    def __init__(self, label, get, scale):
        super().__init__(label, get)
        self.scale = scale

    def refresh(self):
        t = self.get()
        if t != self.shown:
            self.shown = t
            from .remote import qr_b64
            img = tk.PhotoImage(data=qr_b64(t, self.scale))
            self.label.config(image=img)
            self.label.image = img


class _TextValue(_Value):
    """Поле вывода (только для чтения)."""

    shown = None

    def refresh(self):
        t = self.get()
        if t != self.shown:
            self.shown = t
            self.label.config(state="normal")
            self.label.delete("1.0", "end")
            self.label.insert("1.0", t)
            self.label.config(state="disabled")
