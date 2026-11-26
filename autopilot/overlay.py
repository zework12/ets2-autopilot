"""Оверлей поверх игры: прозрачное окно на весь монитор, клики проходят сквозь него.

Что рисуется:
  * полоса наверху по центру (над лобовым стеклом — зеркала и дорога открыты):
    режим · скорость → цель и знак · что происходит (главное крупно, остальное мельче);
  * мини-карта рядом с полосой: путь впереди (вперёд — вверх), перестроение, машина впереди;
  * красные плашки под полосой, когда в зеркале машина;
  * прямо на дороге (ar.py, по камере игры): лента пути и рамки машин с расстоянием и скоростью;
  * рамки машин, найденных камерой (ведущая — оранжевая);
  * крупная надпись при включении/выключении автопилота.

Видно в режиме игры «окно без рамки» (borderless). В эксклюзивном полноэкранном —
не видно, остаются звуки.
"""

from __future__ import annotations

import ctypes
import math
import time
import tkinter as tk

from . import ar
from .app import FULL, OFF, STEER
from .camera import Camera

try:   # координаты окна в физических пикселях — как у снимка экрана камеры
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

KEY = "#010203"          # «прозрачный» цвет
HUD_MS = 100             # панель перерисовывается 10 раз в секунду
PANEL = "#14181e"
PANEL_EDGE = "#2a313b"
FG = "#eef1f4"
DIM = "#98a2ad"
GREEN = "#43d17a"
BLUE = "#4fb3ff"
ORANGE = "#ff9f2e"
RED = "#ff4d4d"
ROAD = "#26313d"
PILL_BG = "#2a1416"
PILL_FG = "#ffd0d0"
MODE_COLOR = {OFF: DIM, FULL: GREEN, STEER: BLUE}

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = 0x80, 0x08000000, 0x8


def monitor_rect(index: int):
    try:
        import mss
        with mss.mss() as s:
            m = s.monitors[max(1, min(int(index), len(s.monitors) - 1))]
            return m["left"], m["top"], m["width"], m["height"]
    except Exception:
        u = ctypes.windll.user32
        return 0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1)


def game_in_front() -> bool:
    """Окно игры сейчас активно (или активно наше меню поверх игры) и не свёрнуто."""
    import os
    u = ctypes.windll.user32
    game = u.FindWindowW(None, "Euro Truck Simulator 2")
    if not game or u.IsIconic(game):
        return False
    fg = u.GetForegroundWindow()
    if fg == game:
        return True
    pid = ctypes.c_ulong()
    u.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    return pid.value == os.getpid()          # меню автопилота, разметка зеркал


# ---------------- раскладка (чистый расчёт, без окна)
# Размеры при масштабе 1.0, в пикселях экрана. Всё собрано в одну низкую полосу:
# наверху по центру в кадре крыша кабины и козырёк, зеркала и дорога остаются открытыми.
MODE_W, SPEED_W, INFO_W = 150, 210, 360
BAR_W = MODE_W + SPEED_W + INFO_W
BAR_MAIN_H = {"компактный": 64, "обычный": 92, "подробный": 92}
BAR_EXTRA_H = {"подробный": 28}          # строка телеметрии под основной полосой
MM_W, MM_H = 124, 140
GAP = 8
PILL_H = 26
MAX_WIDTH_SHARE = 0.72                   # шире нельзя: справа окно правого зеркала (x ≥ 0.865)
TOP_CENTER = "верх-центр"


def layout(W: int, H: int, scale: float, detail: str, corner: str, minimap: bool) -> dict:
    """Где на экране W×H стоят полоса и мини-карта. Прямоугольники — (x, y, w, h)."""
    base_w = BAR_W + (GAP + MM_W if minimap else 0)
    k = max(0.5, min(float(scale), MAX_WIDTH_SHARE * W / base_w))
    main_h = int(BAR_MAIN_H.get(detail, 92) * k)
    bw, bh = int(BAR_W * k), main_h + int(BAR_EXTRA_H.get(detail, 0) * k)
    gap = int(GAP * k)
    mw, mh = (int(MM_W * k), int(MM_H * k)) if minimap else (0, 0)
    total_w = bw + (gap + mw if minimap else 0)
    total_h = max(bh, mh)
    if corner == TOP_CENTER:
        top, x0, y0 = True, (W - total_w) // 2, int(8 * k)
    else:
        margin = int(20 * k)
        top = "верх" in corner
        x0 = margin if "лево" in corner else W - total_w - margin
        y0 = margin if top else H - total_h - margin
    by = y0 if top else y0 + total_h - bh
    my = y0 if top else y0 + total_h - mh
    pill_h = int(PILL_H * k)
    return {
        "k": k, "top": top, "main_h": main_h,
        "bar": (x0, by, bw, bh),
        "mini": (x0 + bw + gap, my, mw, mh) if minimap else None,
        # плашки «в зеркале машина» — под полосой (или над ней, если полоса внизу экрана)
        "pill_y": by + bh + int(6 * k) if top else by - int(6 * k) - pill_h,
        "pill_h": pill_h,
        "bottom": y0 + total_h,
    }


def _round_rect(c, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


def _font(px: float, k: float, face: str = "Segoe UI"):
    """Размер в пикселях (отрицательный у tk) — не зависит от масштаба Windows."""
    return (face, -max(8, int(px * k)))


SEMI = "Segoe UI Semibold"


def _fit(c, x, y, text, maxw, **kw):
    """Текст в одну строку; не влезает в maxw — обрезается с многоточием."""
    item = c.create_text(x, y, text=text, **kw)
    for _ in range(4):
        bb = c.bbox(item)
        if not bb or bb[2] - bb[0] <= maxw or len(text) < 3:
            break
        n = max(1, int(len(text) * maxw / (bb[2] - bb[0])) - 1)
        text = text[:min(n, len(text) - 2)].rstrip(" ,·—(") + "…"
        c.delete(item)
        item = c.create_text(x, y, text=text, **kw)
    return item


def _interp(x, xs, ys):
    """Линейная интерполяция по возрастающим xs (как numpy.interp)."""
    prev_x = prev_y = None
    for xi, yi in zip(xs, ys):
        if xi >= x:
            if prev_x is None or xi == prev_x:
                return float(yi)
            return float(prev_y + (yi - prev_y) * (x - prev_x) / (xi - prev_x))
        prev_x, prev_y = xi, yi
    return float(prev_y) if prev_y is not None else 0.0


MODE_WORD = {OFF: ("ВЫКЛ", 20), FULL: ("ПОЛНЫЙ", 20), STEER: ("ТОЛЬКО РУЛЬ", 16)}
ALERT_WORDS = ("не ", "выключен", "ошибка", "ручник", "задняя")


class Overlay:
    def __init__(self, root: tk.Tk, app):
        self.app = app
        self.cfg = app.cfg
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=KEY)
        self.win.attributes("-transparentcolor", KEY)
        self.rect = None
        self.alpha = None
        self.hwnd = 0
        self.shown = True
        self.cam = Camera()           # камера игры — для разметки на дороге
        self.layer = None             # фигуры разметки (ar.Layer) — создаются при первом кадре
        self._ar_next = 0.0
        self._ar_frames, self._ar_t0 = 0, 0.0
        try:    # таймеры Windows по умолчанию шагают по 15,6 мс — для 120 кадров в секунду нужен шаг 1 мс
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass
        self.canvas = tk.Canvas(self.win, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        # пока окно не стало сквозным для мыши — крошечное и за экраном (27.11: в exe ловило все клики)
        self.win.geometry("1x1+-20000+-20000")
        self.win.after(50, self._click_through)
        self._tick()
        self.win.after(300, self._ar_tick)

    def _place(self):
        if not self.hwnd:
            return
        r = monitor_rect(self.cfg.monitor)
        if r != self.rect:
            self.rect = r
            x, y, w, h = r
            self.win.geometry(f"{w}x{h}+{x}+{y}")

    def _click_through(self):
        u = ctypes.windll.user32
        self.win.update_idletasks()
        # верхнее окно Tk (обёртка вокруг холста). 27.11: в exe окно ещё не было создано к первому вызову —
        # стиль ушёл во внутреннее окно, а прозрачное полноэкранное окно ловило все клики мыши
        hwnd = u.GetAncestor(self.win.winfo_id(), 2)          # GA_ROOT
        if not hwnd or hwnd == self.win.winfo_id():
            self.win.after(100, self._click_through)
            return
        self.hwnd = hwnd
        style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
                         | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        if not u.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TRANSPARENT:
            print("оверлей: окно не стало прозрачным для мыши — не показываю", flush=True)
            self.hwnd = 0
            self.win.after(1000, self._click_through)
            return
        self._place()
        # при создании Tk-окно успевает забрать фокус (флаг «не активировать» ставится уже после) —
        # игра без фокуса не берёт руль и педали. Отдаём фокус обратно, если он у нас
        self.win.after(300, self._give_focus_back)
        self.win.after(1500, self._give_focus_back)

    def _give_focus_back(self):
        u = ctypes.windll.user32
        try:
            if u.GetForegroundWindow() != self.hwnd:
                return
            game = u.FindWindowW(None, "Euro Truck Simulator 2")
            if not game:
                return
            k32 = ctypes.windll.kernel32
            t_fg = u.GetWindowThreadProcessId(self.hwnd, None)
            t_me = k32.GetCurrentThreadId()
            att = t_fg and t_fg != t_me and u.AttachThreadInput(t_me, t_fg, True)
            try:
                u.BringWindowToTop(game)
                u.SetForegroundWindow(game)
            finally:
                if att:
                    u.AttachThreadInput(t_me, t_fg, False)
        except Exception:
            pass

    # ---------------- рисование
    def _tick(self):
        """Панель: 10 раз в секунду. Заодно решает, показывать ли окно вообще."""
        try:
            # оверлей только поверх игры: свернул игру или переключился в другое окно — прячем,
            # иначе он висит поверх рабочего стола и закрывает панель задач
            want = game_in_front()
            if self.hwnd and want != self.shown:
                self.shown = want
                # SW_SHOWNOACTIVATE / SW_HIDE — не отнимая фокус у игры
                ctypes.windll.user32.ShowWindow(self.hwnd, 4 if want else 0)
            if want:
                self._draw()
        finally:
            self.win.after(HUD_MS, self._tick)

    def _draw(self):
        c = self.canvas
        c.delete("!" + ar.TAG)          # всё, кроме разметки на дороге: её фигуры живут постоянно
        if not self.cfg.overlay:
            return
        self._place()
        if self.rect is None:
            return                      # окно ещё не стало сквозным для мыши
        a = max(0.3, min(1.0, float(self.cfg.overlay_alpha)))
        if a != self.alpha:
            self.alpha = a
            self.win.attributes("-alpha", a)
        self._render(c, self.rect[2], self.rect[3])

    def _ar_tick(self):
        """Разметка на дороге: свой быстрый цикл (до 120 раз в секунду). Каждый кадр — свежая камера
        игры и новые координаты у готовых фигур; сама сцена (путь, машины) приходит из цикла программы."""
        now = time.perf_counter()
        delay = HUD_MS
        try:
            s = self.app.status
            sc = s.ar
            live = (self.shown and self.cfg.overlay and self.cfg.overlay_ar and s.game and s.mode != OFF
                    and sc is not None and self.rect is not None)
            view = self.cam.read() if live else None
            if view is None:
                if self.layer is not None:
                    self.layer.hide()
                self._ar_frames, self._ar_t0, s.ar_fps = 0, now, 0.0
            else:
                if self.layer is None:
                    self.layer = ar.Layer(self.canvas)
                k = max(0.7, min(1.6, float(self.cfg.overlay_scale)))
                col = BLUE if (s.lane_change or s.mode == STEER) else GREEN
                self.layer.update(view, self.rect[2], self.rect[3], sc, k, col, bool(self.cfg.overlay_ar_fill), now)
                self._ar_frames += 1
                if now - self._ar_t0 >= 1.0:
                    s.ar_fps = self._ar_frames / (now - self._ar_t0)
                    self._ar_frames, self._ar_t0 = 0, now
                # следующий кадр — по сетке времени, а не «через N мс после этого»: частота не уплывает
                fps_ = max(20.0, min(240.0, float(self.cfg.overlay_ar_fps)))
                if getattr(self.app, "menu_open", False):
                    fps_ = min(fps_, 30.0)       # меню открыто — разметка реже, меню не лагает (25.11)
                step = 1.0 / fps_
                self._ar_next = max(self._ar_next + step, now - step)
                delay = max(1, int((self._ar_next - time.perf_counter()) * 1000.0 + 0.5))
        except Exception:
            delay = HUD_MS
        finally:
            self.win.after(delay, self._ar_tick)

    def _render(self, c, W, H):
        """Весь рисунок оверлея на холсте c размером W×H (окно здесь не трогается)."""
        s = self.app.status
        detail = self.cfg.overlay_detail
        lay = layout(W, H, self.cfg.overlay_scale, detail, self.cfg.overlay_corner, self.cfg.overlay_minimap)
        k = lay["k"]

        # рамки от камеры-нейросети — только если нет точных машин из памяти игры (те рисует ar.py)
        if self.cfg.overlay_boxes and s.mode != OFF and not (self.cfg.overlay_ar and s.ar is not None and s.ar.has_cars):
            for b in s.boxes or []:
                x1, y1, x2, y2 = b[:4]
                lead = s.lead_box is not None and abs(s.lead_box[0] - x1) < 1 and abs(s.lead_box[1] - y1) < 1
                c.create_rectangle(x1, y1, x2, y2, outline=ORANGE if lead else "#6c7a89", width=3 if lead else 1)
                if lead and s.lead:
                    c.create_text(x1, y1 - 6, text=s.lead, fill=ORANGE, anchor="sw", font=_font(16, k, SEMI))

        if self.cfg.overlay_boxes and self.cfg.mirrors and self.app.vision is not None:
            for side, bxs in (s.mirror_boxes or {}).items():
                busy = (s.side_busy or {}).get(side)
                for x1, y1, x2, y2 in bxs:
                    c.create_rectangle(x1, y1, x2, y2, outline=RED if busy else "#6c7a89", width=2 if busy else 1)
            if detail == "подробный":
                for side in ("left", "right"):
                    fr = getattr(self.cfg, f"mirror_{side}", None)
                    if fr:
                        c.create_rectangle(fr[0] * W, fr[1] * H, fr[2] * W, fr[3] * H, outline="#3b4652", dash=(4, 4))

        # телефон или второй экран показывают панель — поверх игры только разметка и рамки
        from .actions import overlay_moved
        if overlay_moved(self.app):
            return
        self._bar(c, lay, s, detail)
        if lay["mini"]:
            self._minimap(c, *lay["mini"], k, s)
        if s.game:
            self._mirror_pills(c, lay, s)
            if getattr(self.cfg, "overlay_tilt", True):
                self._tilt(c, lay, s)

        if self.cfg.overlay_banner and s.banner and time.time() < s.banner_until:
            f = _font(28, k, SEMI)
            col = RED if s.banner_warn else FG
            bx, by = W // 2, int(H * 0.2)
            if lay["top"]:      # не поверх полосы и плашек
                by = max(by, lay["bottom"] + lay["pill_h"] + int(46 * k))
            probe = c.create_text(bx, by, text=s.banner, font=f)
            bb = c.bbox(probe)
            c.delete(probe)
            half = ((bb[2] - bb[0]) if bb else int(300 * k)) // 2 + int(26 * k)
            _round_rect(c, bx - half, by - int(28 * k), bx + half, by + int(28 * k), int(14 * k),
                        fill=PANEL, outline=col, width=2)
            c.create_text(bx, by, text=s.banner, fill=col, font=f)

    # ---- полоса: режим | скорость и цель | что происходит
    def _bar(self, c, lay, s, detail):
        k = lay["k"]
        x, y, w, h = lay["bar"]
        mh = lay["main_h"]
        compact = detail == "компактный"
        cy = y + mh // 2
        P = lambda v: int(v * k)                                   # noqa: E731
        _round_rect(c, x, y, x + w, y + h, P(14), fill=PANEL, outline=PANEL_EDGE, width=1)
        col = MODE_COLOR.get(s.mode, FG)

        # режим
        _round_rect(c, x + P(10), y + P(12), x + P(15), y + mh - P(12), P(2), fill=col, outline="")
        tx = x + P(26)
        word, word_px = MODE_WORD.get(s.mode, (s.mode.upper(), 16))
        title_y = cy - P(14) if compact else y + P(20)
        c.create_text(tx, title_y, text="АВТОПИЛОТ", fill=DIM, anchor="w", font=_font(11, k, SEMI))
        c.create_text(tx, cy + P(8) if compact else y + P(43), text=word, fill=col, anchor="w",
                      font=_font(word_px - (2 if compact else 0), k, SEMI))
        if not compact and s.game and s.lane:
            _fit(c, tx, y + P(71), s.lane, P(MODE_W - 34), fill=DIM, anchor="w", font=_font(12, k))
        if s.blinker and int(time.time() * 2.5) % 2 == 0:
            d = P(6)
            ax = x + P(MODE_W - 36) if s.blinker < 0 else x + P(MODE_W - 22)
            pts = [ax, title_y, ax + d, title_y - d, ax + d, title_y + d] if s.blinker < 0 else \
                  [ax + d, title_y, ax, title_y - d, ax, title_y + d]
            c.create_polygon(pts, fill=GREEN, outline="")
        self._divider(c, x + P(MODE_W), y, mh, k)

        if not s.game:
            c.create_text(x + P(MODE_W + 16), cy, text=s.message, fill=DIM, anchor="w",
                          width=w - P(MODE_W + 32), font=_font(14, k))
            return

        # скорость → цель
        sx = x + P(MODE_W + 16)
        ncy = cy if compact else y + P(38)
        kmh = s.speed_kmh if abs(s.speed_kmh) >= 0.5 else 0.0     # без «-0»
        num = c.create_text(sx, ncy, text=f"{kmh:.0f}", fill=FG, anchor="w",
                            font=_font(32 if compact else 38, k, SEMI))
        bb = c.bbox(num)
        nx = (bb[2] if bb else sx + P(66)) + P(8)
        c.create_text(nx, ncy - P(11), text="км/ч", fill=DIM, anchor="w", font=_font(11, k))
        cap = f"потолок {s.max_kmh:.0f}"
        if s.mode == FULL:
            c.create_text(nx, ncy + P(8), text=f"→ {s.target_kmh:.0f}", fill=GREEN, anchor="w",
                          font=_font(16, k, SEMI))
        elif compact:
            c.create_text(nx, ncy + P(8), text=cap, fill=DIM, anchor="w", font=_font(12, k))
        if not compact:
            c.create_text(sx, y + P(74), text=cap, fill=DIM, anchor="w", font=_font(12, k))
        if self.cfg.overlay_sign and s.limit_kmh > 1:
            r = min(P(22), mh // 2 - P(8))
            cx = x + P(MODE_W + SPEED_W - 12) - r
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill="white", outline=RED, width=max(3, P(4)))
            c.create_text(cx, cy, text=f"{s.limit_kmh:.0f}", fill="black", font=_font(16, k, "Segoe UI Black"))
        self._divider(c, x + P(MODE_W + SPEED_W), y, mh, k)

        # что происходит: главная строка крупно, остальное мельче
        ix = x + P(MODE_W + SPEED_W + 16)
        iw = w - P(MODE_W + SPEED_W + 30)
        primary, secondary = self._lines(s)
        if compact:
            _fit(c, ix, cy, primary[0], iw, fill=primary[1], anchor="w", font=_font(15, k, SEMI))
        else:
            secondary = secondary[:3]
            step = P(18)
            ty = cy - (P(22) + step * len(secondary)) // 2 + P(11)
            _fit(c, ix, ty, primary[0], iw, fill=primary[1], anchor="w", font=_font(16, k, SEMI))
            ty += P(21)
            for text, color in secondary:
                _fit(c, ix, ty, text, iw, fill=color, anchor="w", font=_font(13, k))
                ty += step

        if detail == "подробный" and h > mh:
            c.create_line(x + P(12), y + mh, x + w - P(12), y + mh, fill=PANEL_EDGE)
            gain = self.app.ctl.steer_gain
            fps = f"{s.vision_fps:.0f} к/с" if self.app.vision is not None else "выкл"
            tele = (f"от полосы {s.lat_err:+.2f} м  ·  руль {s.steer_game:+.2f} (команда {s.steer_cmd:+.2f})  ·  "
                    f"газ {s.thr_cmd:.2f}  ·  тормоз {s.brk_cmd:.2f}  ·  усиление {gain:.2f}  ·  камера {fps}"
                    + (f"  ·  разметка {s.ar_fps:.0f} к/с" if s.ar_fps else ""))
            _fit(c, x + P(26), y + mh + (h - mh) // 2, tele, w - P(40), fill=DIM, anchor="w", font=_font(12, k))

    @staticmethod
    def _divider(c, x, y, h, k):
        c.create_line(x, y + int(12 * k), x, y + h - int(12 * k), fill=PANEL_EDGE)

    @staticmethod
    def _lines(s):
        """(главная строка, второстепенные) — пары (текст, цвет)."""
        msg = s.message if s.message not in ("готов",) else ""
        alert = bool(msg) and any(a in msg for a in ALERT_WORDS)
        lead_why = bool(s.lead) and (s.why or "").startswith("машина")
        main = []
        if alert:
            main.append((msg, ORANGE))                       # выключился, водитель вмешался, не видит дорогу
        if s.lead:
            main.append((f"машина впереди · {s.lead}", ORANGE))
        if s.why and s.mode == FULL and not lead_why:
            main.append((s.why, FG))
        if msg and not alert:
            main.append((msg, FG))
        rest = []
        if s.warnings:
            rest.append((s.warnings[-1], ORANGE))
        if s.rest:
            rest.append((s.rest, BLUE if "стоянк" in s.rest or "Встал" in s.rest else DIM))
        if s.route:
            rest.append((s.route, DIM))
        lines = main + rest
        if not lines:
            return ("готов", DIM), []
        return lines[0], [(t, DIM if col == FG else col) for t, col in lines[1:]]

    # ---- «в зеркале машина»: красные плашки у левого и правого края полосы
    def _mirror_pills(self, c, lay, s):
        k = lay["k"]
        x, _, w, _ = lay["bar"]
        y, h = lay["pill_y"], lay["pill_h"]
        sb = s.side_busy or {}
        f = _font(13, k, SEMI)
        d = int(5 * k)
        pad = int(12 * k)
        for side, name in (("left", "слева"), ("right", "справа")):
            val = sb.get(side)
            if not val:
                continue
            text = f"в зеркале {name}: {val}"
            probe = c.create_text(0, 0, text=text, font=f, anchor="w")
            bb = c.bbox(probe)
            c.delete(probe)
            tw = (bb[2] - bb[0]) if bb else int(180 * k)
            pw = tw + pad * 2 + d * 3
            px = x if side == "left" else x + w - pw
            cy = y + h // 2
            _round_rect(c, px, y, px + pw, y + h, h // 2, fill=PILL_BG, outline=RED, width=2)
            if side == "left":
                ax = px + pad
                c.create_polygon(ax, cy, ax + d, cy - d, ax + d, cy + d, fill=RED, outline="")
                c.create_text(ax + d * 3, cy, text=text, fill=PILL_FG, anchor="w", font=f)
            else:
                ax = px + pw - pad
                c.create_polygon(ax, cy, ax - d, cy - d, ax - d, cy + d, fill=RED, outline="")
                c.create_text(px + pad, cy, text=text, fill=PILL_FG, anchor="w", font=f)

    # ---- наклон фуры: круг, палочка в нём — тягач сзади, наклонён на крен; рядом угол и уклон
    def _tilt(self, c, lay, s):
        k = lay["k"]
        w, h = int(124 * k), int(64 * k)
        gap = int(8 * k)
        if lay["mini"]:
            mx, my, mw, mh = lay["mini"]
            x = mx + mw - w
            y = my + mh + gap if lay["top"] else my - gap - h
        else:
            bx, by, bw, bh = lay["bar"]
            x, y = bx + bw + gap, by
        roll = float(s.roll_deg)
        a = abs(roll)
        col = GREEN if a < 3.0 else ORANGE if a < 6.0 else RED
        _round_rect(c, x, y, x + w, y + h, int(12 * k), fill=PANEL, outline=PANEL_EDGE, width=1)
        r = int(22 * k)
        cx, cy = x + int(10 * k) + r, y + h // 2
        c.create_oval(cx - r, cy - r, cx + r, cy + r, outline=DIM, width=max(1, int(1.5 * k)))
        for sx in (-1, 1):                                   # метки «ровно» по краям круга
            c.create_line(cx + sx * r, cy, cx + sx * (r - 5 * k), cy, fill=DIM, width=max(1, int(1.5 * k)))
        # + — на левый борт: на экране против часовой
        t = math.radians(max(-60.0, min(60.0, roll)))
        dx, dy = math.cos(t) * (r - 6 * k), -math.sin(t) * (r - 6 * k)
        c.create_line(cx - dx, cy - dy, cx + dx, cy + dy, fill=col, width=max(2, int(4 * k)), capstyle="round")
        tx = cx + r + int(10 * k)
        c.create_text(tx, cy - int(9 * k), text=f"{a:.1f}°", fill=col, anchor="w", font=_font(18, k, SEMI))
        slope = math.tan(math.radians(abs(float(s.pitch_deg)))) * 100.0
        c.create_text(tx, cy + int(13 * k), text=f"уклон {slope:.0f}%", fill=DIM, anchor="w", font=_font(10, k))

    # ---- мини-карта: путь впереди, вперёд — вверх
    def _minimap(self, c, x, y, w, h, k, s):
        _round_rect(c, x, y, x + w, y + h, int(14 * k), fill=PANEL, outline=PANEL_EDGE, width=1)
        span = float(self.cfg.overlay_minimap_m)   # метров вперёд на карте
        c.create_text(x + w - 10 * k, y + 13 * k, text=f"{span:.0f} м", fill=DIM, anchor="e", font=_font(11, k))
        if s.path_fwd is None:
            c.create_text(x + w / 2, y + h / 2, text="нет дороги", fill=DIM, font=_font(13, k))
            return
        scale = (h - 44 * k) / span
        ox, oy = x + w / 2, y + h - 20 * k   # тягач внизу по центру
        left, right = x + 8 * k, x + w - 8 * k
        clamp = lambda v: max(left, min(right, v))                 # noqa: E731
        pts = []
        for f, r in zip(s.path_fwd, s.path_right):
            if f < -5 or f > span:
                continue
            pts += [clamp(ox + r * scale), oy - f * scale]
        lane_px = max(2, int(3.6 * scale))
        if len(pts) >= 4:
            col = BLUE if s.lane_change else (GREEN if s.mode != OFF else DIM)
            c.create_line(*pts, fill=ROAD, width=lane_px * 3, capstyle="round", joinstyle="round")
            c.create_line(*pts, fill=col, width=max(2, int(3 * k)), capstyle="round", joinstyle="round", smooth=True)
        # машина впереди
        if s.lead_m and s.lead_m < span and s.path_fwd is not None and s.path_right is not None:
            r = _interp(s.lead_m, s.path_fwd, s.path_right)
            lx, ly = clamp(ox + r * scale), oy - s.lead_m * scale
            c.create_rectangle(lx - 5 * k, ly - 8 * k, lx + 5 * k, ly + 4 * k, fill=ORANGE, outline="")
        # тягач
        c.create_polygon(ox, oy - 11 * k, ox - 7 * k, oy + 6 * k, ox + 7 * k, oy + 6 * k, fill=FG, outline="")
        # поворот впереди
        if s.turn_ahead and s.turn_distance < span:
            ty = oy - s.turn_distance * scale
            arrow = "↰" if s.turn_ahead < 0 else "↱"
            c.create_text(x + 10 * k, ty, text=arrow, fill=FG, anchor="w", font=_font(18, k, "Segoe UI Symbol"))
