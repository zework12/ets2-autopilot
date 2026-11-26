"""Второй монитор как вспомогательный экран, вопрос про него и окно с QR-кодом для телефона.

* Screens раз в 3 с смотрит, сколько мониторов. Появился второй — один раз спрашивает
  «сделать его вспомогательным экраном?» (Да / Нет, больше не спрашивать; ответ — cfg.second_screen).
  Спрашивает, только когда игра не в фокусе (или открыто меню): окно вопроса забирает фокус.
* Panel — окно на весь второй монитор: режим, скорость, что происходит и те же настройки, что на
  телефоне (remote.controls). Окно не активируется (WS_EX_NOACTIVATE): щелчок по нему не уводит фокус
  у игры, автопилот продолжает вести.
* QrWindow — ссылка и QR-код для телефона (из меню значка у часов).

Элементы — из меню (menu.py), стиль тот же.
"""
from __future__ import annotations

import math
import os
import time
import tkinter as tk

from . import actions
from . import menu as M
from .menu import (CARD, CARD_HI, DIM, EDGE, F, FAINT, FG, FONT_B, GREEN, ORANGE, PANEL, RED, SIDE, Button,
                   Card, P, Segmented, Slider, Switch, _lbl, _rrect)

BLUE = M.BLUE
MODE_COL = {"full": GREEN, "steer": BLUE, "off": DIM}
MODE_TXT = {"full": "Руль и скорость", "steer": "Только руль", "off": "Выключен"}


def monitors() -> list[tuple[int, int, int, int]]:
    """Мониторы (x, y, ширина, высота) в том же порядке, что «Монитор с игрой» (mss).
    ETS2AP_FAKE_MONITORS="0,0,1920,1080;-4000,0,1280,720" — для проверки без второго монитора."""
    fake = os.environ.get("ETS2AP_FAKE_MONITORS")
    if fake:
        return [tuple(int(v) for v in m.split(",")) for m in fake.split(";") if m.strip()]
    try:
        import warnings
        import mss
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with (getattr(mss, "MSS", None) or mss.mss)() as s:
                return [(m["left"], m["top"], m["width"], m["height"]) for m in s.monitors[1:]]
    except Exception:
        u = M._user32
        return [(0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1))]


def second_index(cfg, mons) -> int:
    """Номер (с 1) монитора для вспомогательного экрана; 0 — второго нет."""
    if len(mons) < 2:
        return 0
    game = max(1, min(int(cfg.monitor), len(mons)))
    want = int(getattr(cfg, "second_screen_monitor", 0) or 0)
    if 1 <= want <= len(mons) and want != game:
        return want
    return next(i for i in range(1, len(mons) + 1) if i != game)


def set_scale(root, cfg):
    """Масштаб элементов — тот же расчёт, что у меню (menu.open), чтобы окна не спорили."""
    from .overlay import monitor_rect
    _mx, _my, mw, mh = monitor_rect(cfg.monitor)
    try:
        dpi = float(root.winfo_fpixels("1i")) / 96.0
    except Exception:
        dpi = 1.0
    M._K = max(0.7, min(dpi, 2.0, (mw - 40) / M.BASE_W, (mh - 60) / M.BASE_H))


def _game_in_front() -> bool:
    u = M._user32
    g = u.FindWindowW(None, M.GAME_TITLE)
    return bool(g) and u.GetForegroundWindow() == g and not u.IsIconic(g)


# ---------------------------------------------------------------- общие кусочки
class ModeBar(tk.Canvas):
    """Три больших кнопки режима: Вкл / Только руль / Выкл."""

    CELLS = [("full", "Вкл"), ("steer", "Только руль"), ("off", "Выкл")]

    def __init__(self, parent, app, width, height, bg=SIDE):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.app, self.w, self.h = app, width, height
        self.cur = None
        self.pending = (None, 0.0)
        self.bind("<Button-1>", self._click)
        self.refresh()

    def _cells(self):
        pad, gap = P(4), P(5)
        ws = [1.0, 1.3, 1.0]
        unit = (self.w - 2 * pad - 2 * gap) / sum(ws)
        x = pad
        for (key, lab), k in zip(self.CELLS, ws):
            yield key, lab, x, x + unit * k
            x += unit * k + gap

    def _click(self, e):
        for key, _lab, x1, x2 in self._cells():
            if x1 <= e.x < x2:
                msg = actions.set_mode(self.app, key)
                if msg:
                    self.app.status.message = msg
                else:
                    self.pending = (key, time.time() + 2.0)
                self.refresh()
                break

    def refresh(self):
        cur = actions.MODE_NAMES.get(self.app.mode, "off")
        pk, pt = self.pending
        if pk and time.time() < pt and pk != cur:
            cur = pk
        if cur == self.cur:
            return
        self.cur = cur
        self.delete("all")
        _rrect(self, 1, 1, self.w - 1, self.h - 1, P(13), fill=PANEL, outline=EDGE)
        fills = {"full": (M.GREEN_DARK, GREEN), "steer": ("#16354d", BLUE), "off": (CARD_HI, DIM)}
        for key, lab, x1, x2 in self._cells():
            on = key == cur
            if on:
                f, o = fills[key]
                _rrect(self, x1, P(4), x2, self.h - P(4), P(10), fill=f, outline=o)
            self.create_text((x1 + x2) / 2, self.h / 2, text=lab, fill=FG if on else DIM, font=F(17, FONT_B))


class StatusBox:
    """Левая колонка: шапка, режим, скорость, потолок, что происходит, плашки."""

    def __init__(self, parent, app, width, compact=False):
        self.app = app
        self.w = width
        f = tk.Frame(parent, bg=SIDE)
        self.frame = f
        top = tk.Canvas(f, width=width, height=P(54), bg=SIDE, highlightthickness=0, bd=0)
        top.pack(side="top", anchor="w")
        self.bar = _rrect(top, 0, P(8), P(5), P(50), P(2), fill=DIM, outline="")
        top.create_text(P(18), P(18), text="АВТОПИЛОТ ETS2", fill=DIM, anchor="w", font=F(11, FONT_B))
        self.title = top.create_text(P(18), P(40), text="", fill=FG, anchor="w", font=F(19, FONT_B))
        self.top = top
        self.modes = ModeBar(f, app, width, P(62))
        self.modes.pack(side="top", pady=(P(14), P(16)))

        sp = tk.Canvas(f, width=width, height=P(120), bg=SIDE, highlightthickness=0, bd=0)
        sp.pack(side="top")
        self.spd = sp.create_text(0, P(60), text="—", fill=FG, anchor="w", font=F(96, FONT_B))
        self.tgt = sp.create_text(0, 0, text="", fill=FG, anchor="sw", font=F(17, FONT_B))
        self.unit = sp.create_text(0, 0, text="км/ч", fill=DIM, anchor="nw", font=F(14))
        r = P(42)
        cx, cy = width - r - P(4), P(60)
        self.sign = [sp.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#ffffff", outline="#e3262d", width=P(7)),
                     sp.create_text(cx, cy, text="", fill="#111111", font=F(26, FONT_B))]
        self.sp = sp

        ceil = tk.Frame(f, bg=SIDE)
        ceil.pack(side="top", fill="x", pady=(P(12), P(14)))
        Button(ceil, "  −5  ", lambda: actions.speed_step(app, -5), bg=SIDE).pack(side="left")
        Button(ceil, "  +5  ", lambda: actions.speed_step(app, 5), bg=SIDE).pack(side="right")
        mid = tk.Frame(ceil, bg=SIDE)
        mid.pack(side="left", expand=True)
        _lbl(mid, SIDE, "ПОТОЛОК", FAINT, F(11, FONT_B), anchor="center").pack()
        self.max = _lbl(mid, SIDE, "", FG, F(17, FONT_B), anchor="center")
        self.max.pack()

        self.msg = _lbl(f, SIDE, "", FG, F(15), wraplength=width)
        self.msg.pack(side="top", fill="x")
        self.msg2 = _lbl(f, SIDE, "", DIM, F(13), wraplength=width)
        self.msg2.pack(side="top", fill="x", pady=(P(4), 0))
        self.warn = _lbl(f, SIDE, "", ORANGE, F(13), wraplength=width)
        self.warn.pack(side="top", fill="x", pady=(P(4), 0))
        self.chips = tk.Canvas(f, width=width, height=P(30), bg=SIDE, highlightthickness=0, bd=0)
        self.chips.pack(side="bottom", pady=(P(10), 0))
        # мини-карта и крен — как в оверлее (пока панель здесь, поверх игры их нет)
        self.map_h = min(int(width * 0.8), P(320))
        self.map = tk.Canvas(f, width=width, height=self.map_h, bg=SIDE, highlightthickness=0, bd=0)
        self.map.pack(side="top", pady=(P(16), 0))
        self._sig = None

    def _set(self, lb, text):
        if lb.cget("text") != text:
            lb.config(text=text)

    def refresh(self):
        app, s = self.app, self.app.status
        m = actions.MODE_NAMES.get(s.mode, "off")
        self.top.itemconfig(self.bar, fill=MODE_COL[m])
        self.top.itemconfig(self.title, text=MODE_TXT[m] if s.game else "Игра не запущена")
        self.modes.refresh()
        sp = self.sp
        sp.itemconfig(self.spd, text=f"{abs(s.speed_kmh):.0f}" if s.game else "—")
        x2 = sp.bbox(self.spd)[2] if sp.bbox(self.spd) else P(60)
        sp.coords(self.tgt, x2 + P(14), P(58))
        sp.coords(self.unit, x2 + P(14), P(62))
        sp.itemconfig(self.tgt, text=f"→ {s.target_kmh:.0f}" if s.game and s.mode != actions.OFF and s.target_kmh > 0
                      else "")
        lim = s.limit_kmh if s.game else 0
        for it in self.sign:
            sp.itemconfig(it, state="normal" if lim > 1 else "hidden")
        sp.itemconfig(self.sign[1], text=f"{lim:.0f}")
        self._set(self.max, f"{app.ctl.cfg.max_speed_kmh:.0f} км/ч")
        banner = s.banner if s.banner and s.banner_until > time.time() else ""
        main = banner or s.message or s.why or ""
        self._set(self.msg, main)
        self.msg.config(fg=ORANGE if banner and s.banner_warn else FG)
        extra = " · ".join(x for x in (s.why if s.why != main else "", s.lead, s.rest, s.route) if x)
        self._set(self.msg2, extra)
        self._set(self.warn, s.warnings[-1] if s.warnings else "")
        self._draw_map(s)
        game = (("игра", "не запущена", FAINT) if not s.game else ("игра", "на связи", GREEN) if s.device_active
                else ("игра", "устройство не активно", ORANGE))
        src = actions.cars_source(app)
        cars = ("машины", {"memory": "из памяти игры", "camera": "по камере"}.get(src, "нет данных"),
                {"memory": GREEN, "camera": BLUE}.get(src, ORANGE))
        sig = (game, cars)
        if sig != self._sig:
            self._sig = sig
            c = self.chips
            c.delete("all")
            x, ch, cy = 0, P(28), P(15)
            for cap, val, col in sig:
                wc, wv = M._tw(c, cap + " ", F(12)), M._tw(c, val, F(12, FONT_B))
                cw = P(12) + P(16) + wc + wv + P(13)
                _rrect(c, x + 1, cy - ch // 2, x + cw, cy + ch // 2, ch // 2, fill=CARD, outline=EDGE)
                c.create_oval(x + P(12), cy - P(4), x + P(20), cy + P(4), fill=col, outline="")
                c.create_text(x + P(28), cy, text=cap, fill=DIM, anchor="w", font=F(12))
                c.create_text(x + P(28) + wc, cy, text=val, fill=FG, anchor="w", font=F(12, FONT_B))
                x += cw + P(8)


def _map_draw(self, s):
    from types import SimpleNamespace
    from .overlay import Overlay
    c, w, h = self.map, self.w, self.map_h
    c.delete("all")
    k = M._K * 1.4
    Overlay._minimap(SimpleNamespace(cfg=self.app.cfg), c, 0, 0, w, h, k, s)
    if s.game:
        roll = abs(float(s.roll_deg))
        col = GREEN if roll < 3 else ORANGE if roll < 6 else RED
        slope = abs(math.tan(math.radians(float(s.pitch_deg)))) * 100.0
        c.create_text(P(14), h - P(14), text=f"крен {roll:.1f}°", fill=col, anchor="sw", font=F(15, FONT_B))
        c.create_text(w - P(14), h - P(14), text=f"уклон {slope:.0f}%", fill=DIM, anchor="se", font=F(13))


StatusBox._draw_map = _map_draw


def build_controls(parent, app, ctrls, width, hints=True, on_change=None):
    """Карточка с настройками (из remote.controls) элементами меню. Возвращает [виджеты для refresh]."""
    from .remote import slider_fmt
    card = Card(parent, width)
    card.pack(side="top", anchor="w")
    live = []
    rows = []
    for i, c in enumerate(ctrls):
        if i:
            tk.Frame(card.body, bg=EDGE, height=1).pack(side="top", fill="x", pady=P(9))
        row = tk.Frame(card.body, bg=CARD)
        row.pack(side="top", fill="x")
        wide = c["kind"] == "choice" and len(c.get("options", [])) > 4     # длинный выбор — под названием
        right = tk.Frame(row, bg=CARD)
        left = tk.Frame(row, bg=CARD)
        if wide:
            left.pack(side="top", fill="x")
            right.pack(side="top", anchor="e", pady=(P(8), 0))
        else:
            right.pack(side="right", padx=(P(14), 0))
            left.pack(side="left", fill="x", expand=True)
        labs = [_lbl(left, CARD, c["title"], FG, F(14))]
        labs[0].pack(side="top", fill="x")
        if hints and c.get("hint"):
            labs.append(_lbl(left, CARD, c["hint"], DIM, F(12)))
            labs[1].pack(side="top", fill="x", pady=(P(2), 0))
        rows.append((None if wide else right, labs))

        def setter(c=c):
            def s(v):
                msg = c["set"](v)
                if msg:
                    app.status.message = msg
                if on_change:
                    on_change()
            return s
        k = c["kind"]
        if k == "switch":
            w = Switch(right, c["get"], setter())
        elif k == "choice":
            w = Segmented(right, c["options"], c["get"], setter())
        elif k == "slider":
            want = {}

            def get(c=c, want=want):
                return want["v"] if "v" in want else c["get"]()

            def put(v, c=c, want=want, right=right, s=setter()):
                want["v"] = v
                if want.get("job"):
                    right.after_cancel(want["job"])

                def commit():
                    want.pop("job", None)
                    s(want.pop("v"))
                want["job"] = right.after(600, commit)       # мод переписывается, когда отпустил
            w = Slider(right, c["lo"], c["hi"], c["step"], get, put, slider_fmt(c), width=P(150))
        elif k == "button":
            w = Button(right, c.get("label") or c["title"], lambda s=setter(): s(True),
                       kind=c.get("style") or "normal")
        else:
            continue
        w.pack(side="right")
        if k != "button":
            live.append(w)
    parent.update_idletasks()
    for right, labs in rows:
        avail = card.inner_w if right is None else max(P(120), card.inner_w - right.winfo_reqwidth() - P(16))
        for lb in labs:
            lb.config(wraplength=avail)
    parent.update_idletasks()
    card.fit()
    return live


# ---------------------------------------------------------------- вспомогательный экран
class Panel:
    def __init__(self, root, app, rect):
        self.root, self.app, self.rect = root, app, rect
        mx, my, mw, mh = rect
        set_scale(root, app.cfg)
        w = tk.Toplevel(root, bg=PANEL)
        self.win = w
        w.withdraw()
        w.overrideredirect(True)
        w.geometry(f"{mw}x{mh}+{mx}+{my}")
        from .remote import SECTIONS, controls
        ctrls = controls(app)
        hints = mh >= 900

        pad = P(24)
        left_w = max(P(340), min(P(460), int(mw * 0.3)))
        side = tk.Frame(w, bg=SIDE, width=left_w + 2 * pad)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.status = StatusBox(side, app, left_w)
        self.status.frame.pack(side="top", fill="both", expand=True, padx=pad, pady=pad)
        tk.Frame(w, bg=EDGE, width=1).pack(side="left", fill="y")

        body = tk.Frame(w, bg=PANEL)
        body.pack(side="left", fill="both", expand=True, padx=pad, pady=pad)
        n = len(SECTIONS)
        col_w = int((mw - left_w - 2 * pad - 1 - 2 * pad - (n - 1) * P(18)) / n)
        self.live = []
        for i, (key, title) in enumerate(SECTIONS):
            col = tk.Frame(body, bg=PANEL, width=col_w)
            col.pack(side="left", fill="y", anchor="n", padx=(0 if i == 0 else P(18), 0))
            _lbl(col, PANEL, title.upper(), FAINT, F(11, FONT_B)).pack(side="top", anchor="w", padx=P(4),
                                                                        pady=(0, P(7)))
            if key == "service":
                _lbl(col, PANEL, "Для полного функционала включи мод «Автопилот: деньги, мощность, руль» в "
                     "менеджере модов игры.", ORANGE, F(12, FONT_B), wraplength=col_w).pack(
                         side="top", anchor="w", padx=P(4), pady=(0, P(8)))
            self.live += build_controls(col, app, [c for c in ctrls if c["sec"] == key], col_w, hints=hints,
                                        on_change=self._changed)
        w.deiconify()
        w.update_idletasks()
        try:
            hwnd = int(w.frame(), 16)
            M._add_exstyle(hwnd, M.WS_EX_NOACTIVATE | M.WS_EX_TOOLWINDOW)
            self.hwnd = hwnd
        except Exception:
            self.hwnd = 0
        self._save_t = 0.0
        self._tick()

    def _changed(self):
        self._save_t = time.time() + 1.0

    def _tick(self):
        if self.win is None:
            return
        try:
            self.status.refresh()
            for it in self.live:
                it.refresh()
        except tk.TclError:
            return
        if self._save_t and time.time() > self._save_t:
            self._save_t = 0.0
            try:
                self.app.cfg.save()
            except Exception:
                pass
        self.win.after(250, self._tick)

    def destroy(self):
        w, self.win = self.win, None
        if w is not None:
            try:
                w.destroy()
            except tk.TclError:
                pass


# ---------------------------------------------------------------- окошки
def _dialog(root, rect, width):
    """Пустое окно в стиле меню по центру монитора: (окно, тело)."""
    mx, my, mw, mh = rect
    t = tk.Toplevel(root, bg=EDGE)
    t.withdraw()
    t.overrideredirect(True)
    t.attributes("-topmost", True)
    inner = tk.Frame(t, bg=PANEL)
    inner.pack(fill="both", expand=True, padx=1, pady=1)
    body = tk.Frame(inner, bg=PANEL, width=width)
    body.pack(fill="both", expand=True, padx=P(26), pady=P(22))

    def show():
        t.update_idletasks()
        w, h = t.winfo_reqwidth(), t.winfo_reqheight()
        t.geometry(f"+{mx + (mw - w) // 2}+{my + (mh - h) // 3}")
        t.deiconify()
        t.update_idletasks()
        try:
            hwnd = int(t.frame(), 16)
            M._round_window(hwnd)
            M._to_front(hwnd)
        except Exception:
            pass
        t.focus_force()
    return t, body, show


class QrWindow:
    """Ссылка и QR-код для телефона."""

    def __init__(self, root, app, remote):
        from .overlay import monitor_rect
        from .remote import fw_text, qr_b64
        set_scale(root, app.cfg)
        t, body, show = _dialog(root, monitor_rect(app.cfg.monitor), P(560))
        self.top = t
        _lbl(body, PANEL, "АВТОПИЛОТ ETS2", DIM, F(11, FONT_B)).pack(anchor="w")
        _lbl(body, PANEL, "Меню на телефоне", FG, F(21, FONT_B)).pack(anchor="w", pady=(P(2), P(14)))
        row = tk.Frame(body, bg=PANEL)
        row.pack(fill="x")
        if not remote.running():
            _lbl(row, PANEL, remote.error or "Меню на телефоне выключено — включи в меню: «Телефон».",
                 ORANGE, F(14), wraplength=P(480)).pack(anchor="w")
        else:
            url = remote.url()
            img = tk.PhotoImage(data=qr_b64(url, scale=max(4, P(7))))
            q = tk.Label(row, image=img, bg=PANEL, bd=0)
            q.image = img
            q.pack(side="left", anchor="n")
            txt = tk.Frame(row, bg=PANEL)
            txt.pack(side="left", fill="both", expand=True, padx=(P(20), 0))
            steps = ("1. Телефон — в той же сети Wi-Fi, что и ноутбук.\n"
                     "2. Наведи камеру телефона на код и открой ссылку.\n"
                     "3. Поверни телефон боком и нажми квадратик слева сверху — на весь экран.")
            _lbl(txt, PANEL, steps, FG, F(14), wraplength=P(300)).pack(anchor="w")
            fw, kind = fw_text(remote.net)
            self.fw = _lbl(txt, PANEL, fw, {"ok": GREEN, "bad": RED}.get(kind, ORANGE), F(12), wraplength=P(300))
            self.fw.pack(anchor="w", pady=(P(14), 0))
            e = tk.Entry(body, bg=SIDE, fg=FG, bd=0, relief="flat", font=(M.MONO, -max(9, P(12))),
                         highlightthickness=1, highlightbackground=EDGE, highlightcolor=EDGE, readonlybackground=SIDE,
                         width=len(url) + 2)
            e.insert(0, url)
            e.config(state="readonly")
            e.pack(anchor="w", fill="x", pady=(P(14), 0), ipady=P(5))
            self.url = url
        btns = tk.Frame(body, bg=PANEL)
        btns.pack(fill="x", pady=(P(18), 0))
        Button(btns, "Закрыть", self.close, bg=PANEL).pack(side="right")
        if remote.running():
            self.copy_btn = Button(btns, "Скопировать ссылку", self._copy, kind="accent", bg=PANEL)
            self.copy_btn.pack(side="right", padx=(0, P(10)))
        t.bind("<Escape>", lambda e: self.close())
        show()

    def _copy(self):
        self.top.clipboard_clear()
        self.top.clipboard_append(self.url)
        self.copy_btn.set_text("Скопировано")

    def close(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass


class AskWindow:
    """«Обнаружен второй монитор — сделать его вспомогательным экраном?»"""

    def __init__(self, root, app, rect, answer):
        set_scale(root, app.cfg)
        t, body, show = _dialog(root, rect, P(520))
        self.top, self.answer = t, answer
        _lbl(body, PANEL, "АВТОПИЛОТ ETS2", DIM, F(11, FONT_B)).pack(anchor="w")
        _lbl(body, PANEL, "Обнаружен второй монитор", FG, F(21, FONT_B)).pack(anchor="w", pady=(P(2), P(10)))
        _lbl(body, PANEL, "Сделать его вспомогательным экраном? На нём будет панель автопилота: режим, скорость, "
             "что происходит и быстрые настройки. Щелчки по ней не забирают фокус у игры.\n"
             "Поменять можно в меню: «Телефон».", DIM, F(14), wraplength=P(500)).pack(anchor="w")
        btns = tk.Frame(body, bg=PANEL)
        btns.pack(fill="x", pady=(P(20), 0))
        Button(btns, "Нет, больше не спрашивать", lambda: self._done("нет"), bg=PANEL).pack(side="right")
        Button(btns, "Да", lambda: self._done("да"), kind="accent", bg=PANEL).pack(side="right", padx=(0, P(10)))
        t.bind("<Escape>", lambda e: self._done(""))          # Esc — спросить в другой раз
        show()

    def _done(self, v):
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        self.answer(v)


class Screens:
    """Следит за мониторами: вопрос про второй и сам вспомогательный экран."""

    def __init__(self, root, app):
        self.root, self.app, self.cfg = root, app, app.cfg
        self.panel: Panel | None = None
        self.ask: AskWindow | None = None
        self.qr: QrWindow | None = None
        self.asked = False                      # в этот запуск уже спросили (Esc — спросим в следующий)
        self.mons: list = []
        root.after(1500, self._tick)

    def count(self) -> int:
        return len(self.mons)

    def enabled(self) -> bool:
        return self.cfg.second_screen == "да"

    def set_enabled(self, on: bool):
        self.cfg.second_screen = "да" if on else "нет"
        self.cfg.save()
        self.update()

    def show_qr(self):
        if self.qr is not None:
            self.qr.close()
        rem = getattr(self.app, "remote", None)
        if rem is None:
            return
        self.qr = QrWindow(self.root, self.app, rem)

    def _answer(self, v):
        self.ask = None
        if v:
            self.cfg.second_screen = v
            self.cfg.save()
        self.update()

    def update(self):
        try:
            self.mons = monitors()
        except Exception:
            self.mons = []
        idx = second_index(self.cfg, self.mons)
        want = self.enabled() and idx > 0
        rect = tuple(self.mons[idx - 1]) if idx else None
        if self.panel is not None and (not want or self.panel.rect != rect or self.panel.win is None):
            self.panel.destroy()
            self.panel = None
        if want and self.panel is None:
            try:
                self.panel = Panel(self.root, self.app, rect)
            except Exception:
                import traceback
                traceback.print_exc()
                self.panel = None
        if (idx and self.cfg.second_screen == "" and self.ask is None and not self.asked
                and (not _game_in_front() or self.app.menu_open)):
            self.asked = True
            from .overlay import monitor_rect
            self.ask = AskWindow(self.root, self.app, monitor_rect(self.cfg.monitor), self._answer)

    def _tick(self):
        try:
            self.update()
        except Exception:
            import traceback
            traceback.print_exc()
        self.root.after(3000, self._tick)
