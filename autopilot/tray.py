"""Значок программы у часов (вместо окна cmd): меню — настройки, журналы, выход. И сам рисунок значка."""
from __future__ import annotations

import os
import threading

from .paths import LOGS

_ICON_CACHE: dict = {}


def _draw(simple: bool = False):
    """Рисунок значка 1024×1024. simple — упрощённый для 16–24 px: без дороги, стрелка крупнее."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    S = 1024
    clear = (0, 0, 0, 0)
    box, rad = (20, 20, S - 20, S - 20), 228

    def vgrad(top, bot):
        col = Image.new("RGBA", (1, S))
        for y in range(S):
            t = y / (S - 1)
            col.putpixel((0, y), tuple(int(a + (b - a) * t) for a, b in zip(top, bot)) + (255,))
        return col.resize((S, S))

    def shape(poly):
        m = Image.new("L", (S, S), 0)
        ImageDraw.Draw(m).polygon(poly, fill=255)
        return m

    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=rad, fill=255)
    im = Image.new("RGBA", (S, S), clear)
    im.paste(vgrad((40, 49, 62), (13, 16, 21)), (0, 0), mask)

    if simple:
        head = [(512, 150), (800, 560), (224, 560)]
        band = [(420, 1024), (604, 1024), (590, 540), (434, 540)]
    else:
        # дорога: полотно чуть светлее плитки, к горизонту гаснет; по краям — толстые обочины
        road = [(150, 1024), (874, 1024), (600, 300), (424, 300)]
        fade = vgrad((0, 0, 0), (255, 255, 255)).convert("L").point(lambda v: max(0, min(255, int((v - 60) * 1.5))))
        im.paste((36, 44, 56, 255), (0, 0), ImageChops.multiply(ImageChops.multiply(shape(road), fade), mask))
        edges = Image.new("L", (S, S), 0)
        ed = ImageDraw.Draw(edges)
        ed.line([road[0], road[3]], fill=255, width=30)
        ed.line([road[1], road[2]], fill=255, width=30)
        im.paste((104, 117, 134, 255), (0, 0), ImageChops.multiply(ImageChops.multiply(edges, fade), mask))
        head = [(512, 176), (744, 520), (280, 520)]
        band = [(398, 1024), (626, 1024), (572, 500), (452, 500)]

    arrow = ImageChops.lighter(shape(head), shape(band))
    # скругляем острые углы стрелки, чтобы силуэт был мягким
    arrow = arrow.filter(ImageFilter.GaussianBlur(14)).point(lambda v: 255 if v > 127 else 0)
    arrow = arrow.filter(ImageFilter.GaussianBlur(1.5))
    arrow = ImageChops.multiply(arrow, mask)
    # свечение под лентой
    glow = Image.new("RGBA", (S, S), (67, 209, 122, 0))
    glow.putalpha(ImageChops.multiply(arrow.filter(ImageFilter.GaussianBlur(46)), mask).point(lambda v: int(v * 0.55)))
    im.alpha_composite(glow)
    # сама лента: сверху светлее, к низу гуще
    im.paste(vgrad((112, 236, 160), (40, 176, 96)), (0, 0), arrow)
    # тонкий блик по верхнему краю плитки и рамка
    rim = Image.new("RGBA", (S, S), clear)
    ImageDraw.Draw(rim).rounded_rectangle(box, radius=rad, outline=(255, 255, 255, 255), width=10)
    rim.putalpha(ImageChops.multiply(rim.getchannel("A"),
                                     vgrad((70, 70, 70), (16, 16, 16)).convert("L")))
    im.alpha_composite(rim)
    out = Image.new("RGBA", (S, S), clear)
    out.paste(im, (0, 0), mask)
    return out


def _master():
    """Значок в 1024×1024: тёмная плитка, дорога в перспективу и зелёная лента пути со стрелкой —
    как разметка автопилота на дороге. Рисуется крупно и уменьшается — края гладкие на любом размере."""
    if "m" not in _ICON_CACHE:
        _ICON_CACHE["m"] = _draw()
    return _ICON_CACHE["m"]


def icon_image(size: int = 64):
    from PIL import Image
    key = ("s", size)
    if key not in _ICON_CACHE:
        if size <= 24:                      # на мелких размерах — упрощённый рисунок, иначе каша
            if "m0" not in _ICON_CACHE:
                _ICON_CACHE["m0"] = _draw(simple=True)
            src = _ICON_CACHE["m0"]
        else:
            src = _master()
        _ICON_CACHE[key] = src.resize((size, size), Image.LANCZOS)
    return _ICON_CACHE[key]


def save_ico(path) -> None:
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    imgs = [icon_image(s) for s in sizes]
    imgs[-1].save(path, format="ICO", sizes=[(s, s) for s in sizes], append_images=imgs[:-1])


def save_png(path, size: int = 512) -> None:
    icon_image(size).save(path)


def start(root, menu, app) -> None:
    """Значок в трее в своём потоке; команды уходят в поток Tk через root.after."""
    try:
        import pystray
    except ImportError:
        return

    def ui(fn):
        return lambda icon, item: root.after(0, fn)

    def quit_all():
        try:
            icon.stop()
        except Exception:
            pass
        root.quit()

    def logs():
        LOGS.mkdir(parents=True, exist_ok=True)
        os.startfile(LOGS)

    from .app import key_label
    k = app.cfg.keys

    def phone():
        scr = getattr(app, "screens", None)
        if scr is not None:
            scr.show_qr()

    def second(icon_, item):
        scr = getattr(app, "screens", None)
        if scr is not None:
            on = not scr.enabled()
            root.after(0, lambda: scr.set_enabled(on))

    icon = pystray.Icon(
        "ets2_autopilot", icon_image(64), "Автопилот ETS2",
        menu=pystray.Menu(
            pystray.MenuItem(f"Настройки ({key_label(k.menu)})", ui(menu.open), default=True),
            pystray.MenuItem("Меню на телефоне (QR-код)", ui(phone)),
            pystray.MenuItem("Второй монитор — вспомогательный экран", second,
                             checked=lambda item: app.cfg.second_screen == "да"),
            pystray.MenuItem("Журналы", ui(logs)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход", ui(quit_all)),
        ))
    app.tray = icon
    threading.Thread(target=icon.run, name="tray", daemon=True).start()
