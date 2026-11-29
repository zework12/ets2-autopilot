"""Разметка зеркал: снимок экрана с игрой, пользователь обводит мышью левое и правое зеркало.

Раньше жила внутри меню (menu.py); теперь её зовут и меню, и окно настроек (desk.py).
"""
from __future__ import annotations

import time
import tkinter as tk


def calibrate(root, app, note=None, on_done=None):
    import cv2
    import mss
    import numpy as np
    from . import menu as M
    from .overlay import monitor_rect
    from .paths import LOGS

    cfg = app.cfg
    say = note or (lambda t: None)
    root.update()
    time.sleep(0.35)
    mx, my, mw, mh = monitor_rect(cfg.monitor)
    with mss.mss() as sct:
        img = np.asarray(sct.grab({"left": mx, "top": my, "width": mw, "height": mh}))[:, :, :3]
    scale = 2 if mw > 1400 else 1
    small = cv2.resize(img, (mw // scale, mh // scale), interpolation=cv2.INTER_AREA)
    path = LOGS / "_mirrors.png"
    path.parent.mkdir(exist_ok=True)
    cv2.imwrite(str(path), small)

    top = tk.Toplevel(root, bg=M.PANEL)
    top.overrideredirect(True)
    top.attributes("-topmost", True)
    cw, ch = mw // scale, mh // scale
    top.geometry(f"{cw}x{ch + 44}+{mx + (mw - cw) // 2}+{my + (mh - ch - 44) // 2}")
    photo = tk.PhotoImage(file=str(path))
    cv = tk.Canvas(top, width=cw, height=ch, highlightthickness=0, bd=0, cursor="crosshair")
    cv.pack()
    cv.create_image(0, 0, image=photo, anchor="nw")
    cv.photo = photo
    hint = tk.Label(top, text="", bg=M.PANEL, fg=M.FG, font=(M.FONT_B, -16))
    hint.pack(fill="x", pady=8)
    sides = ["left", "right"]
    names = {"left": "ЛЕВОЕ", "right": "ПРАВОЕ"}
    state = {"i": 0, "start": None, "rect": None, "done": {}}
    for side in sides:                                  # текущие области — пунктиром
        fr = getattr(cfg, f"mirror_{side}")
        cv.create_rectangle(fr[0] * cw, fr[1] * ch, fr[2] * cw, fr[3] * ch, outline="#7f8b98", dash=(4, 4))

    def show_hint():
        if state["i"] < len(sides):
            hint.config(text=f"Обведи {names[sides[state['i']]].lower()} зеркало (зажми и тяни). Esc — отмена, "
                             f"пробел — оставить как было")
    show_hint()

    def finish():
        top.destroy()
        if on_done:
            on_done()

    def press(e):
        state["start"] = (e.x, e.y)
        state["rect"] = cv.create_rectangle(e.x, e.y, e.x, e.y, outline=M.GREEN, width=2)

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
        state["done"][sides[state["i"]]] = [round(x1 / cw, 4), round(y1 / ch, 4), round(x2 / cw, 4),
                                            round(y2 / ch, 4)]
        nxt()

    def nxt(_=None):
        state["i"] += 1
        if state["i"] >= len(sides):
            for side, fr in state["done"].items():
                setattr(cfg, f"mirror_{side}", fr)
            cfg.save()
            say("зеркала отмечены" if state["done"] else "зеркала без изменений")
            finish()
        else:
            show_hint()

    cv.bind("<ButtonPress-1>", press)
    cv.bind("<B1-Motion>", drag)
    cv.bind("<ButtonRelease-1>", release)
    top.bind("<space>", nxt)
    top.bind("<Escape>", lambda e: finish())
    top.update_idletasks()
    M._to_front(M._user32.GetParent(top.winfo_id()) or top.winfo_id())
    top.focus_force()
    return top
