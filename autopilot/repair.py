"""Бесплатный ремонт тягача и прицепа прямо на месте — кнопкой из меню автопилота.

Своей команды «починить» в игре нет, поэтому так: быстрое сохранение → в файле сохранения весь
износ и поломки (тягач, прицеп, груз) = 0 → быстрая загрузка. Игра загружается на том же месте.
Сохранения должны писаться текстом (g_save_format 2 в config.cfg): игра читает это только при
запуске, поэтому ensure_text_saves() ставит его, пока игра закрыта (зовётся из сторожа мода).
Перед правкой сохранение копируется в data/save_backup.
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

DOCS = Path.home() / "Documents" / "Euro Truck Simulator 2"
CONFIG = DOCS / "config.cfg"
from .paths import DATA as _DATA
BACKUP = _DATA / "save_backup"
STEAM_USERDATA = Path(r"C:\Program Files (x86)\Steam\userdata")

_KEY = re.compile(r"^(\s*)([a-z_]*wear[a-z_]*|cargo_damage)(\[\d*\])?:\s*(\S+)\s*$")


def text_saves_on() -> bool:
    try:
        return re.search(r'^uset g_save_format "2"', CONFIG.read_text(encoding="utf-8", errors="replace"), re.M) is not None
    except OSError:
        return False


def ensure_text_saves() -> bool:
    """Игра закрыта — включить сохранения текстом. → True, если что-то поменяли."""
    try:
        txt = CONFIG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if re.search(r'^uset g_save_format "2"', txt, re.M):
        return False
    new, n = re.subn(r'^uset g_save_format "\d+"', 'uset g_save_format "2"', txt, flags=re.M)
    if not n:
        new = txt.rstrip("\n") + '\nuset g_save_format "2"\n'
    CONFIG.write_text(new, encoding="utf-8")
    return True


STEAM_MSG = ("профиль хранится в Steam Cloud — его сохранения во время игры не поправить (25.11: Steam отдаёт "
             "игре свою копию). Выключи у профиля «Steam Cloud» (Сменить профиль → настройки профиля), "
             "и ремонт заработает")


def _local_profile() -> bool:
    """Есть профиль не в Steam Cloud (папка profiles в Документах игры)."""
    d = DOCS / "profiles"
    return d.exists() and any(p.is_dir() for p in d.iterdir())


def _save_roots():
    roots = [DOCS / "profiles", DOCS / "steam_profiles"]
    if STEAM_USERDATA.exists():
        roots += list(STEAM_USERDATA.glob("*/227300/remote/profiles"))
    return [r for r in roots if r.exists()]


def _quicksaves() -> dict[Path, float]:
    out = {}
    for r in _save_roots():
        for f in r.glob("*/save/quicksave/game.sii"):
            try:
                out[f] = f.stat().st_mtime
            except OSError:
                pass
    return out


def zero_wear(text: str) -> tuple[str, int]:
    """Весь износ и повреждения в тексте сохранения = 0. Счётчики массивов («wheels_wear: 6»,
    за которыми идут wheels_wear[0]…) не трогаем. → (текст, сколько значений обнулено)."""
    lines = text.split("\n")
    n = 0
    for i, ln in enumerate(lines):
        m = _KEY.match(ln.rstrip("\r"))
        if not m:
            continue
        ind, key, idx, val = m.groups()
        if idx is None and i + 1 < len(lines) and lines[i + 1].lstrip().startswith(key + "["):
            continue                                   # это длина массива
        if val in ("0", "nil"):
            continue
        lines[i] = f"{ind}{key}{idx or ''}: 0" + ("\r" if ln.endswith("\r") else "")
        n += 1
    return "\n".join(lines), n


def repair(bridge, status=lambda m: None, timeout: float = 20.0, wear: bool = True, upright: bool | None = None,
           pose=None) -> str:
    """Починить всё. Зовётся из фонового потока меню. → итог для табло.
    pose(ts) → (x, y, z, курс) — куда поставить лежащую фуру (ближайшая дорога по пути); None — на месте."""
    if not _local_profile():
        return STEAM_MSG
    ts = bridge.read()
    if ts is None:
        return "игра не запущена"
    if ts.paused:
        # пауза — ждём, пока снимешь (Esc), и чиним сами: игра на паузе быстрые сохранения не берёт
        status("ремонт: сними игру с паузы (Esc) — сразу починю")
        end = time.time() + 120.0
        while ts is not None and ts.paused and time.time() < end:
            time.sleep(0.2)
            ts = bridge.read()
        if ts is None or ts.paused:
            return "ремонт отменён: игра так и стояла на паузе"
        time.sleep(0.5)
    if upright is None:
        upright = tilted(ts)
    where = None
    if upright and pose is not None:
        try:
            where = pose(ts)
        except Exception:
            where = None
    w0 = bridge.wear()
    if not upright and (not wear or max(w0.values()) < 0.05):
        return "чинить нечего — всё целое"
    before = _quicksaves()
    sent0 = bridge.tel.quicksave_sent
    status("ремонт: сохраняю…")
    bridge.quicksave()
    end = time.time() + timeout
    f = None
    while time.time() < end:
        time.sleep(0.3)
        now = _quicksaves()
        fresh = [p for p, t in now.items() if t > before.get(p, 0.0) + 0.01]
        if fresh:
            f = max(fresh, key=lambda p: now[p])
            # дописывается — ждём, пока размер перестанет меняться
            sz = -1
            for _ in range(20):
                time.sleep(0.25)
                s2 = f.stat().st_size
                if s2 == sz:
                    break
                sz = s2
            break
    if f is None:
        if bridge.tel.quicksave_sent == sent0:
            return "игра не приняла быстрое сохранение — вернись в окно игры и нажми ещё раз"
        return "быстрое сохранение не появилось"
    raw = f.read_bytes()
    BACKUP.mkdir(parents=True, exist_ok=True)
    shutil.copy2(f, BACKUP / f"quicksave_{time.strftime('%Y%m%d_%H%M%S')}.sii")
    for old in sorted(BACKUP.glob("quicksave_*.sii"))[:-5]:
        old.unlink(missing_ok=True)
    text = _decode(raw)
    if text is None:
        return "не смог прочитать сохранение"
    new, n = zero_wear(text) if wear else (text, 0)
    if upright:
        new, u = stand_up(new, where=where, near=(ts.x, ts.z))
        if not u:
            return "не нашёл в сохранении, где стоит фура"
    elif n == 0:
        return "в сохранении поломок не нашёл"
    if STEAM_USERDATA in f.parents:
        return STEAM_MSG                         # профиль в Steam Cloud: правку игра не увидит
    f.write_bytes(new.encode("utf-8"))           # игра читает и простой текст
    status("ремонт: загружаю…")
    time.sleep(0.5)
    bridge.quickload()
    done = (("фура на колёсах" + (" на дороге" if where else "")) if upright else "") + (", " if upright and wear else "") +            ("тягач, прицеп и груз починены" if wear else "")
    # проверка: после загрузки износ в телеметрии должен стать нулём, фура — стоять ровно.
    # Игра 1.62 по «быстрой загрузке» открывает список сохранений — тогда ждём, пока нажмёшь «Загрузить»
    end = time.time() + 180.0
    paused_since = None
    told = False
    while time.time() < end:
        time.sleep(0.3)
        t2 = bridge.read()
        if t2 is None or t2.paused:
            paused_since = paused_since or time.time()
            if not told and time.time() - paused_since > 2.0:
                status("нажми «Загрузить» — сверху быстрое сохранение, в нём фура уже " +
                       ("на колёсах" if upright else "целая"))
                told = True
            continue
        paused_since = None
        if (not wear or max(bridge.wear().values()) < 0.5) and (not upright or not tilted(t2)):
            return done
    if upright and (bridge.read() is None or tilted(bridge.read())):
        return "фура так и лежит: загрузи быстрое сохранение (Загрузить игру → сверху)"
    if not wear:
        return done
    w = bridge.wear()
    left = ", ".join(f"{k} {v:g}%" for k, v in w.items() if v >= 0.5)
    return f"загрузил, но поломки остались: {left}" if left else done


def tilted(ts, deg: float = 45.0) -> bool:
    """Фура лежит на боку / на крыше / стоит дыбом."""
    import math
    return abs(math.degrees(ts.roll)) > deg or abs(math.degrees(ts.pitch)) > deg


# где стоит фура: в 1.62 настоящее место — player_vehicles (stored_vehicle_placement и прицепы),
# truck_placement у player — старое (25.11: поправили только его — фура так и лежала)
_PLACE = re.compile(r"^(\s*(?:truck_placement|trailer_placement|stored_vehicle_placement|"
                    r"stored_trailer_placements\[\d+\]):\s*)\(([^)]*)\)\s*\(([^)]*)\)\s*$", re.M)


def _num(tok: str) -> float:
    import struct
    tok = tok.strip()
    if tok.startswith("&"):
        return struct.unpack(">f", bytes.fromhex(tok[1:]))[0]
    return float(tok)


CR = chr(13)
LF = chr(10)


def stand_up(text: str, lift: float = 1.0, where=None, near=None) -> tuple[str, int]:
    """Поставить тягач и прицеп на колёса: оставить только курс (поворот вокруг вертикали) и
    приподнять на lift м — игра опустит. where = (x, y, z, курс) — ещё и перенести тягач туда
    (на дорогу), прицепы — следом за ним по прямой на прежнем расстоянии. near = (x, z) тягача сейчас:
    трогаем только его (и его прицепы), другие свои фуры в гаражах — нет. → (текст, сколько мест)."""
    import math

    def parse(m):
        x, y, z = (_num(v) for v in m.group(2).split(","))
        w, rest = m.group(3).split(";")
        qw = _num(w)
        qx, qy, qz = (_num(v) for v in rest.split(","))
        return x, y, z, qw, qx, qy, qz

    def heading(qw, qx, qy, qz):
        # куда смотрит нос (локальная −z), повёрнутый кватернионом
        fx = -(2 * (qx * qz + qw * qy))
        fz = -(1 - 2 * (qx * qx + qy * qy))
        return math.atan2(-fx, -fz)

    def fmt(m, x, y, z, a):
        return (f"{m.group(1)}({x:.9g}, {y:.9g}, {z:.9g}) "
                f"({math.cos(a / 2):.7g}; 0, {math.sin(a / 2):.7g}, 0)" + (CR if m.group(0).endswith(CR) else ""))

    # где был тягач в каждой «семье» записей: прицепы ставим относительно него
    orig = {}
    for m in _PLACE.finditer(text):
        key = m.group(1).strip().rstrip(":").strip()
        x, y, z, *_ = parse(m)
        if (x, y, z) != (0.0, 0.0, 0.0) and key in ("truck_placement", "stored_vehicle_placement"):
            orig.setdefault(key, []).append((x, z))
    state = {"fam": None, "back": 0.0, "prev": None, "cur": True}

    def fix(m):
        x, y, z, qw, qx, qy, qz = parse(m)
        if x == 0 and y == 0 and z == 0:
            return m.group(0)                      # пустое место (нет машины)
        key = m.group(1).strip().rstrip(":").strip()
        truck = key in ("truck_placement", "stored_vehicle_placement")
        if truck:
            state["cur"] = near is None or math.hypot(x - near[0], z - near[1]) < 40.0
        if not state["cur"]:
            return m.group(0)                      # другая фура — не наша
        if where is None:
            return fmt(m, x, y + lift, z, heading(qw, qx, qy, qz))
        wx, wy, wz, wa = where
        fx, fz = -math.sin(wa), -math.cos(wa)
        if truck:
            state.update(fam=key, back=0.0, prev=(x, z))
            return fmt(m, wx, wy + lift, wz, wa)
        # прицеп: на прежнем расстоянии от тягача (или от прошлого прицепа), за ним по курсу
        if state["prev"] is None:
            return fmt(m, x, y + lift, z, heading(qw, qx, qy, qz))
        d = math.hypot(x - state["prev"][0], z - state["prev"][1])
        state["back"] += max(3.0, min(d, 20.0))
        state["prev"] = (x, z)
        b = state["back"]
        return fmt(m, wx - fx * b, wy + lift, wz - fz * b, wa)

    new, n = _PLACE.subn(fix, text)
    return new, n


# ключ шифрования сохранений ETS2/ATS (общеизвестный, из SII_Decrypt)
_SII_KEY = bytes([0x2a, 0x5f, 0xcb, 0x17, 0x91, 0xd2, 0x2f, 0xb6, 0x02, 0x45, 0xb3, 0xd8, 0x36, 0x9e, 0xd0, 0xb2,
                  0xc2, 0x73, 0x71, 0x56, 0x3f, 0xbf, 0x1f, 0x3c, 0x9e, 0xdf, 0x6b, 0x11, 0x82, 0x5a, 0x5d, 0x0a])


def _decode(raw: bytes) -> str | None:
    """Файл сохранения → текст. Простой текст как есть; «ScsC» — зашифрован и сжат (так пишет игра
    даже при g_save_format 2), внутри — текст (при формате 2) или двоичный (тогда None)."""
    if raw.startswith(b"SiiNunit"):
        return raw.decode("utf-8")
    if not raw.startswith(b"ScsC"):
        return None
    import zlib
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    iv = raw[36:52]
    d = Cipher(algorithms.AES(_SII_KEY), modes.CBC(iv)).decryptor()
    out = zlib.decompress(d.update(raw[56:]) + d.finalize())
    return out.decode("utf-8") if out.startswith(b"SiiNunit") else None


def _encode_like(text: str, orig: bytes) -> bytes | None:
    """Текст → «ScsC» ровно того же размера, что и файл, который записала игра. Сохранения профиля
    Steam игра читает через Steam, а тот помнит старую длину файла: длиннее — обрежется («Unexpected
    end of file», 25.11), короче — тоже плохо. Длину подгоняем строкой-комментарием из случайных
    букв перед последней «}»."""
    import os
    import random
    import struct
    import zlib
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    want = len(orig) - 56                      # длина шифра: сжатое + дополнение PKCS7 до 16
    lo, hi = want - 15, want - 1               # сжатое должно попасть сюда
    nl = CR + LF if CR + LF in text else LF
    cut = text.rstrip().rfind("}")
    head, tail = text[:cut], text[cut:]
    rnd = random.Random(1)
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    pool = "".join(rnd.choice(alphabet) for _ in range(400000))

    def build(n):
        # короткими строками: одна длинная строка-комментарий игре не по зубам («Unexpected end of file»)
        chunk = pool[:n]
        body = head + "".join(f"# {chunk[k:k + 60]}{nl}" for k in range(0, n, 60)) + tail
        return body, zlib.compress(body.encode("utf-8"), 9)
    body, z = build(0)
    if len(z) > hi:
        return None                            # сжатое уже длиннее — не подогнать
    a, b = 0, len(pool)
    for _ in range(40):                        # длина сжатого растёт с n почти монотонно
        n = (a + b) // 2
        body, z = build(n)
        if lo <= len(z) <= hi:
            break
        if len(z) < lo:
            a = n + 1
        else:
            b = n - 1
    else:
        for n in range(max(0, a - 200), a + 200):
            body, z = build(n)
            if lo <= len(z) <= hi:
                break
        else:
            return None
    pad = 16 - len(z) % 16
    iv = os.urandom(16)
    e = Cipher(algorithms.AES(_SII_KEY), modes.CBC(iv)).encryptor()
    ct = e.update(z + bytes([pad]) * pad) + e.finalize()
    out = b"ScsC" + orig[4:36] + iv + struct.pack("<I", len(body.encode("utf-8"))) + ct
    return out if len(out) == len(orig) else None
