"""Меню на телефоне: свой маленький веб-сервер в домашней сети.

Всё идёт напрямую ноутбук ↔ телефон по Wi-Fi, без чужих серверов. Ссылка у каждого своя:
http://<адрес ноутбука>:<порт>/<ключ>/ — ключ (128 бит) создаётся при первом запуске и лежит в
config.json (remote_key). Без ключа, с чужим ключом или не из домашней сети сервер отвечает 404.

Страница (remote_page.py) раз в полсекунды берёт /api/state и шлёт изменения в /api/set и /api/do.
Изменения выполняются в потоке окна (Tk), как будто их сделали в меню.

Тот же список настроек (controls) рисует вспомогательный экран на втором мониторе (panel.py).

Брандмауэр Windows при первом запуске сервера спрашивает разрешение — его даёт пользователь
(«Разрешить доступ»). net_check() в фоне смотрит, пускает ли брандмауэр, и меню пишет, что нажать.
"""
from __future__ import annotations

import base64
import hmac
import io
import ipaddress
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import actions
from .app import OFF

SECTIONS = [("drive", "Вождение"), ("help", "Помощники"), ("service", "Сервис")]


# ---------------------------------------------------------------- список настроек
def _sl(lo, hi, step, dec=0, pre="", suf=""):
    return {"lo": lo, "hi": hi, "step": step, "dec": dec, "pre": pre, "suf": suf}


def slider_fmt(c: dict) -> str:
    """Формат подписи ползунка для Python (меню, панель) — тот же, что на странице."""
    return f"{c.get('pre', '')}{{:.{int(c.get('dec', 0))}f}}{c.get('suf', '')}"


def controls(app) -> list[dict]:
    """Настройки, которые видны на телефоне и на втором мониторе.

    Поля: id, kind (switch | slider | choice | button), sec, title, hint; get(), set(v) → сообщение или None;
    у ползунка lo/hi/step/dec/pre/suf, у выбора options [(значение, подпись)], у кнопки style."""
    cfg = app.cfg
    ctl = app.ctl.cfg
    out: list[dict] = []

    def add(sec, kind, id_, title, hint="", get=None, set_=None, **kw):
        out.append({"id": id_, "kind": kind, "sec": sec, "title": title, "hint": hint,
                    "get": get, "set": set_, **kw})

    def attr(name, cast=bool):
        return (lambda: cast(getattr(cfg, name))), (lambda v: setattr(cfg, name, cast(v)))

    def ctl_attr(name):
        def set_(v):
            setattr(cfg, name, float(v))
            setattr(ctl, name, float(v))
        return (lambda: float(getattr(ctl, name))), set_

    # ---- Вождение
    add("drive", "choice", "drive_mode", "Режим вождения", "Ставит скорость, дистанцию и обгоны под режим.",
        lambda: getattr(cfg, "drive_mode", "обычный"), lambda v: actions.apply_drive_preset(app, str(v)),
        options=[("спокойный", "Спокойный"), ("обычный", "Обычный"), ("быстрый", "Быстрый")])
    g, s = ctl_attr("max_speed_kmh")
    add("drive", "slider", "max_speed_kmh", "Потолок скорости", "Быстрее не поедет, даже если знак разрешает.",
        g, lambda v: actions.set_ceiling(app, v), **_sl(30, 130, 5, suf=" км/ч"))
    g, s = ctl_attr("overspeed_kmh")
    add("drive", "slider", "overspeed_kmh", "Превышение знака", "", g, s, **_sl(0, 15, 1, pre="+", suf=" км/ч"))
    g, s = attr("fast_straights")
    add("drive", "switch", "fast_straights", "Быстро на прямых", "На трассе выше знака, где впереди прямо.", g, s)
    g, s = attr("fast_max_kmh", float)
    add("drive", "slider", "fast_max_kmh", "Скорость на прямых", "", g, s, **_sl(80, 140, 5, suf=" км/ч"))
    g, s = ctl_attr("lat_accel")
    add("drive", "slider", "lat_accel", "Скорость в поворотах", "Меньше — плавнее.", g, s,
        **_sl(0.8, 2.5, 0.1, dec=1, suf=" м/с²"))
    g, s = ctl_attr("time_gap")
    add("drive", "slider", "time_gap", "Дистанция до машины", "Секунд пути до машины впереди.", g, s,
        **_sl(1.0, 4.0, 0.1, dec=1, suf=" с"))
    g, s = attr("keep_right")
    add("drive", "switch", "keep_right", "Держаться правого ряда", "", g, s)
    g, s = attr("overtake")
    add("drive", "switch", "overtake", "Обгонять медленных", "", g, s)

    # ---- Помощники
    add("help", "switch", "vision", "Умный круиз по камере", "Видит машину впереди и держит дистанцию.",
        lambda: bool(cfg.vision), lambda v: actions.set_vision(app, bool(v)))
    for id_, title, hint in (
            ("auto_blinkers", "Свои поворотники", "Сам мигает при перестроении и повороте."),
            ("driver_lane_change", "Перестроение по твоему поворотнику", ""),
            ("yard_exit", "Выезд со двора к дороге", "Заборов не видит — только если путь к воротам свободен."),
            ("rest_auto", "Сам искать стоянку, когда устал", ""),
            ("rest_sleep", "На стоянке сам ложиться спать", ""),
            ("auto_upright", "Ставить на колёса сам", "Перевернулся — сам поставит на ближайшую дорогу."),
            ("auto_lights", "Сам включает фары", ""),
            ("overlay", "Оверлей поверх игры", ""),
            ("overlay_to_aux", "Панель только здесь, не поверх игры",
             "Пока открыт телефон или второй экран, скорость, мини-карта и состояние — только на них."),
            ("overlay_ar", "Путь и машины на дороге", "")):
        g, s = attr(id_)
        add("help", "switch", id_, title, hint, g, s)

    # ---- Сервис
    add("service", "button", "repair", "Починить тягач и прицеп",
        "Бесплатно и на месте. Нажми и сними игру с паузы.", style="accent", label="Починить",
        set_=lambda v: (actions.repair(app), "ремонт пошёл — если игра на паузе, сними её с паузы")[1])
    add("service", "button", "to_road", "Поставить на дорогу",
        "Застрял или съехал — встанет на ближайшую дорогу по пути. Потом в списке сохранений — «Загрузить» на верхнем.",
        label="На дорогу",
        set_=lambda v: (actions.repair(app, to_road=True), "ставлю на дорогу — в списке сохранений «Загрузить» на верхнем")[1])
    add("service", "choice", "truck_limit_kmh", "Ограничитель тягача", "И когда рулишь сам.",
        lambda: float(getattr(cfg, "truck_limit_kmh", 0) or 0), lambda v: actions.set_truck_limit(app, float(v)),
        options=[(0.0, "выкл"), (90.0, "90"), (130.0, "130"), (200.0, "200"), (300.0, "300"), (400.0, "400")])

    def mod(key, cast):
        return (lambda: cast(actions.mod_get(key))), (lambda v: actions.mod_set(app, key, cast(v)))

    g, s = mod("money", int)
    add("service", "choice", "mod_money", "Деньги за заказы", "Мод — со следующего запуска игры.", g, s,
        options=[(1, "×1"), (2, "×2"), (5, "×5"), (10, "×10")])
    g, s = mod("power", float)
    add("service", "slider", "mod_power", "Мощность тягача", "", g, s, **_sl(1.0, 15.0, 0.5, dec=1, pre="×"))
    g, s = mod("top", int)
    add("service", "slider", "mod_top", "Максималка тягача", "", g, s, **_sl(140, 400, 10, suf=" км/ч"))
    g, s = mod("physics", bool)
    add("service", "choice", "mod_physics", "Руль и тормоза", "", g, s,
        options=[(False, "как в игре"), (True, "улучшено")])
    g, s = mod("stable", bool)
    add("service", "choice", "mod_stable", "Устойчивость", "", g, s, options=[(False, "как в игре"), (True, "вкл")])
    g, s = mod("grip_k", float)
    add("service", "slider", "mod_grip_k", "Сцепление в повороте", "", g, s, **_sl(0.3, 3.0, 0.1, dec=1, pre="×"))
    add("service", "button", "check", "Проверить связь с игрой",
        "Тягач на ручнике, автопилот выключен: руль покачается, мигнёт поворотник.", label="Проверить",
        set_=lambda v: (actions.run_check(app, "Сервис"), "проверяю связь…")[1])
    return out


def public_schema(ctrls: list[dict]) -> list[dict]:
    return [{k: v for k, v in c.items() if k not in ("get", "set")} for c in ctrls]


def state(app, ctrls: list[dict]) -> dict:
    """Что показывает пульт: режим, скорость, что происходит и значения настроек."""
    s = app.status
    vals = {}
    for c in ctrls:
        if c["get"] is not None:
            try:
                vals[c["id"]] = c["get"]()
            except Exception:
                vals[c["id"]] = None
    banner = s.banner if s.banner and s.banner_until > time.time() else ""
    return {**minimap(app), 
        "mode": actions.MODE_NAMES.get(s.mode, "off"), "game": bool(s.game), "device": bool(s.device_active),
        "speed": round(float(s.speed_kmh), 1), "target": round(float(s.target_kmh), 1),
        "limit": round(float(s.limit_kmh), 1), "max": round(float(app.ctl.cfg.max_speed_kmh), 1),
        "message": s.message or "", "why": s.why or "", "lane": s.lane or "", "route": s.route or "",
        "lead": s.lead or "", "rest": s.rest or "", "warnings": list(s.warnings[-3:]),
        "banner": banner, "banner_warn": bool(s.banner_warn), "cars": actions.cars_source(app),
        "check": list(getattr(app, "check_lines", []) or []), "values": vals,
    }


def minimap(app) -> dict:
    """Мини-карта и наклон — как в оверлее: путь впереди (вправо, вперёд, м), машина впереди, поворот."""
    s = app.status
    span = float(getattr(app.cfg, "overlay_minimap_m", 90.0))
    pts = []
    try:
        if s.path_fwd is not None and s.path_right is not None:
            for f, r in zip(s.path_fwd, s.path_right):
                if -5 <= f <= span:
                    pts.append([round(float(r), 1), round(float(f), 1)])
            if len(pts) > 48:                       # хватит и полусотни точек
                step = len(pts) / 48
                pts = [pts[int(i * step)] for i in range(48)] + [pts[-1]]
    except Exception:
        pts = []
    return {"map": {"span": span, "path": pts if s.path_fwd is not None else None,
                    "lead": round(float(s.lead_m), 1) if s.lead_m else 0,
                    "turn": int(s.turn_ahead or 0), "turn_d": round(float(s.turn_distance), 0),
                    "lc": int(s.lane_change or 0)},
            "roll": round(float(s.roll_deg), 1), "pitch": round(float(s.pitch_deg), 1),
            "blinker": int(s.blinker or 0)}


# ---------------------------------------------------------------- сеть и брандмауэр
def _private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local


def _loopback(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_loopback


def guess_ips() -> list[str]:
    """Адреса ноутбука в домашней сети (без PowerShell, быстро): сначала 192.168.*, потом 10.*, 172.16–31.*"""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass

    def rank(ip):
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10."):
            return 1
        return 2
    return sorted((ip for ip in ips if _private(ip) and not ip.startswith("127.")), key=rank)


_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$a = @(Get-NetAdapter -Physical | Where-Object Status -eq 'Up' | ForEach-Object {
  $i = $_.ifIndex
  $ip = (Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 | Select-Object -First 1).IPAddress
  $c = (Get-NetConnectionProfile -InterfaceIndex $i).NetworkCategory
  [pscustomobject]@{ ip = "$ip"; alias = $_.Name; cat = "$c"; wifi = [bool]($_.PhysicalMediaType -like '*802.11*') } })
$f = @(Get-NetFirewallProfile | ForEach-Object { [pscustomobject]@{ name = "$($_.Name)"; on = "$($_.Enabled)" } })
$p = $env:AP_PROGRAM
$r = @(Get-NetFirewallApplicationFilter | Where-Object { $_.Program -eq $p } | Get-NetFirewallRule |
  Where-Object { "$($_.Direction)" -eq 'Inbound' -and "$($_.Enabled)" -eq 'True' } |
  ForEach-Object { [pscustomobject]@{ action = "$($_.Action)"; profile = "$($_.Profile)" } })
@{ adapters = $a; fw = $f; rules = $r } | ConvertTo-Json -Depth 4 -Compress
"""

PROGRAM_NAME = "ETS2 Autopilot" if getattr(sys, "frozen", False) else "Python"


def net_check() -> dict:
    """Адрес в Wi-Fi, тип сети и пускает ли брандмауэр (≈5 с, только в фоне).

    fw: ok — пускает; ask — Windows ещё спросит (или правила нет); blocked — не пускает; unknown."""
    res = {"ip": "", "alias": "", "cat": "", "fw": "unknown", "t": time.time()}
    try:
        # из исходников в venv слушает базовый python.exe (venv — только переходник), правило брандмауэра — на нём
        prog = sys.executable if getattr(sys, "frozen", False) else getattr(sys, "_base_executable", sys.executable)
        env = dict(os.environ, AP_PROGRAM=prog)
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], capture_output=True,
                           timeout=40, env=env, creationflags=0x08000000)
        raw = json.loads(p.stdout.decode("utf-8", "replace").strip() or "{}")
    except Exception:
        return res

    def lst(v):
        return v if isinstance(v, list) else ([v] if v else [])
    ads = [a for a in lst(raw.get("adapters")) if a.get("ip") and _private(a["ip"])]
    ads.sort(key=lambda a: (not a.get("wifi"), not a["ip"].startswith("192.168.")))
    if not ads:
        return res
    ad = ads[0]
    res.update(ip=ad["ip"], alias=ad.get("alias", ""), cat=ad.get("cat", ""))
    prof = {"Public": "Public", "Private": "Private", "DomainAuthenticated": "Domain"}.get(res["cat"], "Public")
    fw_on = {f.get("name"): f.get("on") for f in lst(raw.get("fw"))}
    if fw_on.get(prof) == "False":
        res["fw"] = "ok"
        return res
    acts = set()
    for r in lst(raw.get("rules")):
        profs = {x.strip() for x in str(r.get("profile", "")).split(",")}
        if "Any" in profs or prof in profs:
            acts.add(r.get("action"))
    res["fw"] = "blocked" if "Block" in acts else "ok" if "Allow" in acts else "ask"
    return res


def fw_text(net: dict | None) -> tuple[str, str]:
    """Подсказка про брандмауэр для меню: (текст, цвет: ok | warn | bad)."""
    st = (net or {}).get("fw", "unknown")
    if st == "ok":
        return "Брандмауэр Windows пускает телефон.", "ok"
    if st == "blocked":
        return ("Брандмауэр Windows не пускает телефон. Пуск → набери «Разрешение взаимодействия с приложением "
                "через брандмауэр» → «Изменить параметры» → найди «" + PROGRAM_NAME + "» и поставь обе галочки "
                "(«Частная» и «Публичная») → ОК.", "bad")
    return ("Windows может спросить про брандмауэр для «" + PROGRAM_NAME + "» — поставь обе галочки и нажми "
            "«Разрешить доступ». Без этого телефон страницу не откроет.", "warn")


# ---------------------------------------------------------------- QR-код
def qr_png(text: str, scale: int = 8, dark: str = "#14181e", light: str = "#eef1f4") -> bytes:
    import segno
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="png", scale=scale, border=3, dark=dark, light=light)
    return buf.getvalue()


def qr_b64(text: str, scale: int = 8) -> str:
    return base64.b64encode(qr_png(text, scale)).decode("ascii")


# ---------------------------------------------------------------- сервер
class Remote:
    def __init__(self, app, root=None):
        self.app = app
        self.cfg = app.cfg
        self.root = root
        self.ctrls = controls(app)
        from .desk import Desk, extra_controls
        self.extra = [c for c in extra_controls(app) if c["id"] not in {x["id"] for x in self.ctrls}]
        self.all_ctrls = self.ctrls + self.extra
        self.by_id = {c["id"]: c for c in self.all_ctrls}
        self.desk = Desk(app, self)
        self.httpd: ThreadingHTTPServer | None = None
        self.port = 0
        # окно настроек на этом же компьютере ходит на свой адрес 127.0.0.1 — он работает всегда,
        # даже когда меню на телефоне выключено
        self.local_httpd: ThreadingHTTPServer | None = None
        self.local_port = 0
        self.error = ""
        self.net: dict | None = None
        self.last_client: tuple[str, float] | None = None
        self._q: queue.Queue = queue.Queue()
        self._icons: dict[int, bytes] = {}
        self._save_t = 0.0
        self.host = "0.0.0.0"                   # вся домашняя сеть (проверки — 127.0.0.1)
        if root is not None:
            root.after(50, self._pump)

    # ---- адрес
    def ip(self) -> str:
        if self.net and self.net.get("ip"):
            return self.net["ip"]
        g = guess_ips()
        return g[0] if g else "127.0.0.1"

    def url(self) -> str:
        return f"http://{self.ip()}:{self.port or self.cfg.remote_port}/{self.cfg.remote_key}/"

    def running(self) -> bool:
        return self.httpd is not None

    def local_url(self, page: str = "desk") -> str:
        return f"http://127.0.0.1:{self.local_port}/{self.cfg.remote_key}/{page}"

    def start_local(self) -> bool:
        if self.local_httpd is not None:
            return True
        if not self.cfg.remote_key:
            self.cfg.remote_key = secrets.token_urlsafe(16)
        try:
            h = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self))
        except OSError:
            return False
        h.daemon_threads = True
        self.local_httpd, self.local_port = h, h.server_address[1]
        threading.Thread(target=h.serve_forever, kwargs={"poll_interval": 0.5}, name="remote-local",
                         daemon=True).start()
        return True

    def refresh_net(self, wait: bool = False):
        def job():
            self.net = net_check()
        if wait:
            job()
        else:
            threading.Thread(target=job, daemon=True).start()

    # ---- запуск
    def start(self) -> bool:
        self.start_local()
        if self.httpd is not None:
            return True
        if not self.cfg.remote:
            return False
        if not self.cfg.remote_key:
            self.cfg.remote_key = secrets.token_urlsafe(16)
        base = int(self.cfg.remote_port or 47950)
        last = None
        for port in range(base, base + 10):
            try:
                httpd = ThreadingHTTPServer((self.host, port), _make_handler(self))
                break
            except OSError as exc:
                last = exc
        else:
            self.error = f"порт занят: {last}"
            return False
        httpd.daemon_threads = True
        self.httpd, self.port, self.error = httpd, port, ""
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, name="remote",
                         daemon=True).start()
        self.refresh_net()
        return True

    def stop(self):
        h, self.httpd = self.httpd, None
        if h is not None:
            threading.Thread(target=lambda: (h.shutdown(), h.server_close()), daemon=True).start()

    def new_key(self):
        self.cfg.remote_key = secrets.token_urlsafe(16)
        self.cfg.save()
        ui = getattr(self.app, "settings_ui", None)
        if ui is not None:
            ui.navigate(self.local_url())

    # ---- выполнение в потоке окна
    def _pump(self):
        try:
            while True:
                fn, box, ev = self._q.get_nowait()
                try:
                    box["r"] = fn()
                except Exception as exc:
                    box["e"] = exc
                ev.set()
        except queue.Empty:
            pass
        if self._save_t and time.time() > self._save_t:
            self._save_t = 0.0
            try:
                self.cfg.save()
            except Exception:
                pass
        try:
            self.root.after(50, self._pump)
        except Exception:
            pass

    def call(self, fn, timeout: float = 3.0):
        if self.root is None:
            return fn()
        box, ev = {}, threading.Event()
        self._q.put((fn, box, ev))
        if not ev.wait(timeout):
            raise TimeoutError("окно программы не ответило")
        if "e" in box:
            raise box["e"]
        return box.get("r")

    def save_soon(self):
        self._save_t = time.time() + 1.0

    # ---- команды страницы
    def do_set(self, cid: str, value) -> str:
        c = self.by_id.get(cid)
        if c is None or c["set"] is None:
            return "нет такой настройки"
        if c["kind"] == "slider":
            v = float(value)
            v = max(c["lo"], min(c["hi"], round(round(v / c["step"]) * c["step"], 6)))
        elif c["kind"] == "choice" and c.get("dyn"):
            try:
                v = int(value)
            except (TypeError, ValueError):
                return "нет такого варианта"
            scr = getattr(self.app, "screens", None)
            if not 1 <= v <= max(1, scr.count() if scr is not None else 1):
                return "нет такого монитора"
        elif c["kind"] == "choice":
            opts = [o[0] for o in c["options"]]
            if value not in opts:
                return "нет такого варианта"
            v = value
        elif c["kind"] == "switch":
            v = bool(value)
        else:
            v = None
        msg = self.call(lambda: c["set"](v))
        self.save_soon()
        return msg or ""

    def do_action(self, name: str, arg=None) -> str:
        app = self.app
        if name == "mode":
            return self.call(lambda: actions.set_mode(app, str(arg)))
        if name == "speed":
            d = 5.0 if float(arg or 0) > 0 else -5.0
            r = self.call(lambda: actions.speed_step(app, d))
            self.save_soon()
            return r
        return self.desk.action(name, arg)

    def icon(self, size: int) -> bytes:
        if size not in self._icons:
            from .tray import icon_image
            buf = io.BytesIO()
            icon_image(size).save(buf, format="PNG")
            self._icons[size] = buf.getvalue()
        return self._icons[size]


def _make_handler(rem: Remote):
    from .remote_page import page_html, manifest
    from . import desk_page

    class H(BaseHTTPRequestHandler):
        server_version = "ETS2AP"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):          # без журнала в консоль
            pass

        def _send(self, code, body: bytes, ctype="text/plain; charset=utf-8", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _route(self) -> str | None:
            """Путь после ключа или None (чужой адрес / нет ключа — 404, как будто сервера нет)."""
            if not _private(self.client_address[0]):
                return None
            parts = self.path.split("?", 1)[0].split("/", 2)       # ['', ключ, остальное]
            if len(parts) < 2 or not parts[1]:
                return None
            if not hmac.compare_digest(parts[1].encode(), str(rem.cfg.remote_key).encode()):
                return None
            if not _loopback(self.client_address[0]):        # своё окно настроек — не «телефон на связи»
                rem.last_client = (self.client_address[0], time.time())
            return parts[2] if len(parts) > 2 else ""

        def _nf(self):
            self._send(404, b"Not found")

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            r = self._route()
            if r is None:
                return self._nf()
            if self.path.split("?", 1)[0].count("/") == 1:          # /ключ без слэша — на /ключ/
                return self._send(301, b"", extra={"Location": f"/{rem.cfg.remote_key}/"})
            if r in ("", "index.html"):
                return self._send(200, page_html().encode("utf-8"), "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                   "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                   "connect-src 'self'; frame-ancestors 'none'"})
            if r == "desk" and _loopback(self.client_address[0]):
                return self._send(200, desk_page.page_html().encode("utf-8"), "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                   "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                   "connect-src 'self'; frame-ancestors 'none'"})
            if r == "qr.png":
                return self._send(200, qr_png(rem.url(), scale=6), "image/png")
            if r == "manifest.json":
                return self._send(200, manifest().encode("utf-8"), "application/manifest+json")
            if r in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
                size = 512 if "512" in r else 180 if "apple" in r else 192
                return self._send(200, rem.icon(size), "image/png", {"Cache-Control": "max-age=86400"})
            q = self.path.split("?", 1)[1] if "?" in self.path else ""
            if r == "api/schema":
                if "ui=desk" in q:
                    from .desk import layout
                    return self._json({"sections": rem.call(layout), "controls": public_schema(rem.all_ctrls)})
                return self._json({"sections": SECTIONS, "controls": public_schema(rem.ctrls)})
            if r == "api/state":
                try:
                    if "full=1" in q:
                        return self._json({**state(rem.app, rem.all_ctrls), **rem.desk.extras()})
                    return self._json(state(rem.app, rem.ctrls))
                except Exception as exc:
                    return self._json({"error": str(exc)}, 500)
            return self._nf()

        def do_POST(self):
            r = self._route()
            if r is None:
                return self._nf()
            # только JSON: чужая страница не пошлёт его без разрешения CORS, а его мы не даём
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, b"json only")
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 4096)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._json({"ok": False, "msg": "плохой запрос"}, 400)
            try:
                if r == "api/set":
                    msg = rem.do_set(str(body.get("id")), body.get("value"))
                elif r == "api/do":
                    msg = rem.do_action(str(body.get("action")), body.get("arg"))
                else:
                    return self._nf()
                return self._json({"ok": True, "msg": msg or ""})
            except Exception as exc:
                return self._json({"ok": False, "msg": f"не вышло: {exc}"}, 500)

    return H


__all__ = ["Remote", "controls", "state", "slider_fmt", "fw_text", "qr_b64", "qr_png", "OFF"]
