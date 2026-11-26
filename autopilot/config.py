"""Настройки автопилота (config.json рядом с программой; создаётся при первом запуске)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .paths import CONFIG as CONFIG_PATH, SRC as ROOT, find_game_dir


# режимы вождения — наборы настроек: выбрал режим, и ползунки встают на эти значения (их можно
# подправить; режим помнит только «характер» — насколько резко тормозить)
DRIVE_PRESETS = {
    "спокойный": dict(max_speed_kmh=80.0, overspeed_kmh=0.0, fast_straights=False, fast_max_kmh=90.0,
                      lat_accel=1.1, time_gap=2.8, overtake=False, keep_right=True),
    "обычный": dict(max_speed_kmh=90.0, overspeed_kmh=0.0, fast_straights=True, fast_max_kmh=110.0,
                    lat_accel=1.5, time_gap=2.2, overtake=True, keep_right=True),
    "быстрый": dict(max_speed_kmh=130.0, overspeed_kmh=10.0, fast_straights=True, fast_max_kmh=140.0,
                    lat_accel=2.3, time_gap=1.7, overtake=True, keep_right=True),
}


def apply_preset(cfg, name: str) -> None:
    for k, v in DRIVE_PRESETS.get(name, {}).items():
        setattr(cfg, k, v)
    cfg.drive_mode = name


@dataclass
class Keys:
    """Клавиши. Пустая строка — без клавиши. Названия — как в app.VK (F8, END, NUMPAD5, MOUSE4…)."""
    toggle: str = "F8"            # включить/выключить автопилот (руль + скорость)
    steer_only: str = "END"       # только руль, скоростью управляешь сам (F7 занят игрой)
    speed_up: str = "PAGEUP"      # +5 км/ч к потолку скорости
    speed_down: str = "PAGEDOWN"  # −5 км/ч
    menu: str = "INSERT"          # меню поверх игры
    vision_toggle: str = ""       # камера (умный круиз) вкл/выкл
    overlay_toggle: str = ""      # оверлей вкл/выкл
    blinkers_toggle: str = ""     # свои поворотники вкл/выкл
    lane_change_toggle: str = ""  # перестроение по поворотнику водителя вкл/выкл
    yard_toggle: str = ""         # выезд со двора к дороге вкл/выкл


@dataclass
class Config:
    game_dir: str = field(default_factory=lambda: find_game_dir() or
                          r"C:\Program Files (x86)\Steam\steamapps\common\Euro Truck Simulator 2")
    keys: Keys = field(default_factory=Keys)
    max_speed_kmh: float = 80.0
    overspeed_kmh: float = 0.0
    lat_accel: float = 1.5
    time_gap: float = 2.2
    # перехват управления водителем
    override_steer: float = 0.15      # руль водителя отличается от нашего больше чем на столько
    override_brake: float = 0.20      # тормоз водителя сильнее нашего на столько
    override_axis: float = 0.08       # насколько сдвинуть ось руля/педали, чтобы забрать управление
    # как игра понимает наш руль — меряет check.bat (см. control.Settings)
    steer_mode: str = "rate"
    steer_rate: float = 0.8
    steer_input_gain: float = 1.0
    pedals_analog: bool = False       # газ/тормоз автопилота видны в телеметрии как есть
    # распознавание машин впереди (камера)
    vision: bool = True
    camera_hfov_deg: float = 70.0     # горизонтальный угол обзора камеры в игре
    monitor: int = 1                  # номер монитора с игрой
    vision_fps: float = 15.0          # сколько раз в секунду смотреть на картинку
    vision_score: float = 0.35        # уверенность, с которой машина считается найденной
    vision_range_m: float = 160.0     # дальше этого машины не учитываются
    mirrors: bool = True              # смотреть в зеркала перед перестроением
    depth: bool = True                # расстояние до машин по глубине кадра (ReShade + ap_depth)
    depth_near: float = 0.213         # ближняя плоскость камеры: метры = depth_near / глубина
    obstacle_depth: bool = False      # тормозить перед любым препятствием (по глубине), пока проверяется
    eye_height: float = 2.7           # высота глаз над дорогой, м
    camera_pitch_deg: float = 12.9    # камера смотрит вниз на столько (подогнано по дороге)
    # области зеркал на экране (доли ширины/высоты: x1, y1, x2, y2), камера в кабине
    mirror_left: list = field(default_factory=lambda: [0.0, 0.54, 0.095, 0.82])
    mirror_right: list = field(default_factory=lambda: [0.867, 0.083, 0.988, 0.368])
    log: bool = True
    depth_obstacles: bool = False     # во дворах препятствия ещё и по глубине кадра (depthmap.py)
    road_seg: bool = False            # сверять путь с дорогой на картинке (YOLOP, вид из кабины)
    truck_limit_kmh: float = 0.0        # свой ограничитель скорости тягача, км/ч (0 — выкл); и для ручной езды
    beep_volume: float = 0.12         # громкость сигналов вкл/выкл/предупреждений, 0..1
    # запись примеров для лёгкой нейросети (картинка + телеметрия + путь), см. recorder.py
    record: bool = False
    record_dir: str = r"D:\ETS2-AI\data"
    record_hz: float = 10.0
    record_max_gb: float = 30.0       # папка больше — запись останавливается
    record_min_free_gb: float = 20.0  # на диске меньше — тоже
    # поведение
    auto_blinkers: bool = True        # сам включает поворотник при перестроении и повороте
    auto_lights: bool = True          # сам включает фары, дальний, аварийку (нужен плагин со светом)
    driver_lane_change: bool = True   # поворотник водителя = перестроиться / повернуть
    rest_auto: bool = False           # устал — сам ищет стоянку и встаёт (в игре ещё не проверено)
    rest_sleep: bool = True           # на стоянке сам ложится спать
    rest_threshold_min: int = 90      # за сколько игровых минут до отдыха искать стоянку
    keep_right: bool = True           # на многополосной дороге держаться правее (маршрут)
    fast_straights: bool = True       # на трассе выше знака, где впереди прямо
    fast_max_kmh: float = 110.0       # до скольки на прямых
    overtake: bool = True             # обгонять медленных по левому ряду
    drive_mode: str = "обычный"       # спокойный / обычный / быстрый
    yard_exit: bool = False           # со двора компании ехать к ближайшей дороге (заборов не видит!)
    # оверлей
    overlay: bool = True
    overlay_detail: str = "обычный"     # компактный, обычный, подробный
    overlay_corner: str = "верх-центр"  # верх-центр, лево-верх, право-верх, лево-низ, право-низ
    overlay_scale: float = 1.0
    overlay_alpha: float = 1.0          # непрозрачность
    overlay_minimap: bool = True
    overlay_minimap_m: float = 90.0     # на сколько метров вперёд мини-карта
    overlay_tilt: bool = True           # окошко «наклон фуры»: крен и уклон
    auto_upright: bool = True           # перевернулся и стоишь 3 с — сам ставит фуру на колёса
    overlay_boxes: bool = True          # рамки вокруг найденных машин
    overlay_sign: bool = True           # знак ограничения скорости
    overlay_banner: bool = True         # крупные надписи при вкл/выкл
    overlay_ar: bool = True             # путь и рамки машин прямо на дороге (нужен плагин ets2la_plugin.dll)
    overlay_ar_fps: int = 120           # сколько раз в секунду обновлять разметку на дороге (30–240)
    overlay_ar_fill: bool = True        # заливка ленты пути «сеточкой»; выкл — только две линии по краям
    # меню поверх игры не забирает фокус (мышь на время меню перехватывается) — автопилот
    # продолжает вести; выкл — меню по-старому берёт фокус, и игра автопилот не слушает
    menu_no_focus: bool = True
    # пока открыто меню, гасить поворот камеры встречным движением мыши (игра читает мышь мимо перехвата)
    menu_cancel_camera: bool = True
    # меню на телефоне (remote.py): свой веб-сервер в домашней сети; без ключа из ссылки он ничего не отдаёт
    remote: bool = True
    remote_key: str = ""                # создаётся при первом запуске
    remote_port: int = 47950
    # телефон на связи или включён второй экран — панель автопилота (скорость, мини-карта, состояние)
    # только там, поверх игры остаются лишь разметка на дороге и рамки машин
    overlay_to_aux: bool = True
    # второй монитор как вспомогательный экран (panel.py): "" — ещё не спрашивали, "да", "нет"
    second_screen: str = ""
    second_screen_monitor: int = 0      # номер монитора (как в «Монитор с игрой»); 0 — первый не игровой
    config_version: int = 0

    @staticmethod
    def load() -> "Config":
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            keys = Keys(**raw.pop("keys", {}))
            known = {k: v for k, v in raw.items() if k in Config.__dataclass_fields__}
            cfg = Config(keys=keys, **known)
        else:
            cfg = Config()
        if cfg.config_version < 2:
            # F7 и F9 заняты игрой: меню переехало на Insert, «только руль» — на End
            if cfg.keys.steer_only == "F7":
                cfg.keys.steer_only = "END"
            if cfg.keys.menu == "F9":
                cfg.keys.menu = "INSERT"
            cfg.config_version = 2
        if cfg.config_version < 3:
            # левое зеркало без спидометра игры внизу
            if list(cfg.mirror_left) == [0.0, 0.54, 0.095, 0.86]:
                cfg.mirror_left = [0.0, 0.54, 0.095, 0.82]
            cfg.config_version = 3
        if cfg.config_version < 4:
            # «препятствие по глубине» принимает дорогу на повороте за стену — пока выключено
            cfg.obstacle_depth = False
            cfg.config_version = 4
        if cfg.config_version < 5:
            # оверлей в левом верхнем углу закрывал левое зеркало — теперь полоса сверху по центру
            if cfg.overlay_corner == "лево-верх":
                cfg.overlay_corner = "верх-центр"
            cfg.config_version = 5
        if cfg.config_version < 6:
            # новое: путь и машины рисуются прямо на дороге — включено
            cfg.overlay_ar = True
            cfg.config_version = 6
        if cfg.config_version < 7:
            # разметка на дороге обновляется 120 раз в секунду
            cfg.overlay_ar_fps = 120
            cfg.config_version = 7
        if cfg.config_version < 8:
            # «сам ищет стоянку» уводил с маршрута навигатора на грунтовку (12.11) — выключено, пока
            # не проверено в игре; включается в меню
            cfg.rest_auto = False
            cfg.config_version = 8
        if cfg.config_version < 9:
            # новое: меню не забирает фокус у игры — включено
            cfg.menu_no_focus = True
            cfg.config_version = 9
        if cfg.config_version < 10:
            # новое: при открытом меню камера от мыши не крутится — включено
            cfg.menu_cancel_camera = True
            cfg.config_version = 10
        if not cfg.remote_key:
            # у каждого своя ссылка для телефона: случайный ключ (128 бит), без него сервер молчит
            import secrets
            cfg.remote_key = secrets.token_urlsafe(16)
        cfg.save()   # дописать новые поля
        return cfg

    def save(self):
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
