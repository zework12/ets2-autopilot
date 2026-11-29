"""Окно настроек на компьютере — данные для страницы desk_page.py (окно WebView2, settings_window.py).

Разделы, карточки, строки и тексты — те же, что в прежнем меню на Tk (menu.py), чтобы ничего не
потерялось: функции и клавиши, вождение, считывание, оверлей, телефон и второй монитор, сервис.
Настройки, которые есть и на телефоне, берутся из remote.controls() (одни и те же id); здесь —
только недостающие и раскладка по карточкам.

Клавиши ловятся так же, как в меню: опрос GetAsyncKeyState всех клавиш, пока не нажмут новую
(Esc — отмена). Работает, даже когда окно настроек — отдельный процесс.
"""
from __future__ import annotations

import os
import threading
import time

from . import actions
from .app import FULL, OFF, STEER, key_label, vk_code, vk_name


def _menu():
    from . import menu
    return menu


# ---------------------------------------------------------------- недостающие настройки
def extra_controls(app) -> list[dict]:
    cfg = app.cfg
    out: list[dict] = []

    def add(kind, id_, get, set_, **kw):
        out.append({"id": id_, "kind": kind, "sec": None, "title": kw.pop("title", id_), "hint": "",
                    "get": get, "set": set_, **kw})

    def attr(name, cast=bool):
        return (lambda: cast(getattr(cfg, name))), (lambda v: setattr(cfg, name, cast(v)))

    def sl(lo, hi, step, dec=0, pre="", suf="", pct=False):
        return {"lo": lo, "hi": hi, "step": step, "dec": dec, "pre": pre, "suf": suf, "pct": pct}

    def mode_set(m):
        def s(v):
            msg = actions.set_mode(app, m if v else "off")
            return msg or None
        return s

    add("switch", "mode_full", lambda: app.mode == FULL, mode_set("full"))
    add("switch", "mode_steer", lambda: app.mode == STEER, mode_set("steer"))

    for name, cast, spec in (
            ("rest_threshold_min", int, sl(30, 240, 10, suf=" мин")),
            ("vision_fps", float, sl(5, 30, 1, suf=" к/с")),
            ("vision_score", float, sl(0.2, 0.8, 0.05, dec=2)),
            ("vision_range_m", float, sl(60, 200, 10, suf=" м")),
            ("camera_hfov_deg", float, sl(40, 110, 1, suf="°")),
            ("override_axis", float, sl(0.03, 0.3, 0.01, dec=2)),
            ("overlay_scale", float, sl(0.7, 1.6, 0.05, dec=2, suf="×")),
            ("overlay_alpha", float, sl(0.3, 1.0, 0.05, pct=True)),
            ("overlay_minimap_m", float, sl(50, 200, 10, suf=" м")),
            ("overlay_ar_fps", int, sl(30, 240, 10, suf=" к/с"))):
        g, s = attr(name, cast)
        if name == "override_axis":
            def s(v, _s=s):                                  # и в самом наблюдателе за водителем
                _s(v)
                try:
                    app.watch.axis_threshold = float(v)
                except Exception:
                    pass
        add("slider", name, g, s, **spec)

    for name in ("depth", "mirrors", "overlay_minimap", "overlay_tilt", "overlay_ar_fill", "overlay_boxes",
                 "overlay_sign", "overlay_banner"):
        g, s = attr(name)
        add("switch", name, g, s)
    g, s = attr("overlay_detail", str)
    add("choice", "overlay_detail", g, s,
        options=[("компактный", "Компактный"), ("обычный", "Обычный"), ("подробный", "Подробный")])
    g, s = attr("overlay_corner", str)
    add("choice", "overlay_corner", g, s, ui="corner",
        options=[("лево-верх", "слева сверху"), ("верх-центр", "сверху по центру"), ("право-верх", "справа сверху"),
                 ("лево-низ", "слева снизу"), ("право-низ", "справа снизу")])
    g, s = attr("monitor", int)
    add("choice", "monitor", g, s, dyn="monitors", options=[])

    # ---- телефон и второй монитор
    def set_remote(v):
        cfg.remote = bool(v)
        rem = getattr(app, "remote", None)
        if rem is not None:
            if v:
                rem.start()
            else:
                rem.stop()
        return None
    add("switch", "remote", lambda: bool(cfg.remote), set_remote)

    def set_second(v):
        scr = getattr(app, "screens", None)
        if scr is not None:
            scr.set_enabled(bool(v))
        else:
            cfg.second_screen = "да" if v else "нет"
    add("switch", "second_screen", lambda: cfg.second_screen == "да", set_second)

    def get_second_mon():
        scr = getattr(app, "screens", None)
        from .panel import second_index
        return second_index(cfg, scr.mons if scr is not None else [])

    def set_second_mon(v):
        cfg.second_screen_monitor = int(v)
        scr = getattr(app, "screens", None)
        if scr is not None:
            scr.update()
    add("choice", "second_screen_monitor", get_second_mon, set_second_mon, dyn="monitors2", options=[])
    return out


# ---------------------------------------------------------------- раскладка
def _c(id_, title=None, hint=None, **kw):
    d = {"t": "ctl", "id": id_, **kw}
    if title is not None:
        d["title"] = title
    if hint is not None:
        d["hint"] = hint
    return d


def _f(title, hint, key, sw=None, val=None):
    return {"t": "func", "title": title, "hint": hint, "key": key, "sw": sw, "val": val}


def _a(title, hint, label, act, style="normal"):
    return {"t": "act", "title": title, "hint": hint, "label": label, "act": act, "style": style}


def layout() -> list[dict]:
    """Разделы → карточки → строки. Тексты — из прежнего меню."""
    M = _menu()
    desc = {k: (title, sub, d) for k, title, sub, d in M.Menu.SECTIONS}

    def sec(key, cards, reset=""):
        title, sub, d = desc[key]
        return {"key": key, "title": title, "sub": sub, "desc": d, "reset": reset, "cards": cards}

    functions = sec("functions", [
        {"title": "", "items": [{"t": "note", "text": M.MOD_HINT}]},
        {"title": "Режим", "items": [
            _f("Автопилот: руль и скорость", "Ведёт по полосе, держит скорость и дистанцию.", "toggle", "mode_full"),
            _f("Только руль", "Рулит сам, газ и тормоз твои.", "steer_only", "mode_steer")]},
        {"title": "Помощники", "items": [
            _f("Умный круиз по камере", "Видит машину впереди и держит до неё дистанцию.", "vision_toggle", "vision"),
            _f("Свои поворотники", "Сам мигает при перестроении и повороте по маршруту.", "blinkers_toggle",
               "auto_blinkers"),
            _f("Перестроение по твоему поворотнику", "Включил поворотник — перестроится или повернёт.",
               "lane_change_toggle", "driver_lane_change"),
            _f("Выезд со двора к дороге", "Со стоянки компании сам доедет до ближайшей дороги. "
               "Заборов не видит — включай, только если путь к воротам свободен.", "yard_toggle", "yard_exit"),
            _f("Оверлей", "Панель автопилота и разметка поверх игры.", "overlay_toggle", "overlay")]},
        {"title": "Скорость и меню", "items": [
            _f("Потолок скорости +5 км/ч", "", "speed_up", val="ceiling"),
            _f("Потолок скорости −5 км/ч", "", "speed_down"),
            _f("Это меню", "Клавишу меню убрать нельзя — только заменить.", "menu")]},
    ], reset="Клавиши по умолчанию")

    driving = sec("driving", [
        {"title": "Режим вождения", "items": [
            _c("drive_mode", "Режим", "Выбери — и настройки ниже встанут под режим, потом их можно подправить. "
               "Спокойный: по знакам, мягко, далеко от машины, без обгонов. Обычный: до 110 на трассе. "
               "Быстрый: до 140, меньше сбрасывает в поворотах, ближе к машине, обгоняет. "
               "Крен и занос следит в любом режиме.")]},
        {"title": "Скорость", "items": [
            _c("max_speed_kmh", "Потолок скорости", "Быстрее не поедет, даже если знак разрешает."),
            _c("overspeed_kmh", "Превышение знака", "На сколько можно ехать быстрее знака."),
            _c("fast_straights", "Быстро на прямых", "На трассе (знак 80+) разгоняется выше знака, где впереди "
               "прямо; перед поворотами сбрасывает."),
            _c("fast_max_kmh", "Скорость на прямых", "До скольки разгоняться на трассе, когда впереди прямо."),
            _c("lat_accel", "Скорость в поворотах", "Меньше — плавнее; с тяжёлым прицепом лучше 1.2–1.5.")]},
        {"title": "Дистанция и ряды", "items": [
            _c("time_gap", "Дистанция до машины впереди", "Сколько секунд пути держать до неё."),
            _c("keep_right", "Держаться правого ряда", "На автобане едет в правом ряду, после обгона возвращается."),
            _c("overtake", "Обгонять медленных", "Машина впереди медленнее на 10+ км/ч и левый ряд свободен — "
               "обгонит и вернётся вправо.")]},
        {"title": "Отдых", "items": [
            _c("rest_auto", "Сам искать стоянку, когда устал", "Заранее находит зону отдыха по пути, заезжает и "
               "встаёт так, чтобы влез прицеп."),
            _c("rest_sleep", "На стоянке сам ложиться спать", ""),
            _c("rest_threshold_min", "Искать стоянку заранее", "За сколько игровых минут до обязательного отдыха.")]},
    ], reset="Сбросить раздел")

    reading = sec("reading", [
        {"title": "Машины вокруг", "items": [{"t": "info", "id": "traffic"}]},
        {"title": "Камера", "items": [
            _c("vision", "Камера (умный круиз)", "Ищет машины впереди на экране."),
            {"t": "info", "id": "cam"},
            _c("vision_fps", "Частота", "Чаще — точнее дистанция, но больше нагрузка на видеокарту."),
            _c("vision_score", "Уверенность", "Ниже — замечает больше машин, но чаще ошибается."),
            _c("vision_range_m", "Дальность", "Машины дальше этого не учитываются."),
            _c("camera_hfov_deg", "Угол обзора камеры в игре", "Как в настройках камеры игры — от него зависит "
               "расстояние."),
            _c("depth", "Расстояние по глубине кадра (ReShade)", "Точное расстояние до машин. Нужен ReShade с "
               "дополнением автопилота в папке игры."),
            _c("monitor", "Монитор с игрой", "", show="mon2")]},
        {"title": "Зеркала", "items": [
            _c("mirrors", "Смотреть в зеркала перед перестроением", "Не перестроится, пока в зеркале с той стороны "
               "машина рядом или догоняет. Камера в кабине (клавиша 1), голову не поворачивать."),
            _a("Где зеркала на экране", "Если сдвинул сиденье или голову — обведи мышью левое, потом правое "
               "зеркало.", "Отметить зеркала", "mirrors")]},
        {"title": "Водитель", "items": [
            _c("override_axis", "Чувствительность к водителю", "Насколько сдвинуть руль или педаль, чтобы забрать "
               "управление. A/D, стрелки и S/↓ забирают сразу.")]},
    ], reset="Сбросить раздел")

    overlay = sec("overlay", [
        {"title": "Панель", "items": [
            _c("overlay", "Показывать оверлей", "Полоса с режимом, скоростью и тем, что происходит."),
            _c("overlay_to_aux", "Панель на телефоне или втором экране — не поверх игры",
               "Пока открыто меню на телефоне или включён вспомогательный экран, скорость, мини-карта и состояние "
               "показываются только там. Поверх игры остаются разметка на дороге и рамки машин."),
            _c("overlay_detail", "Подробность", "Компактный — режим и скорость. Подробный — ещё руль, газ, "
               "отклонение от полосы."),
            _c("overlay_corner", "Место на экране", "Щёлкни на схеме экрана. Сверху по центру — не закрывает "
               "зеркала и дорогу."),
            _c("overlay_scale", "Размер", ""),
            _c("overlay_alpha", "Непрозрачность", "")]},
        {"title": "Мини-карта", "items": [
            _c("overlay_minimap", "Мини-карта пути", "Путь впереди рядом с полосой: вперёд — вверх."),
            _c("overlay_minimap_m", "Метров вперёд", "На сколько метров вперёд показывать путь."),
            _c("overlay_tilt", "Наклон фуры", "Окошко рядом с мини-картой: крен фуры (вид сзади) и уклон дороги.")]},
        {"title": "На дороге и на экране", "items": [
            _c("overlay_ar", "Путь и машины на дороге", "Лента пути и рамки машин поверх игры: за кем едем — "
               "оранжевая, влезает — жёлтая."),
            _c("overlay_ar_fill", "Заливка ленты пути", "Без неё — только края ленты (легче для видеокарты)."),
            _c("overlay_ar_fps", "Разметка: кадров в секунду", "Сколько раз в секунду перерисовывать путь и рамки."),
            _c("overlay_boxes", "Рамки вокруг машин", "Рамки машин, найденных камерой, и в зеркалах."),
            _c("overlay_sign", "Знак ограничения скорости", ""),
            _c("overlay_banner", "Крупные надписи при вкл/выкл", "")]},
    ], reset="Сбросить раздел")

    phone = sec("phone", [
        {"title": "Меню на телефоне", "items": [
            _c("remote", "Меню на телефоне", "Телефон в той же сети Wi-Fi управляет автопилотом и настройками. "
               "Всё идёт напрямую ноутбук ↔ телефон, без интернета и чужих серверов."),
            {"t": "phone"}]},
        {"title": "Оверлей", "items": [
            _c("overlay_to_aux", "Панель только на телефоне или втором экране", "Пока телефон на связи или включён "
               "вспомогательный экран, скорость, мини-карта и состояние автопилота — только там, поверх игры их "
               "нет. Выключи — будут и там, и поверх игры.")]},
        {"title": "Второй монитор", "items": [
            {"t": "info", "id": "nomon", "show": "mon1"},
            _c("second_screen", "Вспомогательный экран", "На втором мониторе — режим, скорость, что происходит и "
               "быстрые настройки. Щелчки по нему не забирают фокус у игры, автопилот продолжает вести.",
               show="mon2"),
            _c("second_screen_monitor", "Какой монитор", "Монитор с игрой — во вкладке «Считывание».",
               show="mon3")]},
    ])

    service = sec("service", [
        {"title": "Мод автопилота для игры", "items": [
            {"t": "note", "text": M.MOD_HINT},
            _c("truck_limit_kmh", "Ограничитель скорости тягача", "Свой ограничитель: и когда рулишь сам, и для "
               "автопилота. Встроенный в игре — ровно 90 км/ч и не настраивается: выключи его в настройках игры "
               "(Геймплей → ограничитель скорости), тогда работает этот."),
            _c("mod_money", "Деньги за заказы", "Доход за заказы: биржа грузов, быстрые заказы, нанятые водители. "
               "Мод — один файл autopilot_mod.scs: включи его один раз в менеджере модов профиля; всё, что "
               "меняется здесь, действует со следующего запуска игры."),
            _c("mod_power", "Мощность тягача", "Тяга всех двигателей: быстрее разгон и подъёмы в горку. До ×15."),
            _c("mod_top", "Максимальная скорость тягача", "Сколько тягач сможет разогнать на высшей передаче, до "
               "400 км/ч. Разгон на каждой передаче станет мягче — добавь мощность (примерно столько раз, во "
               "сколько максималка выше 140: 300 — ×2,5, 400 — ×3 и больше)."),
            _c("mod_physics", "Руль и тормоза", "Улучшено: на скорости игра меньше урезает поворот руля "
               "(автопилоту легче проходить повороты, клавиатурой рулится живее), тормоза на 40% сильнее."),
            _c("mod_stable", "Устойчивость", "Колёса держатся за дорогу: жёсткий стабилизатор и амортизаторы, "
               "прицеп и кабина почти не кренятся — фуру куда труднее положить на бок. Тормозить сам автопилот "
               "не будет."),
            _c("mod_grip_k", "Сцепление колёс в повороте", "Меньше — на большой скорости фуру сносит вбок, а не "
               "кладёт на бок. Больше — держит дорогу крепче, но легче опрокинуться. В игре — ×1."),
            _a("Починить тягач и прицеп", "Бесплатно и на месте: тягач, прицеп и груз — как новые. Нажми и сними "
               "игру с паузы (Esc): игра быстро сохранится и загрузится на том же месте.", "Починить", "repair",
               "accent"),
            _a("Поставить на дорогу", "Застрял, съехал, упёрся в отбойник — фура с прицепом встанет на ближайшую "
               "дорогу по пути, носом по ходу. Нажми и сними игру с паузы; когда откроется список сохранений — "
               "«Загрузить» на верхнем.", "На дорогу", "to_road"),
            _c("auto_upright", "Ставить на колёса сам", "Фура перевернулась и лежит 3 секунды — игра быстро "
               "сохранится и загрузится уже с фурой на колёсах на ближайшей дороге по пути. Кнопка «Починить» "
               "тоже ставит на колёса, если фура лежит.")]},
        {"title": "Проверка связи с игрой", "items": [
            _a("Проверить, слушает ли игра автопилот", "Тягач на ручнике, автопилот выключен. Меню закроется, руль "
               "покачается, мигнёт поворотник; итог появится здесь.", "Проверить", "check", "accent"),
            {"t": "text", "id": "check"}]},
        {"title": "Карта и журналы", "items": [
            _a("Карта", "Пересобрать после обновления игры или нового DLC с картой.", "Пересобрать", "rebuild"),
            {"t": "info", "id": "map", "accent": True},
            _a("Журналы поездок", "Пришли их, если что-то пошло не так.", "Открыть папку", "logs")]},
        {"title": "Программа", "items": [
            _a("Закрыть программу автопилота", "Оверлей и автопилот выключатся, игра останется.", "Выход", "exit",
               "danger")]},
    ])
    return [functions, driving, reading, overlay, phone, service]


# ---------------------------------------------------------------- живые подписи
class Desk:
    """Состояние окна настроек на стороне программы: клавиши, подсказка внизу, карта, захват клавиши."""

    def __init__(self, app, rem):
        self.app, self.rem = app, rem
        self.note_text, self.note_t = "", 0.0
        self.map_text = ""
        self.capturing = ""
        self._cap_id = 0

    def note(self, text: str):
        self.note_text, self.note_t = text or "", time.time()

    # ---- что показать
    def _traffic(self):
        app = self.app
        if actions.traffic_ok(app):
            return ("Данные из памяти игры есть: машины вокруг известны точно — расстояние, скорость, ряд. "
                    "Камера остаётся запасным способом.")
        if app.vision is not None:
            return ("Данных из памяти игры нет (не стоит плагин ets2la_plugin.dll или игра не запущена) — "
                    "машины ищет камера.")
        return ("Данных из памяти игры нет и камера выключена — автопилот не видит машины. "
                "Включи камеру ниже.")

    def _cam(self):
        v = self.app.vision
        if v is None:
            w = [x for x in self.app.status.warnings if x.startswith("камера")]
            return w[-1] if w else "Камера выключена."
        try:
            prov = v.det.provider.replace("ExecutionProvider", "")
        except Exception:
            prov = "?"
        dep = "глубина есть" if getattr(v, "depth_ok", False) else "глубины нет"
        return f"Камера работает: {self.app.status.vision_fps:.0f} к/с на {prov}, {dep}."

    def _seen(self):
        lc = self.rem.last_client
        if not lc:
            return "Телефон ещё не заходил.", "faint"
        ago = time.time() - lc[1]
        if ago < 5:
            return f"Телефон на связи ({lc[0]}).", "ok"
        if ago >= 60:
            return f"Телефон заходил {int(ago // 60)} мин назад ({lc[0]}).", "dim"
        return f"Телефон заходил {int(ago)} с назад ({lc[0]}).", "dim"

    def extras(self) -> dict:
        from .game_keys import conflict
        from .remote import fw_text
        app, cfg, rem = self.app, self.app.cfg, self.rem
        keys = {}
        for k in cfg.keys.__dataclass_fields__:
            name = getattr(cfg.keys, k)
            busy = (conflict(name) or "") if name else ""
            keys[k] = {"label": key_label(name) if name else "", "busy": busy}
        scr = getattr(app, "screens", None)
        n = scr.count() if scr is not None else 1
        if rem.net is None:
            fw = ("Проверяю брандмауэр Windows…", "dim")
        else:
            fw = fw_text(rem.net)
        return {
            "keys": keys, "capture": self.capturing, "monitors": n, "game_monitor": int(cfg.monitor),
            "note": self.note_text if time.time() - self.note_t < 6 else "",
            "remote_on": rem.running(), "remote_err": rem.error, "url": rem.url() if rem.running() else "",
            "fw": list(fw), "seen": list(self._seen()),
            "info": {"traffic": self._traffic(), "cam": self._cam(), "map": self.map_text,
                     "ceiling": f"сейчас {app.ctl.cfg.max_speed_kmh:.0f} км/ч",
                     "nomon": "Второго монитора нет. Подключи его — программа сама спросит, сделать ли его "
                              "вспомогательным экраном."},
        }

    # ---- клавиши
    def assign(self, key: str, name: str):
        """Как Menu.assign: одна клавиша — одна функция, у меню клавиша есть всегда."""
        M = _menu()
        from .game_keys import bindings as game_bindings, conflict as game_conflict
        keys = self.app.cfg.keys
        note = ""
        if name:
            if name == keys.menu and key != "menu":
                self.note(f"{key_label(name)} открывает меню — выбери другую")
                return
            for other in keys.__dataclass_fields__:
                if other != key and getattr(keys, other) == name:
                    setattr(keys, other, "")
                    note = f"{key_label(name)} была у другой функции — там клавиша снята"
            busy = game_conflict(name)
            if not note and busy:
                note = f"в игре на {key_label(name)} тоже есть действие: {busy}"
            elif not note and name in M._GAME_KEYS and not game_bindings():
                note = f"{key_label(name)} скорее всего занята в игре — проверь её настройки управления"
        if key == "menu" and not name:
            name = keys.menu
            note = "у меню клавиша должна быть"
        setattr(keys, key, name)
        self.app.cfg.save()
        self.note(note)

    def capture(self, key: str):
        """Ждать новую клавишу для функции key (Esc — отмена), в своём потоке."""
        M = _menu()
        if key not in self.app.cfg.keys.__dataclass_fields__:
            return
        self._cap_id += 1
        my = self._cap_id
        self.capturing = key
        kb = self.app.kb
        kb.paused = True
        self.note("нажми новую клавишу · Esc — отмена")

        def down(v):
            return M._key_down(v)

        def run():
            base = {v for v in M.CAPTURE_VKS if down(v)}
            t_end = time.time() + 20
            got = None
            while my == self._cap_id and time.time() < t_end:
                if down(M.VK_ESC):
                    break
                now = {v for v in M.CAPTURE_VKS if down(v)}
                base &= now
                new = sorted(now - base - {M.VK_ESC})
                if new:
                    got = new[0]
                    break
                time.sleep(0.02)
            if my != self._cap_id:
                return
            self.capturing = ""
            if got is None:
                self.note("")
            else:
                kb.block.add(got)                       # не сработать сразу, пока её держат
                self.rem.call(lambda: self.assign(key, vk_name(got)))
                while down(got):
                    time.sleep(0.03)
            while down(M.VK_ESC):
                time.sleep(0.03)
            time.sleep(0.15)
            if my == self._cap_id:
                kb.paused = False

        threading.Thread(target=run, daemon=True).start()

    def stop_capture(self):
        if self.capturing:
            self._cap_id += 1
            self.capturing = ""
            self.app.kb.paused = False
            self.note("")

    # ---- сброс раздела (как в меню: второе нажатие подтверждает — это делает страница)
    def reset(self, sec: str):
        from .config import Config, Keys
        M = _menu()
        cfg = self.app.cfg
        if sec == "functions":
            d = Keys()
            for name in d.__dataclass_fields__:
                setattr(cfg.keys, name, getattr(d, name))
            self.note("клавиши возвращены к начальным")
        elif sec in M.Menu.RESET:
            d = Config()
            ctl = self.app.ctl.cfg
            for name in M.Menu.RESET[sec]:
                val = getattr(d, name)
                setattr(cfg, name, val)
                if name in M.Menu.CTL_ATTRS:
                    setattr(ctl, name, val)
            self.note("настройки раздела возвращены к начальным")
        cfg.save()

    # ---- кнопки
    def action(self, name: str, arg=None) -> str:
        app, rem = self.app, self.rem
        ui = getattr(app, "settings_ui", None)
        if name == "capture":
            self.capture(str(arg))
            return ""
        if name == "capture_stop":
            self.stop_capture()
            return ""
        if name == "unbind":
            rem.call(lambda: self.assign(str(arg), ""))
            return ""
        if name == "reset":
            rem.call(lambda: self.reset(str(arg)))
            return ""
        if name == "hide":
            self.stop_capture()
            if ui is not None:
                ui.hide()
            return ""
        if name in ("repair", "to_road", "check"):
            # игра делает быстрое сохранение и слушает автопилот только в фокусе — окно прячется
            if name == "check":
                app.check_lines = [f"проверяю… результат будет здесь ({key_label(app.cfg.keys.menu)} → Сервис)"]
                app.check_request = True
            else:
                actions.repair(app, to_road=name == "to_road")
            if ui is not None:
                ui.hide(focus_game=True)
            return ""
        if name == "logs":
            from .paths import LOGS
            LOGS.mkdir(parents=True, exist_ok=True)
            os.startfile(LOGS)
            return ""
        if name == "rebuild":
            self.map_text = "Собираю карту…"

            def work():
                try:
                    from .map.build import build
                    build(app.cfg.game_dir)
                    self.map_text = "Карта собрана — перезапусти программу."
                except Exception as exc:
                    self.map_text = f"Ошибка: {exc}"
            threading.Thread(target=work, daemon=True).start()
            return ""
        if name == "mirrors":
            if ui is not None:
                ui.hide()

            def go():
                from .mirrors import calibrate
                calibrate(rem.root, app, self.note, on_done=lambda: ui.open() if ui is not None else None)
            rem.root.after(400, go)
            return ""
        if name == "new_key":
            rem.call(rem.new_key)
            self.note("новая ссылка — открой её на телефоне заново")
            return ""
        if name == "exit":
            if ui is not None:
                ui.quit()
            rem.root.after(100, rem.root.quit)
            return ""
        return "нет такой команды"
