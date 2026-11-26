"""Главная программа автопилота.

    python -m autopilot            (или run.bat)

Клавиши (меняются в config.json):
  F8        — автопилот вкл/выкл (руль и скорость)
  End       — только руль (газ и тормоз твои)
  Insert    — меню поверх игры (там же все клавиши)
  PageUp/Dn — потолок скорости ±5 км/ч
Поворотник, включённый тобой: есть полоса в ту сторону — перестроение, нет — поворот на
ближайшей развилке. Руль или тормоз водителя сразу отключают автопилот.
"""

from __future__ import annotations

import csv
import ctypes
import math
import threading
import time
import winsound

import numpy as np
from dataclasses import dataclass, field
from pathlib import Path

from .bridge import Bridge, TruckState
from .config import ROOT, Config
from .paths import DATA, LOGS
from .control import Controller, Settings
from .map.build import build as build_map
from .map.build import cache_path
from .map.lanemap import LaneMap
from .planner import LEFT, RIGHT, Planner
from .route import Router

VK = {f"F{i}": 0x6F + i for i in range(1, 25)}
VK.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
VK.update({str(d): 0x30 + d for d in range(10)})
VK.update({f"NUMPAD{d}": 0x60 + d for d in range(10)})
VK.update({"PAGEUP": 0x21, "PAGEDOWN": 0x22, "END": 0x23, "HOME": 0x24, "INSERT": 0x2D, "DELETE": 0x2E,
           "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "SPACE": 0x20, "ENTER": 0x0D, "TAB": 0x09,
           "BACKSPACE": 0x08, "MULTIPLY": 0x6A, "ADD": 0x6B, "SUBTRACT": 0x6D, "DECIMAL": 0x6E, "DIVIDE": 0x6F,
           "PAUSE": 0x13, "SCROLL": 0x91, "MOUSE4": 0x05, "MOUSE5": 0x06, "MOUSE3": 0x04,
           "SEMICOLON": 0xBA, "PLUS": 0xBB, "COMMA": 0xBC, "MINUS": 0xBD, "PERIOD": 0xBE, "SLASH": 0xBF,
           "TILDE": 0xC0, "LBRACKET": 0xDB, "BACKSLASH": 0xDC, "RBRACKET": 0xDD, "QUOTE": 0xDE})
_user32 = ctypes.windll.user32
VK_NAME = {v: k for k, v in VK.items()}
# как показывать в меню
_PRETTY = {"PAGEUP": "Page Up", "PAGEDOWN": "Page Down", "INSERT": "Insert", "DELETE": "Delete", "END": "End",
           "HOME": "Home", "LEFT": "←", "RIGHT": "→", "UP": "↑", "DOWN": "↓", "SPACE": "Пробел",
           "ENTER": "Enter", "TAB": "Tab", "BACKSPACE": "Backspace", "MULTIPLY": "Num *", "ADD": "Num +",
           "SUBTRACT": "Num −", "DECIMAL": "Num .", "DIVIDE": "Num /", "PAUSE": "Pause", "SCROLL": "Scroll Lock",
           "MOUSE3": "Колесо мыши", "MOUSE4": "Мышь 4", "MOUSE5": "Мышь 5", "SEMICOLON": ";", "PLUS": "=",
           "COMMA": ",", "MINUS": "-", "PERIOD": ".", "SLASH": "/", "TILDE": "`", "LBRACKET": "[",
           "BACKSLASH": "\\", "RBRACKET": "]", "QUOTE": "'"}


def focus_game() -> bool:
    """Вернуть окну игры фокус (Windows иначе не даёт чужому процессу)."""
    h = _user32.FindWindowW(None, "Euro Truck Simulator 2")
    if not h:
        return False
    fg = _user32.GetForegroundWindow()
    if fg == h:
        return False
    k32 = ctypes.windll.kernel32
    t_fg = _user32.GetWindowThreadProcessId(fg, None)
    t_me = k32.GetCurrentThreadId()
    attached = t_fg and t_fg != t_me and _user32.AttachThreadInput(t_me, t_fg, True)
    try:
        _user32.BringWindowToTop(h)
        _user32.SetForegroundWindow(h)
    finally:
        if attached:
            _user32.AttachThreadInput(t_me, t_fg, False)
    return _user32.GetForegroundWindow() == h


def vk_code(name: str) -> int | None:
    n = (name or "").upper()
    if n in VK:
        return VK[n]
    if n.startswith("VK") and n[2:].isdigit():
        return int(n[2:])
    return None


def vk_name(code: int) -> str:
    return VK_NAME.get(code, f"VK{code}")


def key_label(name: str) -> str:
    """Название клавиши для человека."""
    n = (name or "").upper()
    if not n:
        return "—"
    if n.startswith("NUMPAD"):
        return "Num " + n[6:]
    return _PRETTY.get(n, n)


OFF, FULL, STEER = "выкл", "полный", "только руль"


AI_MAX = 70.0               # км/ч, пока рулит ИИ по картинке
BEEP_VOLUME = 0.12          # громкость сигналов 0..1 (config.json "beep_volume")


def beep(kind: str):
    tones = {"on": [(880, 90), (1320, 120)], "off": [(1320, 90), (660, 160)],
             "warn": [(1500, 120), (1500, 120), (1500, 120)], "info": [(1000, 80)]}

    def play():
        # winsound.Beep громкость не меняет (14.11: «звуки громкие») — тихая синусоида из памяти
        import io, struct, wave
        vol = max(0.0, min(1.0, float(BEEP_VOLUME)))
        rate = 22050
        frames = bytearray()
        for f, d in tones.get(kind, []):
            n = int(rate * d / 1000)
            t = np.arange(n) / rate
            env = np.minimum(1.0, np.minimum(t, t[::-1]) / 0.008)          # без щелчков на краях
            frames += (np.sin(2 * np.pi * f * t) * env * vol * 32767).astype("<i2").tobytes()
            frames += bytes(int(rate * 0.03) * 2)                             # пауза между нотами
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        try:
            winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)
        except Exception:
            pass

    threading.Thread(target=play, daemon=True).start()


class Keyboard:
    def __init__(self):
        self.prev: dict[int, bool] = {}
        self.paused = False            # меню ждёт новую клавишу — горячие клавиши молчат
        self.block: set[int] = set()   # клавиши, которые молчат до первого отпускания

    def pressed(self, name: str) -> bool:
        vk = vk_code(name)
        if vk is None:
            return False
        down = bool(_user32.GetAsyncKeyState(vk) & 0x8000)
        was = self.prev.get(vk, False)
        self.prev[vk] = down
        if vk in self.block:           # только что назначена в меню — ждём, пока отпустят
            if not down:
                self.block.discard(vk)
            return False
        return down and not was and not self.paused


@dataclass
class Status:
    mode: str = OFF
    game: bool = False
    message: str = "запуск…"
    speed_kmh: float = 0.0
    target_kmh: float = 0.0
    limit_kmh: float = 0.0
    max_kmh: float = 80.0
    why: str = ""
    lane: str = ""
    route: str = ""
    lead: str = ""
    lead_m: float = 0.0
    warnings: list = field(default_factory=list)
    # для оверлея
    path_fwd: object = None        # путь впереди в осях тягача: вперёд, вправо (м)
    path_right: object = None
    lane_change: int = 0
    turn_ahead: int = 0
    turn_distance: float = 1e9
    blinker: int = 0               # −1 левый, 1 правый (включён в игре)
    banner: str = ""
    banner_until: float = 0.0
    banner_warn: bool = False
    boxes: list = field(default_factory=list)
    lead_box: object = None
    vision_fps: float = 0.0
    device_active: bool = False
    mirror_boxes: dict = field(default_factory=dict)
    rest: str = ""
    side_busy: dict = field(default_factory=dict)
    # разметка на дороге: сцена (ar.Scene) — края ленты пути и коробки машин в координатах мира
    ar: object = None
    ar_fps: float = 0.0            # сколько кадров разметки в секунду выходит на деле
    # для подробного оверлея
    lat_err: float = 0.0
    steer_cmd: float = 0.0
    steer_game: float = 0.0
    thr_cmd: float = 0.0
    brk_cmd: float = 0.0
    seg: int = -1
    roll_deg: float = 0.0          # крен тягача, ° (+ — на левый борт)
    pitch_deg: float = 0.0         # наклон вперёд-назад, °


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        global BEEP_VOLUME
        BEEP_VOLUME = float(getattr(cfg, "beep_volume", BEEP_VOLUME))
        self.status = Status(max_kmh=cfg.max_speed_kmh)
        self.mode = OFF
        self.stop = threading.Event()
        self.kb = Keyboard()
        self.bridge = Bridge()
        self.map: LaneMap | None = None
        self.router: Router | None = None
        self.planner: Planner | None = None
        self.ctl = Controller(Settings(max_speed_kmh=cfg.max_speed_kmh, overspeed_kmh=cfg.overspeed_kmh,
                                       lat_accel=cfg.lat_accel, time_gap=cfg.time_gap,
                                       steer_input_gain=cfg.steer_input_gain,
                                       steer_mode=cfg.steer_mode, steer_rate=cfg.steer_rate))
        from .driver_input import DriverWatch
        self.watch = DriverWatch(axis_threshold=cfg.override_axis)
        self.expected_steer = 0.0     # какой руль игры должен получиться от нашей команды
        self.vision = None
        try:
            from .traffic import Traffic
            self.traffic = Traffic()          # машины из памяти игры (плагин ETS2LA), если стоит
        except Exception:
            self.traffic = None
        self._rels = None
        self._prev_path = None
        self._lead_id, self._lead_seen = None, 0
        try:
            from .gamemod import start_watcher
            start_watcher(lambda m: (self._event(m), setattr(self.status, "message", m)))
        except Exception:
            pass
        self._ar_src = None            # (машины, они же в осях пути, ведущая, влезает) — для рамок на дороге
        self.job_seq = -1
        self.route_busy = False
        self.our_blinker = 0           # какой поворотник включили мы
        self.driver_blinker_seen = 0   # на какой поворотник водителя уже отреагировали
        self.override_t = 0.0
        self.lost_t = 0.0
        self.last_cmd = (0.0, 0.0, 0.0)
        self.log_file = None
        self.log_writer = None
        self.menu_request = False
        self.menu_open = False         # меню на экране — фокус у него, это нормально
        self.check_request = False
        self.check_lines: list[str] = []
        self.check_running = False
        self.mode_request: str | None = None   # из меню: включить FULL/STEER или выключить
        self.rest = None
        self.yard = None
        self.lights = None
        self.pullover = None
        self._rels = None
        self.log_flush_t = 0.0

    # ---------------- запуск
    def load(self):
        path = cache_path()
        if not path.exists():
            self.status.message = "собираю карту из файлов игры (≈20 с)…"
            build_map(self.cfg.game_dir)
        # первый запуск установленной программы: дворы компаний и паромы тоже собрать из файлов игры
        try:
            from .map import yards as _yards, ferries as _ferries
            if not _yards.yards_path().exists():
                self.status.message = "собираю дворы компаний из файлов игры (≈1 мин, один раз)…"
                _yards.build(self.cfg.game_dir)
            if not _ferries.FERRY_PATH.exists():
                self.status.message = "собираю паромы из файлов игры…"
                _ferries.build(self.cfg.game_dir)
        except Exception as exc:
            self._event(f"дворы/паромы не собрались: {exc!r}")
        self.status.message = "загружаю карту…"
        self.map = LaneMap(path)
        self.router = Router(self.map)
        self.planner = Planner(self.map, self.router)
        from .rest import RestManager
        self.rest = RestManager(self)
        from .yard import YardManager
        self.yard = YardManager(self)
        from .lights import Lights
        self.lights = Lights(self.bridge, self._event)
        from .pullover import Pullover
        self.pullover = Pullover(self)
        if self.cfg.vision:
            self.set_vision(True)
        self.depthmap = None
        if getattr(self.cfg, "depth_obstacles", True):
            try:
                from .depthmap import DepthMap
                self.depthmap = DepthMap(self.cfg, self.vision)
            except Exception as exc:               # без неё двор как раньше — по файлам игры
                self._event(f"препятствия по глубине не запустились: {exc!r}")
        self.roadseg = None
        if getattr(self.cfg, "road_seg", True) and self.vision is not None:
            try:
                from .roadseg import RoadSeg
                self.roadseg = RoadSeg(self.cfg, self.vision)
            except Exception as exc:               # без неё — как раньше, только по карте
                self._event(f"дорога по картинке (YOLOP) не запустилась: {exc!r}")
        self.recorder = None
        if getattr(self.cfg, "record", False):
            try:
                from .recorder import Recorder
                self.recorder = Recorder(self.cfg, self._event)
            except Exception as exc:               # без записи всё работает
                self._event(f"запись примеров не запустилась: {exc!r}")
        self.status.message = "готов"

    def set_vision(self, on: bool):
        """Включить/выключить камеру на ходу (из меню или клавишей)."""
        self.cfg.vision = on
        if on and self.vision is None:
            try:
                from .vision import Vision
                self.vision = Vision(self.cfg)
                self.vision.start()
                self.status.warnings = [w for w in self.status.warnings if not w.startswith("камера")]
            except Exception as exc:   # без камеры всё работает, но без дистанции до машин
                self.vision = None
                self.status.warnings.append(f"камера выключена: {exc}")
        elif not on and self.vision is not None:
            self.vision.stop()
            self.vision = None
            self.ctl.lead_distance = self.ctl.lead_speed = None
            st = self.status
            st.lead, st.lead_m, st.boxes, st.lead_box, st.vision_fps = "", 0.0, [], None, 0.0

    # ---------------- маршрут
    def _read_nav(self) -> list:
        if getattr(self, "navroute", None) is None:
            try:
                from .navroute import NavRoute
                self.navroute = NavRoute()
            except Exception:
                self.navroute = False
        if not self.navroute:
            return []
        try:
            return self.navroute.read()
        except Exception:
            return []

    def _start_route(self, ts: TruckState):
        if self.route_busy or self.planner is None or self.planner.anchor < 0:
            return
        self.route_busy = True
        city, company, seg = ts.dest_city, ts.dest_company, self.planner.anchor

        nav = self._read_nav()

        def work():
            try:
                t0 = time.time()
                # главный источник — маршрут навигатора игры (заказ, мастерская, своя точка)
                if nav:
                    r_nav = self.router.to_nav(seg, nav)
                    if r_nav is None:
                        self._event(f"путь по навигатору не построился от {seg} ({len(nav)} узлов)")
                    if r_nav is not None:
                        self.planner.set_route(r_nav)
                        self.status.route = f"еду по навигатору игры ({nav[0][1] / 1000:.0f} км)"
                        self._event(f"маршрут по навигатору: {len(r_nav)} участков от {seg}")
                        return
                if not city:
                    self.planner.set_route(None)
                    self.status.route = "без заказа и без пути в навигаторе — еду прямо"
                    return
                route = self.router.to_company(seg, city, company)
                ferry = None
                if route is None:
                    # по дорогам не доехать (за морем) — едем к парому / поезду под Ла-Маншем
                    self.status.route = f"по дорогам до {city} не доехать — ищу паром…"
                    from .map import ferries as _ferries
                    ferry = self.router.via_ferry(seg, self.map.company_goals(city, company), _ferries.load())
                if ferry is not None:
                    fpath, a, b = ferry
                    self.planner.set_route(fpath)
                    kind = "поезд" if a.startswith("tunnel") else "паром"
                    self.status.route = (f"еду на {kind} {a} → {b}; у причала выбери рейс сам, "
                                         f"после переправы путь до {city} построю заново")
                    self._event(f"маршрут через {kind} {a} → {b}: {len(fpath)} участков от {seg}")
                elif route is None:
                    self.status.route = f"нет пути до {company} ({city}) — еду прямо"
                    self.planner.set_route(None)
                else:
                    km = sum(float(self.map.length[s]) for s in route) / 1000
                    self.planner.set_route(route)
                    self.status.route = f"путь до {company} ({city}) построен"
                    self._event(f"маршрут до {company} ({city}): {len(route)} участков от {seg}")
            finally:
                self.route_busy = False

        threading.Thread(target=work, daemon=True).start()

    # ---------------- журнал
    def _log(self, ts: TruckState, path, cmd):
        self._last_path, self._last_path_t = path, time.time()
        if not self.cfg.log:
            return
        if self.log_writer is None:
            d = LOGS
            d.mkdir(exist_ok=True)
            self.log_file = open(d / time.strftime("drive_%Y%m%d_%H%M%S.csv"), "w", newline="", encoding="utf-8")
            self.log_writer = csv.writer(self.log_file)
            self.log_writer.writerow(["t", "mode", "x", "z", "heading", "speed", "yaw_rate", "steer_in", "steer_eff",
                                      "thr_in", "brk_in", "thr_eff", "brk_eff", "cmd_steer", "cmd_thr", "cmd_brk", "target", "lat_err",
                                      "seg", "lc", "gain", "why", "lead"])
        self.log_writer.writerow([f"{time.time():.3f}", self.mode, f"{ts.x:.2f}", f"{ts.z:.2f}", f"{ts.heading:.4f}",
                                  f"{ts.speed:.2f}", f"{ts.yaw_rate:.4f}", f"{ts.steer_in:.3f}", f"{ts.steer_eff:.3f}",
                                  f"{ts.throttle_in:.3f}", f"{ts.brake_in:.3f}", f"{ts.throttle_eff:.3f}",
                                  f"{ts.brake_eff:.3f}", f"{cmd[0]:.3f}", f"{cmd[1]:.3f}",
                                  f"{cmd[2]:.3f}", f"{self.ctl.prev_target:.2f}",
                                  f"{path.lateral_error:.2f}" if path else "", self.planner.seg if self.planner else -1,
                                  path.lane_change if path else 0, f"{self.ctl.steer_gain:.3f}",
                                  (cmd[3] if len(cmd) > 3 else ""), self.status.lead])
        now = time.time()
        if now - self.log_flush_t > 1.0:      # чтобы журнал был виден, пока программа работает
            self.log_flush_t = now
            self.log_file.flush()

    # ---------------- включение/выключение
    def _yield_step(self, ts: TruckState, st):
        """Поворот на перекрёстке: машина поперёк будет в той же точке, что и мы, — ждём (junction.py)."""
        from . import junction as J
        now = time.time()
        if self.mode != FULL or not self._cars or self._prev_path is None:
            self._yield_until = 0.0
            return
        try:
            if not J.turning_at_junction(self._prev_path, self.map):
                self._yield_until = 0.0
                return
            our_len = 7.5 + ((ts.trailer_length + 6.0) if ts.trailer else 0.0)
            cf = J.conflict(self._cars, self._rels, self._prev_path, ts, our_len)
        except Exception as e:
            self._event(f"уступить: ошибка {e!r}")
            return
        d = None
        if cf is not None:
            s_c, cid, t_c = cf
            d = s_c - J.STOP_BEFORE
            # уже проехали точку остановки на ходу — встать не успеем, едем (дальше страхует дистанция)
            # и если встать до точки можно только тормознее, чем фура умеет (14.11: 16 м/с за 1 м)
            if ts.speed > 2.0 and (d < 1.0 or ts.speed ** 2 / (2.0 * max(d, 0.1)) > J.YIELD_MAX_DEC):
                d = None
            else:
                if getattr(self, "_yield_id", None) != cid:
                    self._yield_id = cid
                    self._event(f"уступаю: машина id={cid} будет на нашем пути через {t_c:.1f} с, "
                                f"точка встречи в {s_c:.0f} м")
                self._yield_until = now + 1.5
                self._yield_d = max(d, 0.0)
        if d is None and now < getattr(self, "_yield_until", 0.0):
            d = getattr(self, "_yield_d", None)        # проехала — ещё 1.5 с убедиться, что чисто
        if d is None:
            self._yield_id = None
            return
        if self.ctl.stop_distance is None or d < self.ctl.stop_distance:
            self.ctl.stop_distance = d
            self.ctl.stop_why = "уступаю"
        st.lead = (st.lead + " · " if st.lead else "") + f"уступаю через {max(d, 0):.0f} м"

    def _semaphore_step(self, ts: TruckState, st):
        """Шлагбаумы и светофоры (плагин ETS2LA): встать у закрытого/красного, на платной дороге и
        пункте проверки самому нажать Enter, чтобы открыли."""
        self.ctl.stop_distance = None
        if getattr(self, "sems", None) is None:
            try:
                from .semaphores import Semaphores
                self.sems = Semaphores()
            except Exception:
                self.sems = False
        if not self.sems or self._prev_path is None:
            return
        from .semaphores import GATE, L_TO_RED, ahead
        try:
            sem, d = ahead(self.sems.read(), self._prev_path, ts.speed)
        except Exception:
            return
        if sem is None:
            return
        # для разбора: первый раз увидели этот светофор/шлагбаум — записать
        if sem.id != getattr(self, "_sem_seen", None):
            self._sem_seen = sem.id
            hx, hz = ts.heading_vec
            self._event(f"{'шлагбаум' if sem.kind == GATE else 'светофор'} id={sem.id} через {d:.0f} м, "
                        f"состояние {sem.state}, смотрит·наш {sem.fx * hx + sem.fz * hz:+.2f}, до смены {sem.left:.0f} с")
        if not sem.stop:
            return
        if sem.state == L_TO_RED and sem.kind != GATE:
            # жёлтый: если мягко уже не встать — проезжаем
            if ts.speed * ts.speed / (2.0 * max(d, 1.0)) > 3.0:
                return
        self.ctl.stop_distance = d
        self.ctl.stop_why = "шлагбаум" if sem.kind == GATE else "красный"
        st.lead = (st.lead + " · " if st.lead else "") + f"{self.ctl.stop_why} через {max(d, 0):.0f} м"
        # стоим у закрытого шлагбаума — нажать Enter (оплата / проверка), не чаще раза в 5 с
        if (sem.kind == GATE and self.mode == FULL and abs(ts.speed) < 0.5 and d < 9.0
                and time.time() - getattr(self, "_gate_press_t", 0.0) > 5.0):
            self._gate_press_t = time.time()
            if self.press_action():
                self._event(f"шлагбаум id={sem.id}: нажал Enter (оплата/проверка)")
            else:
                # клавиша доходит только до окна в фокусе (12.11: водитель писал в другом окне)
                self._event(f"шлагбаум id={sem.id}: Enter не дошёл — окно игры не в фокусе")
                self.show_banner("Шлагбаум: нажми Enter (окно игры не в фокусе)")

    def _sync_drive_settings(self, ts: TruckState):
        """Настройки вождения из конфига в контроллер (режим, скорость на прямых, обгон, предел крена).
        Вызывается при включении и каждый тик: меню меняет их на ходу."""
        c = self.ctl.cfg
        c.fast_straights = bool(getattr(self.cfg, "fast_straights", True))
        c.fast_max_kmh = float(getattr(self.cfg, "fast_max_kmh", 110.0))
        c.lat_accel, c.time_gap = float(self.cfg.lat_accel), float(self.cfg.time_gap)
        c.decel = 1.3
        c.roll_acc_limit = 3.0 if ts.trailer else 3.8
        self.overtake_on = bool(getattr(self.cfg, "overtake", True))
        # режим задаёт значения ползунков (config.apply_preset из меню); здесь — только «характер»:
        # насколько энергично тормозить перед поворотами
        drive_mode = getattr(self.cfg, "drive_mode", "обычный")
        c.decel = {"спокойный": 0.9, "быстрый": 1.3}.get(drive_mode, 1.1)   # груженая фура реально сбрасывает медленнее, 1.8 было поздно
        c.overspeed_kmh = float(self.cfg.overspeed_kmh)

    def engage(self, mode: str, ts: TruckState):
        if ts.speed < -0.5:                     # стоя на R можно: сам включит D
            beep("warn")
            self.status.message = "включена задняя — переключи на D (или нейтраль) и включи снова"
            self.show_banner("Задняя передача — автопилот не включаю", warn=True)
            return
        if self.planner.anchor < 0:
            beep("warn")
            self.status.message = "не вижу дорогу под колёсами — выезжай на полосу"
            return
        if not ts.device_active:
            self.status.warnings.append("игра не опрашивает устройство автопилота — проверь привязку руля")
        if ts.cruise > 1.0:
            self.ctl.cfg.max_speed_kmh = round(ts.cruise * 3.6)
        c = self.ctl.cfg
        self._sync_drive_settings(ts)
        c.steer_input_gain, c.steer_mode, c.steer_rate = (self.cfg.steer_input_gain, self.cfg.steer_mode,
                                                         self.cfg.steer_rate)
        self.watch.axis_threshold = self.cfg.override_axis
        self.watch.arm()
        self.brake_floor = 1.0
        self.brake_hist = []
        self.brake_over_t = 0.0
        self.ctl.reset(ts)
        self.expected_steer = ts.steer_in
        self.mode = mode
        self.override_t = 0.0
        if mode == FULL and self.pullover is not None and not self.pullover.active():
            self.pullover.on_engage(ts)              # стоим на обочине, где сами встали, — вернуться в полосу
        beep("on")
        self.status.message = f"автопилот: {mode}"
        self.show_banner(f"Автопилот: {mode}")

    def press_action(self) -> bool:
        """«Действие» игры (Enter): шлагбаум, пропуск парковки. Через плагин игра его забирает, но
        12.11 ни шлагбаум, ни парковка на него не ответили — жмём ещё и клавишу (нужен фокус игры)."""
        self.bridge.activate()
        from .yard import tap_key
        return tap_key(0x0D)

    def disengage(self, why: str, warn: bool = False):
        if self.mode == OFF:
            return
        self.mode = OFF
        self.bridge.send(enabled=False)
        if getattr(self, "lights", None) is not None:
            self.lights.release()
        if self.our_blinker:
            self.our_blinker = 0
        beep("warn" if warn else "off")
        self.status.message = f"выключен: {why}"
        self._event(f"автопилот выключен: {why}")
        self.show_banner(f"Автопилот выключен: {why}", warn=warn or why.startswith("водитель"))

    def show_banner(self, text: str, warn: bool = False, seconds: float = 2.5):
        self.status.banner, self.status.banner_warn = text, warn
        self.status.banner_until = time.time() + seconds

    # ---------------- поворотники
    def _event(self, text: str):
        try:
            with open(LOGS / "events.txt", "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + text + "\n")
        except OSError:
            pass

    def _blinkers(self, ts: TruckState, path) -> tuple[int, int, int]:
        """Вернуть (намерение для планировщика, want_l, want_r)."""
        want_l = want_r = -1
        intent = 0
        driver = LEFT if ts.lblinker and self.our_blinker != LEFT else RIGHT if ts.rblinker and self.our_blinker != RIGHT else 0
        if driver and time.time() - getattr(self, "our_blink_t", 0.0) < 2.0:
            driver = 0          # это мы только что переключали поворотник, игра ещё не догнала
        if not self.cfg.driver_lane_change:
            driver = 0
        if driver and self.mode != OFF:
            intent = driver
            if driver == self.driver_blinker_seen and self.planner.lc_dir == 0 and self.planner.wait_msg:
                left, right = self.map.neighbors(self.planner.seg) if self.planner.seg >= 0 else (-1, -1)
                if (left if driver == LEFT else right) >= 0 and self.planner.request_lane_change(driver):
                    self.status.message = "перестраиваюсь " + ("влево" if driver == LEFT else "вправо")
                elif self.planner.wait_msg:
                    self.status.message = self.planner.wait_msg
            if driver != self.driver_blinker_seen:
                self.driver_blinker_seen = driver
                self._event(f"поворотник водителя: {'левый' if driver < 0 else 'правый'}, наш {self.our_blinker}, "
                            f"сегмент {self.planner.seg}, соседи {self.map.neighbors(self.planner.seg) if self.planner.seg >= 0 else None}")
                left, right = self.map.neighbors(self.planner.seg) if self.planner.seg >= 0 else (-1, -1)
                if (left if driver == LEFT else right) >= 0 and self.planner.request_lane_change(driver):
                    self.status.message = "перестраиваюсь " + ("влево" if driver == LEFT else "вправо")
        elif not driver:
            self.driver_blinker_seen = 0

        # свои сигналы: перестроение и поворот по маршруту
        need = 0
        if path is not None and self.mode != OFF:
            if path.lane_change:
                need = path.lane_change
            elif self.planner.route is not None and path.turn_ahead and path.turn_distance < 90:
                need = path.turn_ahead
        if not self.cfg.auto_blinkers:
            need = 0
        if need and not driver:
            if self.our_blinker != need:
                self.our_blinker = need
                self.our_blink_t = time.time()
            want_l, want_r = (1, 0) if need == LEFT else (0, 1)
        elif self.our_blinker and not need:
            # манёвр закончен — гасим свой поворотник
            want_l, want_r = 0, 0
            self.our_blink_t = time.time()
            if not ts.lblinker and not ts.rblinker:
                self.our_blinker = 0
        if self.driver_blinker_seen and path is not None and not path.lane_change and self.planner.lc_dir == 0:
            # водитель просил перестроение, оно закончилось — гасим его поворотник
            left, right = self.map.neighbors(self.planner.seg) if self.planner.seg >= 0 else (-1, -1)
            if self.status.message.startswith("перестраиваюсь"):
                want_l, want_r = 0, 0
                self.status.message = "перестроение закончено"
                self._event("перестроение закончено — гашу поворотник водителя")
        return intent, want_l, want_r

    def _hang_watch(self):
        """Если главный цикл молчит дольше 3 с — пишет стеки всех потоков в logs/hang.txt."""
        import sys
        import traceback
        dumped = False
        while not self.stop.is_set():
            time.sleep(1.0)
            late = time.perf_counter() - self._hb
            flag = DATA / "dump.flag"
            asked = flag.exists()
            if asked:
                try:
                    flag.unlink()
                except OSError:
                    pass
            if asked or late > 3.0 and not dumped:
                dumped = dumped or not asked
                try:
                    with open(LOGS / "hang.txt", "a", encoding="utf-8") as f:
                        f.write(f"\n=== {time.strftime('%H:%M:%S')} главный цикл молчит {late:.1f} с | {self.status.message} | mode={self.mode}\n")
                        for tid, frame in sys._current_frames().items():
                            f.write(f"--- поток {tid}\n" + "".join(traceback.format_stack(frame)))
                except Exception:
                    pass
            elif late < 1.0:
                dumped = False

    def _limiter_brake(self, ts) -> float:
        """Свой ограничитель скорости тягача (меню, truck_limit_kmh; 0 — выкл). Встроенный в игре —
        ровно 90 км/ч и не настраивается, его надо выключить в настройках игры. Выше предела — мягко
        подтормаживаем, сильнее чем дальше за пределом."""
        lim = float(getattr(self.cfg, "truck_limit_kmh", 0) or 0)
        if lim <= 0 or ts.paused:
            return 0.0
        over = ts.speed * 3.6 - lim
        if over <= 0.5:
            return 0.0
        return float(min(0.6, 0.05 + 0.06 * over))

    def _auto_upright(self, ts, dt):
        """Фура лежит (крен или тангаж больше 45°) и стоит 3 с — сама ставим на колёса (repair.py:
        быстрое сохранение → в нём фура ровно → загрузка). Меню → Сервис → «Ставить на колёса сам»."""
        from .repair import tilted
        if not getattr(self.cfg, "auto_upright", True) or not tilted(ts) or abs(ts.speed) > 1.0:
            self._flip_t = 0.0
            return
        self._flip_t = getattr(self, "_flip_t", 0.0) + dt
        gh = _user32.FindWindowW(None, "Euro Truck Simulator 2")
        if not gh or _user32.GetForegroundWindow() != gh:
            return                       # игра не в фокусе — быстрое сохранение она не возьмёт
        if self._flip_t < 3.0 or getattr(self, "_upright_busy", False) or                 time.time() - getattr(self, "_upright_last", 0.0) < 10.0:
            return
        self._upright_busy, self._upright_last = True, time.time()
        if self.mode != OFF:
            self.disengage("фура перевернулась")
        self._event(f"фура лежит (крен {math.degrees(ts.roll):+.0f}°) — ставлю на колёса")

        def work():
            try:
                from .repair import repair
                msg = repair(self.bridge, lambda m: setattr(self.status, "message", m), wear=False, upright=True,
                             pose=self._road_pose)
            except Exception as exc:
                msg = f"не смог поставить на колёса: {exc!r}"
            self.status.message = msg
            self._event("на колёса: " + msg)
            self.show_banner(msg, warn=not msg.startswith("фура на колёсах"))
            self._upright_busy = False
        threading.Thread(target=work, daemon=True).start()

    def _road_pose(self, ts):
        """Куда поставить лежащую фуру: ближайшая точка дороги по маршруту (полоса в сторону движения),
        иначе ближайшая обычная дорога до 200 м. → (x, y, z, курс) или None."""
        m = self.map
        if m is None:
            return None
        best = None

        def consider(seg):
            nonlocal best
            seg = int(seg)
            if m.no_truck[seg]:
                return
            dist, t, p, d, _lat = m.project(seg, ts.x, ts.z)
            if dist > 200.0:
                return
            score = dist - (15.0 if m.kind[seg] == 0 else 0.0)          # дорога лучше перекрёстка
            fx, fz = -math.sin(ts.heading), -math.cos(ts.heading)
            if not route and float(d[0]) * fx + float(d[1]) * fz < 0.0:
                score += 40.0                                            # без маршрута — полоса по ходу фуры
            if best is None or score < best[0]:
                best = (score, seg, t, p, d)
        route = getattr(self.planner, "route", None) if self.planner is not None else None
        if route:
            for seg in route[:400]:
                consider(seg)
        if best is None:
            for seg in m.segs_near(ts.x, ts.z, 200.0):
                if m.kind[int(seg)] == 0:
                    consider(seg)
        if best is None:
            return None
        _, seg, t, p, d = best
        y0, y1 = float(m.y[seg][0]), float(m.y[seg][1])
        y = y0 + (y1 - y0) * float(t)
        return float(p[0]), y, float(p[1]), math.atan2(-float(d[0]), -float(d[1]))

    def _stability_assist(self, ts, dt) -> tuple[float, float]:
        """Помощник устойчивости, пока рулишь сам (меню → Сервис → «Устойчивость»). Только тормоз, руль
        не трогает: 25.11 на 190 км/ч фуру раскачало влево-вправо, а подруливание помощника попадало
        не в такт и раскачивало сильнее — легла на бок. Теперь:
          * раскачка (боковое ускорение туда-сюда сильнее 3 м/с² за 2 с) — тормозит, пока не утихнет;
          * поворот у предела опрокидывания или крен больше 6° — подтормаживает;
          * занос без прицепа — подтормаживает (с прицепом тормоз в заносе его складывает).
        → (руль, тормоз)."""
        # 25.11: тормозить не надо — «Устойчивость» теперь в физике мода; тормоз только если сам включишь
        if not getattr(self.cfg, "stability_brake", False):
            return 0.0, 0.0
        v = abs(ts.speed)
        # только на большой скорости: в обычных поворотах на 50 км/ч тормозил зря (25.11)
        if ts.paused or v < 90 / 3.6 or ts.speed < 0:
            self._as_on = False
            self._sway = []
            return 0.0, 0.0
        now = time.time()
        brake = 0.0
        why = ""
        a_lat = v * float(ts.yaw_rate)                                           # + — влево
        roll = math.degrees(float(getattr(ts, "roll", 0.0)))
        # раскачка: знак бокового ускорения меняется при больших значениях
        sw = [e for e in getattr(self, "_sway", []) if now - e[0] < 2.0]
        if abs(a_lat) > 3.0 and (not sw or (sw[-1][1] > 0) != (a_lat > 0)):
            sw.append((now, a_lat))
        self._sway = sw
        if len(sw) >= 2:
            self._sway_until = now + 1.5
        if now < getattr(self, "_sway_until", 0.0):
            brake, why = 0.45, "раскачка"
        # поворот у предела / крен
        a0 = 4.5 if ts.trailer else 5.5
        ex = max((abs(a_lat) - a0) / 1.5, (abs(roll) - 6.0) / 3.0)
        if ex > 0.0:
            brake, why = max(brake, 0.1 + 0.35 * min(ex, 1.0)), why or "крен"
        # занос
        beta = math.atan2(float(getattr(ts, "lat_vel", 0.0)), v)            # + — несёт вправо
        if abs(beta) > math.radians(6.0) and not ts.trailer:
            brake, why = max(brake, 0.25), why or "занос"
        on = brake > 0.0
        if on and not getattr(self, "_as_on", False):
            self._event(f"помощник устойчивости ({why}): {v * 3.6:.0f} км/ч, занос {math.degrees(beta):+.1f}°, "
                        f"боковое {a_lat:+.1f} м/с², крен {roll:+.1f}°")
        self._as_on = on
        if on:
            self.status.why = f"держу фуру: {why}"
        return 0.0, brake

    def _ai_path(self, ts, path):
        """«ИИ рулит»: путь — середина полосы по линиям разметки на картинке (YOLOP, roadseg.py),
        а не по карте. Скорость не выше AI_MAX. Картинки нет полсекунды — снова по карте."""
        if not getattr(self, "ai_drive", False):
            return path
        # перестроение и повороты ведёт карта: ИИ видит только свою полосу (14.11: поворотник горел,
        # а ИИ держал полосу — проехал развилку)
        if path is not None and (path.lane_change or self.planner.lc_dir or path.turn_distance < 150.0):
            return path
        rs = getattr(self, "roadseg", None)
        vp = rs.vision_path() if rs is not None else None
        now = time.time()
        if vp is None:
            if path is not None and now - getattr(self, "_ai_ok_t", 0.0) > 0.5:
                self.status.why = "ИИ не видит полосу — веду по карте"
                return path
            vp = getattr(self, "_ai_last", None)
            if vp is None:
                return path
        else:
            self._ai_ok_t, self._ai_last = now, vp
        xz = vp["xz"]
        i0 = int(np.argmin(np.hypot(xz[:, 0] - ts.x, xz[:, 1] - ts.z)))
        part = xz[i0:]
        if len(part) < 6:
            return path
        from .planner import Path as PPath, _curvature
        s_ = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(part, axis=0).T))])
        p = PPath(xz=part, s=s_, curvature=_curvature(part), segs=list(path.segs) if path is not None else [],
                  lateral_error=float(vp["lat"]),
                  turn_ahead=path.turn_ahead if path is not None else 0,
                  turn_distance=path.turn_distance if path is not None else 1e9,
                  end_of_road=1e9)
        p.notes.append("ai")
        self.ctl.ext_cap = (AI_MAX / 3.6, "ИИ рулит по картинке", now + 0.5)
        return p

    def _road_check(self, ts, path):
        """Сверка пути по карте с дорогой на картинке (YOLOP, только вид из кабины): путь в 12–35 м
        впереди лежит на земле, которую нейросеть дорогой не считает, — сбавить скорость."""
        rs = getattr(self, "roadseg", None)
        if (rs is None or path is None or self.mode != FULL or ts.speed < 6.0 or path.lane_change
                or self.planner.fixed_xz is not None):
            self._road_bad_t = None
            return
        ss = np.arange(12.0, 35.1, 1.5)
        sp = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(path.xz, axis=0).T))])
        if sp[-1] < 20.0:
            self._road_bad_t = None
            return
        ss = ss[ss <= sp[-1]]
        px_ = np.interp(ss, sp, path.xz[:, 0])
        pz_ = np.interp(ss, sp, path.xz[:, 1])
        from .ar import path_heights
        py_ = path_heights(self.map, path, ts.x, ts.z, ts.y, ss)
        frac = rs.offroad(np.stack([px_, py_, pz_], 1))
        now = time.time()
        if frac is None or frac < 0.4:
            self._road_bad_t = None
            return
        if getattr(self, "_road_bad_t", None) is None:
            self._road_bad_t = now
            return
        if now - self._road_bad_t < 0.4:
            return
        cap = max(8.3, 0.6 * ts.speed)                 # не ниже 30 км/ч: это проверка, не автопилот
        self.ctl.ext_cap = (cap, f"картинка: путь уходит с дороги ({frac:.0%}) — сбавляю", now + 3.0)
        if now - getattr(self, "_road_evt_t", 0.0) > 10.0:
            self._road_evt_t = now
            self._event(f"дорога по картинке: путь в 12–35 м впереди на {frac:.0%} вне дороги, "
                        f"сбавляю до {cap * 3.6:.0f} км/ч (сегмент {self.planner.seg})")

    # ---------------- главный цикл
    def run(self):
        self._hb = time.perf_counter()
        threading.Thread(target=self._hang_watch, daemon=True).start()
        try:
            self.load()
        except Exception as exc:
            self.status.message = f"ошибка загрузки карты: {exc}"
            raise
        dt_target = 1.0 / 50.0
        last = time.perf_counter()
        last_frame = -1
        travelled_frame_t = time.perf_counter()
        self._hb = time.perf_counter()
        while not self.stop.is_set():
            now = time.perf_counter()
            self._hb = now
            dt = max(1e-3, min(0.1, now - last))
            last = now
            ts = self.bridge.read()
            if ts is None:
                self.status.game = False
                self.status.message = "жду игру (плагин ets2ap.dll не загружен)"
                self.bridge.send(enabled=False)
                if self.kb.pressed(self.cfg.keys.menu):      # меню и без игры (25.11)
                    self.menu_request = True
                time.sleep(0.05)
                continue
            self.status.game = True
            if self.check_request:
                self.check_request = False
                self._run_check(ts)
                continue
            if ts.paused or ts.frame == last_frame and now - travelled_frame_t > 0.5:
                self.bridge.send(enabled=self.mode != OFF, steering=self.last_cmd[0])
                self.status.message = "игра на паузе" if ts.paused else self.status.message
                if self.kb.pressed(self.cfg.keys.menu):      # меню и на паузе (25.11: раньше не открывалось)
                    self.menu_request = True
                time.sleep(0.05)
                continue
            if self.status.message == "игра на паузе":      # пауза снята — надпись больше не врёт
                self.status.message = f"автопилот: {self.mode}" if self.mode != OFF else ""
            if ts.frame != last_frame:
                travelled_frame_t = now
            last_frame = ts.frame
            self._tick(ts, dt)
            if getattr(self, "depthmap", None) is not None:
                self.depthmap.vision = self.vision
                self.depthmap.feed(ts)
            if getattr(self, "roadseg", None) is not None:
                self.roadseg.vision = self.vision
                self.roadseg.feed(ts)
            if getattr(self, "recorder", None) is not None:
                lp = getattr(self, "_last_path", None)
                fresh = lp is not None and time.time() - getattr(self, "_last_path_t", 0.0) < 0.3
                self.recorder.offer(ts, self.mode, self.vision, lp if fresh else None, self.last_cmd,
                                    self.planner, getattr(self.yard, "state", None) if self.yard else None)
            time.sleep(max(0.0, dt_target - (time.perf_counter() - now)))
        self.bridge.close()

    def _run_check(self, ts: TruckState):
        """Проверка связи из меню: только когда автопилот выключен и тягач стоит."""
        self.check_lines = []
        if self.mode != OFF:
            self.check_lines.append("сначала выключи автопилот")
            return
        from tools.check_input import run_check
        self.check_running = True
        try:
            run_check(self.bridge, out=self.check_lines.append)
        except Exception as exc:
            self.check_lines.append(f"ошибка проверки: {exc}")
        finally:
            self.check_running = False

    def _tick(self, ts: TruckState, dt: float):
        self._sync_drive_settings(ts)
        k = self.cfg.keys
        st = self.status
        st.speed_kmh = ts.speed * 3.6
        st.limit_kmh = ts.speed_limit * 3.6
        self._auto_upright(ts, dt)
        if self.vision is not None:
            self.vision.idle = self.mode == OFF
        st.roll_deg = math.degrees(float(getattr(ts, "roll", 0.0) or 0.0))
        st.pitch_deg = math.degrees(float(ts.pitch or 0.0))

        # клавиши
        if self.kb.pressed(k.toggle):
            self.disengage("клавиша") if self.mode != OFF else self.engage(FULL, ts)
        if self.kb.pressed(k.steer_only):
            self.disengage("клавиша") if self.mode != OFF else self.engage(STEER, ts)
        if self.kb.pressed(k.speed_up):
            self.ctl.cfg.max_speed_kmh = min(130, self.ctl.cfg.max_speed_kmh + 5)
            beep("info")
        if self.kb.pressed(k.speed_down):
            self.ctl.cfg.max_speed_kmh = max(10, self.ctl.cfg.max_speed_kmh - 5)
            beep("info")
        if self.kb.pressed(k.menu):
            self.menu_request = True
        if self.kb.pressed(k.vision_toggle):
            self.set_vision(not self.cfg.vision)
            self.show_banner("Камера: " + ("вкл" if self.cfg.vision else "выкл"))
        if self.kb.pressed(k.overlay_toggle):
            self.cfg.overlay = not self.cfg.overlay
        if self.kb.pressed(k.blinkers_toggle):
            self.cfg.auto_blinkers = not self.cfg.auto_blinkers
            self.show_banner("Свои поворотники: " + ("вкл" if self.cfg.auto_blinkers else "выкл"))
        if self.kb.pressed(k.yard_toggle):
            self.cfg.yard_exit = not self.cfg.yard_exit
            self.show_banner("Выезд со двора: " + ("вкл" if self.cfg.yard_exit else "выкл"))
        if self.kb.pressed(k.lane_change_toggle):
            self.cfg.driver_lane_change = not self.cfg.driver_lane_change
            self.show_banner("Перестроение по поворотнику: " + ("вкл" if self.cfg.driver_lane_change else "выкл"))
        # команды из файла (для проверок без клавиатуры): data/cmd.txt — full | steer | off
        if time.time() - getattr(self, "_cmd_t", 0.0) > 0.5:
            self._cmd_t = time.time()
            cf = DATA / "cmd.txt"
            if cf.exists():
                try:
                    c_ = cf.read_text(encoding="utf-8").strip().lower()
                    cf.unlink()
                except OSError:
                    c_ = ""
                if c_.startswith("bias"):
                    try:
                        self.planner.lat_bias = float(c_.split()[1]) if len(c_.split()) > 1 else 0.0
                    except ValueError:
                        self.planner.lat_bias = 0.0
                    self._event(f"сдвиг пути вбок: {self.planner.lat_bias:+.1f} м")
                elif c_ == "pullover":
                    if self.pullover is not None:
                        self.pullover.start()
                elif c_ in ("ai on", "ai off", "ai"):
                    self.ai_drive = (c_ == "ai on") or (c_ == "ai" and not getattr(self, "ai_drive", False))
                    self._event(f"ИИ рулит по картинке: {'да' if self.ai_drive else 'нет'}")
                    self.show_banner("ИИ рулит по картинке (YOLOP)" if self.ai_drive else "Рулит карта")
                    if self.ai_drive and getattr(self, "roadseg", None) is None and self.vision is not None:
                        try:
                            from .roadseg import RoadSeg
                            self.roadseg = RoadSeg(self.cfg, self.vision)
                        except Exception as exc:
                            self.ai_drive = False
                            self._event(f"YOLOP не запустился: {exc!r}")
                elif c_ in ("swing on", "swing off"):
                    self.swing_on = c_ == "swing on"
                    self._event(f"шире на поворотах: {'да' if self.swing_on else 'нет'}")
                if c_ in ("full", "steer", "off"):
                    self._event(f"команда из файла: {c_}")
                    self.mode_request = {"full": FULL, "steer": STEER, "off": OFF}[c_]
        req, self.mode_request = self.mode_request, None
        if req is not None:
            if req == OFF or req == self.mode:
                self.disengage("меню")
            else:
                self.mode = OFF
                self.engage(req, ts)
        self.ctl.cfg.truck_limit_kmh = float(getattr(self.cfg, "truck_limit_kmh", 0) or 0)
        st.max_kmh = self.ctl.cfg.max_speed_kmh
        st.mode = self.mode
        st.device_active = ts.device_active
        st.blinker = -1 if ts.lblinker else 1 if ts.rblinker else 0

        # заказ сменился — новый маршрут
        if (ts.job_seq != self.job_seq and self.planner.anchor >= 0
                and not (self.rest is not None and self.rest.active())):
            self.job_seq = ts.job_seq
            st.route = "строю путь…"
            self._start_route(ts)
        # навигатор игры сменил путь (поставил мастерскую/точку, взял заказ) — перестроить
        # пока едем к стоянке / отдыхаем — путь навигатора не трогаем (14.11: после паузы навигатор
        # перебил путь к стоянке, и автопилот проехал мимо); после отдыха подпись сменится — перестроит
        if (time.time() - getattr(self, "_nav_check_t", 0.0) > 1.0 and self.planner.anchor >= 0
                and not (self.rest is not None and self.rest.active())):
            self._nav_check_t = time.time()
            nav = self._read_nav()
            sig = (nav[-1][0] if nav else 0)
            if sig != getattr(self, "_nav_sig", None) and not self.route_busy:
                self._nav_sig = sig
                if nav or not ts.dest_city:
                    self._start_route(ts)
            elif (nav and self.planner.route is None and not self.route_busy
                  and time.time() - getattr(self, "_nav_retry_t", 0.0) > 5.0):
                # маршрута нет (не построился, когда навигатор ещё не проложил путь), а путь в
                # навигаторе есть — пробовать снова (12.11: без этого уехал в тупик без маршрута)
                self._nav_retry_t = time.time()
                self._start_route(ts)

        # машина впереди
        if self.vision is not None:
            lead = self.vision.lead()
            if lead is not None:
                self.ctl.lead_distance, rel = lead
                self.ctl.lead_cutin = bool(self.vision.lead_info)
                self.ctl.lead_young = bool(getattr(self.vision, "lead_young", False))
                self.ctl.lead_speed = max(0.0, ts.speed + rel)
                st.lead = f"{self.ctl.lead_distance:.0f} м"
                st.lead_m = self.ctl.lead_distance
            else:
                self.ctl.lead_distance = self.ctl.lead_speed = None
                self.ctl.lead_cutin = self.ctl.lead_young = False
                st.lead = ""
                st.lead_m = 0.0
            obs = self.vision.obstacle
            if obs is not None and (self.ctl.lead_distance is None or obs < self.ctl.lead_distance - 3.0):
                # препятствие ближе машины впереди (или машины нет) — как стоящая машина
                self.ctl.lead_distance, self.ctl.lead_speed, self.ctl.lead_cutin = obs, 0.0, False
                self.ctl.lead_young = False
                st.lead, st.lead_m = f"препятствие {obs:.0f} м", obs
            st.boxes = self.vision.last_boxes
            st.mirror_boxes = self.vision.mirror_boxes
            st.side_busy = dict(self.vision.side_busy)
            if st.side_busy != getattr(self, "_side_busy_prev", None):
                self._side_busy_prev = dict(st.side_busy)
                self._event(f"зеркала: слева «{st.side_busy.get('left') or 'свободно'}», справа «{st.side_busy.get('right') or 'свободно'}»")
            if self.vision.lead_info and st.lead:
                st.lead += " (влезает)"
            st.lead_box = self.vision.lead_box
            st.vision_fps = self.vision.fps

        # машины из памяти игры (плагин ETS2LA) — точнее камеры: если есть, верим им
        self._rels = None
        self._ar_src = None
        self.ctl.lead_accel = 0.0
        self._cars = None
        if self.traffic is not None and self._prev_path is not None:
            try:
                cars = self.traffic.read()
            except Exception:
                cars = []
            if self.traffic.ok():
                self._cars = cars
                from .traffic import pick_lead, relate
                hx, hz = ts.heading_vec
                rels = relate(cars, ts.x, ts.z, hx, hz, self._prev_path, ts.y)
                # высота — от НАШЕЙ ДОРОГИ в той точке, а не от кабины: на подъёме передняя выше на 7 м
                # законно, а машина на эстакаде над перекрёстком — нет (12.11: «машина впереди», которой нет)
                try:
                    ahead_ = [r for r in rels if r.s > 5.0]
                    if ahead_ and self.map is not None:
                        from .ar import path_heights
                        hs = path_heights(self.map, self._prev_path, ts.x, ts.z, ts.y,
                                          np.array([r.s for r in ahead_]))
                        for r, h in zip(ahead_, hs):
                            r.dy = r.dy - (float(h) - ts.y)
                            r.road_dy = True
                except Exception:
                    pass
                self._rels = rels
                ld, cut, leaving = pick_lead(rels, ts.speed)
                # разбор потерь: ведущая сменилась или пропала — записать все машины рядом в осях пути
                lid = ld.id if ld is not None else None
                if lid != getattr(self, "_dbg_lead", None):
                    self._dbg_lead = lid
                    try:
                        with open(__import__("autopilot.paths", fromlist=["LOGS"]).LOGS / "lead_debug.txt", "a",
                                  encoding="utf-8") as fh:
                            fh.write(f"{time.strftime('%H:%M:%S')} v={ts.speed * 3.6:.0f} ведущая={lid} "
                                     f"путь={float(self._prev_path.s[-1]):.0f}м\n")
                            for r in sorted(rels, key=lambda r: abs(r.s)):
                                if -30 < r.s < 220 and abs(r.e) < 12:
                                    fh.write(f"    id={r.id} s={r.s:6.1f} e={r.e:+5.2f} hw={r.half_w:.2f} "
                                             f"vл={r.v_long * 3.6:5.0f} vб={r.v_lat:+.2f} along={r.along:+.2f} "
                                             f"dy={r.dy:+.1f}\n")
                    except Exception:
                        pass
                # новая машина впереди — верим, когда держится 3 опроса подряд (≈0.1 с), кроме совсем близкой:
                # одиночный «скачок» (развязка, поворот пути) не должен давить на тормоз
                if ld is not None:
                    self._lead_seen = self._lead_seen + 1 if ld.id == self._lead_id else 1
                    self._lead_id = ld.id
                    if self._lead_seen < 3 and ld.s > 15.0:
                        ld = None
                else:
                    self._lead_id, self._lead_seen = None, 0
                self._ar_src = (cars, rels, ld, cut)
                if ld is not None:
                    self.ctl.lead_distance = max(ld.s, 0.5)
                    self.ctl.lead_speed = max(0.0, ld.v_long)
                    self.ctl.lead_accel = ld.acc
                    self.ctl.lead_cutin = cut
                    self.ctl.lead_young = False
                    st.lead = f"{ld.s:.0f} м, {ld.v_long * 3.6:.0f} км/ч" + (" (влезает)" if cut else "")
                    st.lead_m = ld.s
                else:
                    self.ctl.lead_distance = self.ctl.lead_speed = None
                    self.ctl.lead_cutin = self.ctl.lead_young = False
                    st.lead, st.lead_m = "", 0.0
                if leaving:
                    st.lead += (" · " if st.lead else "") + f"уходит из ряда {leaving[0].s:.0f} м — сбавляю мягко"
                st.lead_box = None

        self._semaphore_step(ts, st)
        self._yield_step(ts, st)
        if self.pullover is not None:
            try:
                self.pullover.update(ts, dt, st)
            except Exception as e:
                self._event(f"обочина: ошибка {e!r}")
                self.pullover.state = None
        tel_ = self.bridge.tel
        self.ctl.zone_cap = 5.0 if (tel_.job_active and 0.0 < tel_.nav_distance < 800.0) else None
        fx, fz = ts.heading_vec
        prev_intent = self.driver_blinker_seen
        if self.rest is not None:
            self.rest.update(ts, self.mode == FULL)
            st.rest = self.rest.status_line()
        if self.yard is not None:
            self.yard.update(ts)
        # старый «выезд к ближайшей дороге» — только вне дворов складов (там свой путь, yard.py)
        self.planner.allow_approach = self.cfg.yard_exit and not (
            self.yard is not None and (self.yard.active() or self.yard.yard_here(ts.x, ts.z) is not None))
        self.router.keep_right = self.cfg.keep_right
        vis = self.vision
        if self._rels is not None:
            from .traffic import side_busy
            rels_, v_ = self._rels, ts.speed
            self.planner.lane_free = lambda d: side_busy(rels_, v_, -1 if d < 0 else 1)
            st.side_busy = {"left": side_busy(rels_, v_, -1), "right": side_busy(rels_, v_, 1)}
        else:
            self.planner.lane_free = ((lambda d: vis.lane_free("left" if d < 0 else "right"))
                                      if vis is not None and self.cfg.mirrors else (lambda d: ""))
        self.planner.swing_len = ((ts.wheelbase + ts.trailer_length)
                                  if ts.trailer and getattr(self, "swing_on", True) else 0.0)
        path = self.planner.plan(ts.x, ts.z, fx, fz, ts.speed, prev_intent)
        if path is not None:
            self._prev_path = path
        self._last_notes = list(path.notes) if path is not None else []
        if path is not None and self.vision is not None:
            self.vision.set_path(ts, path)
        if self.rest is not None and self.rest.state == "route" and self.planner.off_route():
            r = self.router.find(self.planner.seg, self.rest.goals, max_nodes=150_000) if self.planner.seg >= 0 else None
            if r is not None:
                self.planner.set_route(r)
        elif self.rest is not None and self.rest.state in ("park", "parked", "exit"):
            pass
        elif self.yard is not None and self.yard.active():
            pass
        elif self.planner.off_route() and not self.route_busy and (ts.dest_city or getattr(self, "_nav_sig", 0)):
            pl_ = self.planner
            exp = pl_.route[pl_.route_i + 1] if pl_.route and pl_.route_i + 1 < len(pl_.route) else -1
            self._event(f"сошёл с маршрута: x={ts.x:.0f} z={ts.z:.0f}, еду по {pl_.seg} "
                        f"({'развязка' if self.map.kind[pl_.seg] == 1 else 'дорога'}), по маршруту было {exp}, "
                        f"поворотник л{int(ts.lblinker)} п{int(ts.rblinker)}, перестроение {pl_.lc_dir}")
            st.route = "сошёл с маршрута — перестраиваю…"
            self._start_route(ts)
        intent, want_l, want_r = self._blinkers(ts, path)
        pb_ = self.pullover.blinker() if self.pullover is not None else 0
        if pb_:
            want_l, want_r = (1, 0) if pb_ < 0 else (0, 1)
        while self.planner.events:
            self._event(self.planner.events.pop(0))
        if intent != prev_intent and path is not None:
            path = self.planner.plan(ts.x, ts.z, fx, fz, ts.speed, intent)

        path = self._ai_path(ts, path)
        if path is not None:
            d = path.xz[:160] - [ts.x, ts.z]
            st.path_fwd = d @ [fx, fz]
            st.path_right = d @ [-fz, fx]
            st.lane_change, st.turn_ahead, st.turn_distance = path.lane_change, path.turn_ahead, path.turn_distance
        else:
            st.path_fwd = st.path_right = None
        # разметка на дороге для оверлея: сцена в координатах мира (на экран её кладёт оверлей, по камере)
        if not (self.cfg.overlay and self.cfg.overlay_ar and self.mode != OFF):
            st.ar = None
        else:
            try:
                from . import ar
                st.ar = ar.build_scene(self.map, path, ts.x, ts.y, ts.z, self._ar_src)
            except Exception:
                st.ar = None
        if path is not None:
            seg = self.planner.seg
        if path is not None and "approach" in path.notes:
            st.lane = "выезд к дороге"
        elif path is not None and self.yard is not None and self.yard.state == "exit":
            st.lane = "выезд со двора"
        elif path is not None:
            if self.map.kind[seg] == 0:
                # как в правилах: первая — крайняя правая (в Британии — крайняя левая)
                n_, ln_ = int(self.map.nlanes[seg]), int(self.map.lane[seg])
                num = ln_ + 1 if int(self.map.flags[seg]) & (1 << 31) else n_ - ln_
                st.lane = f"полоса {num} из {n_}" + (" (правая)" if num == 1 and n_ > 1 else "")
            else:
                st.lane = "перекрёсток"
        else:
            st.lane = "вне дороги"

        self._road_check(ts, path)
        if self.mode == OFF:
            lim_b = self._limiter_brake(ts)
            as_steer, as_brake = self._stability_assist(ts, dt)
            lim_b = max(lim_b, as_brake)
            if lim_b > 0.0 or as_steer != 0.0:   # рулишь сам — ограничитель и помощник устойчивости
                self.bridge.send(enabled=True, steering=as_steer, throttle=0.0, brake=lim_b, lblinker=-1, rblinker=-1)
            else:
                self.bridge.send(enabled=False, lblinker=-1, rblinker=-1)
            st.target_kmh = 0.0
            if path is not None:
                st.target_kmh, st.why = self.ctl.target_speed(ts, path)
                st.target_kmh *= 3.6
            return

        # окно игры потеряло фокус (чужое окно, даже скрытое, перехватило ввод): игра перестаёт брать
        # руль/педали, а газ застывает на последнем значении — 11.11 так фура 7 с шла прямо с газом
        # в пол и разбилась. control_alive при этом мог оставаться «жив», поэтому смотрим ещё и на
        # само окно в фокусе и на то, доходят ли педали
        lost = False
        if self.mode != OFF and ts.speed > 2.0 and not self.menu_open:
            gh = _user32.FindWindowW(None, "Euro Truck Simulator 2")
            if gh and _user32.GetForegroundWindow() != gh:
                lost = True
            lc = getattr(self, "last_cmd", None)
            if lc is not None and lc[2] > 0.3 and ts.throttle_in > 0.8 and ts.brake_in < 0.05:
                lost = True                    # тормозим, а в игре газ в пол — команды не доходят
        self.lost_t = getattr(self, "lost_t", 0.0) + dt if lost else 0.0
        if self.lost_t > 0.15 and time.time() - getattr(self, "refocus_t", 0.0) > 0.4:
            self.refocus_t = time.time()
            ok = focus_game()
            self._event(f"фокус игры потерян на ходу ({ts.speed * 3.6:.0f} км/ч) — возвращаю: {'ok' if ok else 'не вышло'}")
            if ok:
                self.show_banner("Вернул фокус игре — что-то перехватило окно", warn=True)
        if not ts.control_alive:
            self.unfocused_t = getattr(self, "unfocused_t", 0.0) + dt
            # на ходу без фокуса игра не берёт руль — тягач едет вслепую. Если фокус увело
            # чужое окно (не наше меню), сразу возвращаем его игре
            if (self.unfocused_t > 0.25 and ts.speed > 2.0 and not self.menu_open
                    and time.time() - getattr(self, "refocus_t", 0.0) > 1.0):
                self.refocus_t = time.time()
                if focus_game():
                    self.show_banner("Вернул фокус игре — что-то перехватило окно", warn=True)
            if self.unfocused_t > 0.6:
                st.message = "игра не берёт команды — окно игры не в фокусе?"
        else:
            self.unfocused_t = 0.0
        # водитель вмешался?
        sent_u, sent_t, sent_b = self.last_cmd
        why = self.watch.check()
        if why:
            self.disengage(why)
            return
        if self.cfg.steer_mode == "position":
            # руль игры = руль водителя + наш (усиленный игрой); разница — это водитель
            if abs(ts.steer_in - self.expected_steer) > self.cfg.override_steer:
                self.override_t += dt
                if self.override_t > 0.25:
                    self.disengage("водитель взял руль")
                    return
            else:
                self.override_t = 0.0
        # педаль тормоза водителя (руль с педалями); на R и стоя игра путает педали — там не смотрим
        # игра получает наш тормоз с задержкой — сравниваем с максимумом наших команд за 0.6 с;
        # игра сама держит тормоз на месте (≈0.6 у автомата) — считаем от минимума после включения
        now_t = time.time()
        hist = self.__dict__.setdefault("brake_hist", [])
        hist.append((now_t, sent_b))
        while hist and now_t - hist[0][0] > 0.6:
            hist.pop(0)
        sent_max = max(b for _, b in hist)
        extra = max(ts.brake_in - sent_max, 0.0)
        self.brake_floor = min(getattr(self, "brake_floor", 1.0), extra)
        if (self.cfg.pedals_analog and ts.speed > 1.0 and self.bridge.tel.displayed_gear >= 0
                and extra > self.brake_floor + self.cfg.override_brake):
            self.brake_over_t = getattr(self, "brake_over_t", 0.0) + dt
        else:
            self.brake_over_t = 0.0
        if self.brake_over_t > 0.3:
            self.disengage("водитель тормозит")
            return
        if ts.parking_brake and self.mode == FULL:
            st.message = "стоит ручник — сними его"

        if path is None:
            self.lost_t += dt
            if self.lost_t > 1.5:
                self.disengage("потерял дорогу", warn=True)
                return
            # держим руль и мягко тормозим
            self.bridge.send(enabled=True, steering=sent_u, throttle=0.0,
                             brake=0.25 if self.mode == FULL else 0.0)
            return
        self.lost_t = 0.0

        # газ автопилота доходит до игры? (на стоянке на ручнике игра его не показывала)
        if self.mode == FULL and sent_t > 0.25 and ts.throttle_in < 0.05 and ts.throttle_eff < 0.05:
            self.no_throttle_t = getattr(self, "no_throttle_t", 0.0) + dt
            if self.no_throttle_t > 2.5:
                st.message = "газ автопилота не доходит до игры — включи «только руль» и газуй сам, пришли журнал"
        else:
            self.no_throttle_t = 0.0
        # держаться правого ряда: машина впереди близко и медленнее — не уходим (обгон)
        # только на трассе (знак 80+), в городе ряд не меняем без нужды маршрута
        if (self.mode == FULL and self.cfg.keep_right and path.lane_change == 0
                and ts.speed_limit * 3.6 >= 79.0 and ts.speed * 3.6 > 50.0):
            slow_lead = (self.ctl.lead_distance is not None and self.ctl.lead_distance < 70.0
                         and (self.ctl.lead_speed or 0.0) < ts.speed - 2.0)
            if not slow_lead:
                self.planner.keep_right_step(ts.speed, time.time())
        # обгон: впереди медленная (на 10+ км/ч медленнее, чем ехали бы сами), левый ряд свободен,
        # развилки и съезда по маршруту ближе 1.5 км нет — уходим влево; обратно вернёт keep_right
        if (self.mode == FULL and getattr(self, "overtake_on", True) and path.lane_change == 0
                and ts.speed_limit * 3.6 >= 79.0 and ts.speed * 3.6 > 45.0
                and self.ctl.lead_distance is not None and self.ctl.lead_distance < 120.0
                and not self.ctl.lead_cutin
                and (self.ctl.lead_speed or 0.0) < getattr(self.ctl, "free_speed", 0.0) - 2.8
                and time.time() - getattr(self, "_overtake_t", 0.0) > 10.0):
            why_not = self.planner.can_overtake()
            if not why_not and self.planner.request_lane_change(self.planner.fast_side()):
                self._overtake_t = time.time()
                self._event(f"обгоняю: впереди {self.ctl.lead_distance:.0f} м, "
                            f"{(self.ctl.lead_speed or 0) * 3.6:.0f} км/ч")
        cmd = self.ctl.update(ts, path, dt, steer_only=self.mode == STEER)
        if getattr(self.ctl, "events_g", None):
            self._event(self.ctl.events_g)
            self.ctl.events_g = None
        # двор по плану вперёд-назад (yard_rs): руль и педали — свои, в т.ч. задний ход
        yard_rs = self.mode == FULL and self.yard is not None and self.yard.rs_driving()
        if yard_rs:
            try:
                cmd = self.yard.rs_command(ts, dt, cmd)
            except Exception as e:
                self._event(f"двор: ошибка езды по плану {e!r} — снимаю план")
                self.yard.cancel("ошибка езды по плану")
                cmd.throttle, cmd.brake = 0.0, 0.3
        # разбор резких «поворотов»: цель скорости упала на 12+ км/ч за тик — записать путь до и после
        prev_info = getattr(self, "_path_dbg", None)
        cur_info = (cmd.target_speed, list(path.segs[:8]), float(np.max(np.abs(path.curvature[:60])))
                    if len(path.curvature) else 0.0, path.lane_change, self.planner.seg)
        if (prev_info is not None and self.mode == FULL and ts.speed > 8.0
                and (prev_info[0] - cmd.target_speed) * 3.6 > 12.0):
            try:
                with open(__import__("autopilot.paths", fromlist=["LOGS"]).LOGS / "curve_debug.txt", "a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%H:%M:%S')} v={ts.speed * 3.6:.0f} цель {prev_info[0] * 3.6:.0f}→"
                             f"{cmd.target_speed * 3.6:.0f} ({cmd.debug.get('why', '')})\n"
                             f"    было: участок {prev_info[4]} путь {prev_info[1]} макс кривизна {prev_info[2]:.4f} lc={prev_info[3]}\n"
                             f"    стало: участок {cur_info[4]} путь {cur_info[1]} макс кривизна {cur_info[2]:.4f} lc={cur_info[3]}\n")
            except Exception:
                pass
        self._path_dbg = cur_info
        self.planner.advance_lane_change(max(ts.speed, 0.0) * dt, ts.speed)
        self.last_cmd = (cmd.steering, cmd.throttle, cmd.brake)
        # упёрлись: газ большой, а не едем — что-то мешает (забор, бордюр, ручник)
        # игра сама не даёт газ (водитель задремал — ввод заморожен, 12.11) — это не «упёрлись», ждём
        if (self.mode == FULL and cmd.throttle > 0.6 and abs(ts.speed) < 0.3 and ts.engine_on
                and ts.throttle_eff > 0.3
                and not (self.rest and self.rest.state == "parked")):
            self.stall_t = getattr(self, "stall_t", 0.0) + dt
            if self.stall_t > 2.5:
                self.stall_t = 0.0
                self.disengage("стоит ручник" if ts.parking_brake else "упёрся — что-то мешает ехать", warn=True)
                return
        else:
            self.stall_t = 0.0
        st.lat_err, st.steer_cmd, st.steer_game = path.lateral_error, cmd.steering, cmd.steer_game
        st.thr_cmd, st.brk_cmd, st.seg = cmd.throttle, cmd.brake, self.planner.seg
        self.expected_steer = max(-1.0, min(1.0, cmd.steer_game))
        # коробка в нейтрали (так после загрузки игры), а ехать надо — включить D
        want_drive = (self.mode == FULL and (ts.gear == 0 or self.bridge.tel.displayed_gear < 0)
                      and cmd.throttle > 0.05 and abs(ts.speed) < 1.0
                      and not (yard_rs and self.yard.rs_reversing))   # сдаём назад: газ в R — это тормоз
        # двигатель заглушен (так после загрузки заказа) — завести: «E» в игре (в плагине кнопки нет)
        wants_go = cmd.throttle > 0.05 or (yard_rs and self.yard.rs_reversing and cmd.brake > 0.05)
        if (self.mode == FULL and not ts.engine_on and wants_go
                and time.time() - getattr(self, "_engine_t", 0.0) > 4.0):
            self._engine_t = time.time()
            from .yard import VK_E, tap_key
            if tap_key(VK_E):
                self._event("завожу двигатель (E)")
        parkbrake = self.rest.want_parkbrake() if self.rest else -1
        if self.pullover is not None and self.pullover.want_parkbrake():
            parkbrake = 1
        if parkbrake == 1:
            cmd.throttle, cmd.brake, want_drive = 0.0, 0.2, False
        elif self.rest and self.rest.state == "exit" and ts.parking_brake:
            parkbrake = 0                          # выезжаем — снять ручник
        elif (self.mode == FULL and ts.parking_brake and wants_go
              and not (self.rest and self.rest.active())
              and not (self.pullover and self.pullover.state == "wait_merge")):
            parkbrake = 0                          # игра сама поставила (после удара/загрузки) — снять
        self.bridge.send(enabled=True, steering=cmd.steering, throttle=cmd.throttle, brake=cmd.brake,
                         lblinker=want_l, rblinker=want_r, drive=want_drive, parkbrake=parkbrake)
        if self.lights is not None and getattr(self.cfg, "auto_lights", True):
            try:
                lim = ts.speed_limit * 3.6
                self.lights.update(ts, self.bridge.tel.game_minutes, self._rels, cmd.brake,
                                   city=0 < lim <= 60 or bool(self.yard and self.yard.state))
            except Exception as e:                 # свет не должен ронять управление
                self._event(f"свет: ошибка {e!r}")
                self.lights = None
        st.target_kmh = cmd.target_speed * 3.6
        st.why = cmd.debug.get("why", "")
        if (path.end_of_road < 40 and ts.speed < 0.5 and not (self.rest and self.rest.active())
                and not (self.yard and self.yard.state in ("enter", "exit"))):
            self.disengage("приехали" if self.planner.route is not None else "дальше дороги нет")
        self._log(ts, path, (*self.last_cmd, st.why))
