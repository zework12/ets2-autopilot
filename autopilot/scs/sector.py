"""Разбор секторов карты (.base, формат 907, ETS2 1.62).

Из секторов нужны только дороги, префабы (перекрёстки, развязки, заправки…) и узлы.
Остальные элементы читаются лишь для того, чтобы правильно их пропустить:
у элементов нет поля длины, поэтому раскладка каждого типа должна быть точной.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

_u8 = struct.Struct("<B").unpack_from
_u16 = struct.Struct("<H").unpack_from
_i32 = struct.Struct("<i").unpack_from
_u32 = struct.Struct("<I").unpack_from
_u64 = struct.Struct("<Q").unpack_from
_f32 = struct.Struct("<f").unpack_from
_f3 = struct.Struct("<3f").unpack_from
_node = struct.Struct("<Q3i4fQQI")

TOKEN_CHARS = "\x000123456789abcdefghijklmnopqrstuvwxyz_"


def token_str(n: int) -> str:
    out = []
    while True:
        out.append(TOKEN_CHARS[n % 38])
        n //= 38
        if n == 0:
            break
    return "".join(out).replace("\x00", "")


def token_int(s: str) -> int:
    n = 0
    for ch in reversed(s):
        n = n * 38 + TOKEN_CHARS.index(ch)
    return n


class R:
    __slots__ = ("b", "p")

    def __init__(self, b: bytes, p: int = 0):
        self.b = b
        self.p = p

    def u8(self):
        v = _u8(self.b, self.p)[0]; self.p += 1; return v

    def i8(self):
        v = self.b[self.p]; self.p += 1; return v - 256 if v > 127 else v

    def u16(self):
        v = _u16(self.b, self.p)[0]; self.p += 2; return v

    def i32(self):
        v = _i32(self.b, self.p)[0]; self.p += 4; return v

    def u32(self):
        v = _u32(self.b, self.p)[0]; self.p += 4; return v

    def u64(self):
        v = _u64(self.b, self.p)[0]; self.p += 8; return v

    def f32(self):
        v = _f32(self.b, self.p)[0]; self.p += 4; return v

    def f3(self):
        v = _f3(self.b, self.p); self.p += 12; return v

    def skip(self, n: int):
        self.p += n

    def u64s(self):
        n = self.u32()
        v = struct.unpack_from(f"<{n}Q", self.b, self.p)
        self.p += 8 * n
        return list(v)

    def skip_arr(self, elem_size: int, count_size: int = 4):
        n = self.u32() if count_size == 4 else (self.u16() if count_size == 2 else self.u8())
        self.p += n * elem_size
        return n

    def string(self):
        n = self.u64()
        s = self.b[self.p:self.p + n].decode("utf-8", "replace")
        self.p += n
        return s


# ---------------------------------------------------------------- типы элементов
TERRAIN, BUILDING, ROAD, PREFAB, MODEL, COMPANY, SERVICE, CUTPLANE, MOVER = 1, 2, 3, 4, 5, 6, 7, 8, 9
NOWEATHER, CITY, HINGE, MAPOVERLAY, FERRY, SOUND, GARAGE, CAMERAPOINT = 11, 12, 13, 18, 19, 21, 22, 23
TRIGGER, FUELPUMP, SIGN, BUSSTOP, TRAFFICRULE, BEZIER, COMPOUND, TRAJECTORY = 34, 35, 36, 37, 38, 39, 40, 41
MAPAREA, FARMODEL, CURVE, CAMERAPATH, CUTSCENE, HOOKUP, VISAREA, GATE = 42, 43, 44, 45, 46, 47, 48, 49


@dataclass(slots=True)
class Node:
    uid: int
    x: float
    y: float          # высота
    z: float
    rot: tuple        # кватернион (w, x, y, z)
    backward: int     # uid элемента «позади» узла
    forward: int      # uid элемента «впереди» узла
    flags: int


@dataclass(slots=True)
class Road:
    uid: int
    flags: int
    look: int         # токен road_look
    start: int
    end: int
    length: float
    dlc_guard: int


@dataclass(slots=True)
class Prefab:
    uid: int
    flags: int
    model: int        # токен префаба
    variant: int
    nodes: list
    connected: list
    origin: int
    semaphore_profile: int


@dataclass(slots=True)
class Ferry:
    uid: int
    port: int
    prefab: int
    node: int
    train: bool


@dataclass(slots=True)
class Company:
    uid: int
    city: int         # токен города
    name: int         # токен компании
    prefab: int
    node: int


@dataclass
class SectorData:
    roads: list = field(default_factory=list)
    prefabs: list = field(default_factory=list)
    ferries: list = field(default_factory=list)
    companies: list = field(default_factory=list)
    nodes: list = field(default_factory=list)


def _quad_info(r: R):
    r.skip_arr(10, 2)          # materials: token + rot
    r.skip_arr(4, 2)           # colors
    r.skip(4)                  # sizeX, sizeY
    r.skip_arr(4)              # storage
    r.skip_arr(16)             # offsets: x, y, normal
    r.skip_arr(16)             # normals


def _veg_spheres(r: R):
    r.skip_arr(20)


def _skip_terrain(r: R):
    r.skip(8 + 8 + 12 + 12 + 4 + 4 + 4)
    r.skip(3 * 10)                                      # railings
    for _ in range(2):                                   # terrains
        r.skip(2 + 8 + 4 + 8 + 4)
        r.skip(3 * (8 + 2 + 1 + 1 + 2 + 2))
        r.skip(4)
    _veg_spheres(r)
    _quad_info(r)
    _quad_info(r)
    r.skip(4 * 8)


def _skip_building(r: R):
    r.skip(8 + 8 + 8 + 8 + 4 + 4 + 4)
    r.skip_arr(4)


def _read_road(r: R, uid: int, flags: int) -> Road:
    r.skip(1)
    dlc = r.u8()
    r.skip(2)
    look = r.u64()
    r.skip(8 * 2 + 8 * 2 + 8 * 4)                       # lanes/template variants, edges
    r.skip(8 + 4 + 8 + 4)                               # profiles
    r.skip(8 * 2 + 8)                                   # template looks, material
    r.skip(3 * (8 + 2 + 8 + 2))                         # railings
    r.skip(4 + 4)                                       # road heights
    start = r.u64()
    end = r.u64()
    length = r.f32()
    return Road(uid, flags, look, start, end, length, dlc)


def _read_prefab(r: R, uid: int, flags: int) -> Prefab:
    model = r.u64()
    variant = r.u64()
    r.skip_arr(8)                                       # parts
    nodes = r.u64s()
    connected = r.u64s()
    r.skip(8)                                           # ferry link
    origin = r.u16()
    r.skip(len(nodes) * 12)                             # terrain infos
    sem = r.u64()
    return Prefab(uid, flags, model, variant, nodes, connected, origin, sem)


def _skip_trigger(r: R):
    r.skip_arr(8)
    nodes = r.u32()
    r.skip(8 * nodes)
    for _ in range(r.u32()):
        r.skip(8)
        has = r.i32()
        r.skip(4 * max(has, 0))
        if has >= 0:
            for _ in range(r.u32()):
                r.string()
            r.skip_arr(8)
            r.skip(8)
    if nodes == 1:
        r.skip(4)


def _skip_sign(r: R):
    r.skip(8 + 8 + 8 + 8)
    r.skip_arr(24, 1)
    tmpl = r.string()
    if tmpl:
        for _ in range(r.u32()):
            r.skip(8)
            fl = r.u8()
            if fl & 1:
                r.skip(2)
            if fl & 2:
                r.skip(8)
        for _ in range(r.u32()):
            r.skip(4 + 8)
            for _ in range(r.u32()):
                t = r.u16()
                r.skip(4)
                if t == 5:
                    r.string()
                elif t in (1,):
                    r.skip(1)
                elif t in (2, 3, 4):
                    r.skip(4)
                elif t == 6:
                    r.skip(8)
                else:
                    raise ValueError(f"знак: неизвестный тип атрибута {t}")


def _skip_curve(r: R):
    r.skip(8 + 8 + 16 + 4)
    mask = r.u32()
    for _ in range(bin(mask).count("1")):
        r.skip(8 + 4 + 4 + 4 + 4 + 4 + 8 + 4 + 4 + 8 + 8 + 8 + 8)
        r.skip_arr(4)
        r.skip(4 * 5)


def _skip_simple(r: R, t: int):
    """Пропустить тело элемента типа t (заголовок уже прочитан)."""
    if t == TERRAIN:
        _skip_terrain(r)
    elif t == BUILDING:
        _skip_building(r)
    elif t == MODEL:
        r.skip(8 * 3); r.skip_arr(8); r.skip(8 + 12 + 8 + 4 + 4)
    elif t == COMPANY:
        r.skip(8 + 8 + 8 + 8); r.skip_arr(12)
    elif t == SERVICE:
        r.skip(16); r.skip_arr(8)
    elif t == CUTPLANE:
        r.skip_arr(8)
    elif t == MOVER:
        r.skip_arr(8); r.skip(8 * 3 + 4 * 3 + 4); r.skip_arr(4); r.skip_arr(8)
    elif t == NOWEATHER:
        r.skip(4 + 4 + 4 + 16 + 8)
    elif t == CITY:
        r.skip(8 + 4 + 4 + 8)
    elif t == HINGE:
        r.skip(8 + 8 + 8 + 4 + 4)
    elif t == MAPOVERLAY:
        r.skip(16)
    elif t == GARAGE:
        r.skip(8 + 4 + 8 + 8); r.skip_arr(8)
    elif t == CAMERAPOINT:
        r.skip_arr(8); r.skip(8)
    elif t == TRIGGER:
        _skip_trigger(r)
    elif t == FUELPUMP:
        r.skip(16); r.skip_arr(8)
    elif t == SIGN:
        _skip_sign(r)
    elif t == BUSSTOP:
        r.skip(24)
    elif t == TRAFFICRULE:
        r.skip_arr(8); r.skip_arr(8); r.skip(8 + 4)
    elif t == BEZIER:
        r.skip(16 * 12 + 2 + 2 + 8 + 4); r.skip(3 * 11); _veg_spheres(r); _quad_info(r)
    elif t == TRAJECTORY:
        r.skip_arr(8); r.skip(8); r.skip_arr(4 + 8 + 4 + 12); r.skip_arr(16); r.skip_arr(8)
    elif t == MAPAREA:
        r.skip_arr(8); r.skip(4)
    elif t == FARMODEL:
        r.skip(8); r.skip_arr(20); r.skip_arr(8); r.skip_arr(8)
    elif t == CURVE:
        _skip_curve(r)
    elif t == CAMERAPATH:
        r.skip_arr(8); r.skip_arr(8); r.skip_arr(8); r.skip_arr(8); r.skip_arr(4 + 4 + 4 + 4 + 12 + 12); r.skip(4)
    elif t == CUTSCENE:
        r.skip_arr(8); r.skip(8)
        for _ in range(r.u32()):
            r.skip_arr(4)
            for _ in range(r.u32()):
                r.string()
            r.skip_arr(8)
            r.skip(8)
    elif t == HOOKUP:
        r.string(); r.skip(8)
    elif t == VISAREA:
        r.skip(8 + 4 + 4); r.skip_arr(8)
    elif t == GATE:
        r.skip(8); r.skip_arr(8)
        for _ in range(2):
            r.string(); r.skip(4)
    else:
        raise ValueError(f"неизвестный тип элемента {t} на смещении {r.p}")


def _read_nodes(r: R) -> list[Node]:
    n = r.u32()
    out = []
    for _ in range(n):
        uid, px, py, pz, qw, qx, qy, qz, back, fwd, fl = _node.unpack_from(r.b, r.p)
        r.p += _node.size
        out.append(Node(uid, px / 256.0, py / 256.0, pz / 256.0, (qw, qx, qy, qz), back, fwd, fl))
    return out


@dataclass(slots=True)
class ModelItem:
    uid: int
    flags: int
    model: int        # токен model_def
    look: int
    node: Node | None
    scale: tuple


def _read_model(r: R):
    model = r.u64()
    r.skip(8)                                           # variant
    look = r.u64()
    r.skip_arr(8)                                       # additional parts
    node = r.u64()
    scale = r.f3()
    r.skip(8 + 4 + 4)                                   # terrain material, color, rotation
    return model, look, node, scale


def parse_sector_models(data: bytes) -> list[ModelItem]:
    """Отдельные модели карты (контейнеры, ящики, ограждения…) из сектора — они лежат в .aux,
    в том числе внутри составных элементов (compound) со своими узлами."""
    r = R(data)
    version = r.u32()
    if version != 907:
        raise ValueError(f"формат сектора {version}, ожидался 907")
    r.skip(8 + 4)
    raw = []            # (uid, flags, model, look, node_uid, scale, словарь узлов compound | None)
    for _ in range(r.u32()):
        t = r.u32()
        uid = r.u64()
        r.skip(12 * 3 + 4)
        flags = r.u32()
        r.skip(1)
        if t == MODEL:
            raw.append((uid, flags, *_read_model(r), None))
        elif t == ROAD:
            _read_road(r, uid, flags)
        elif t == PREFAB:
            _read_prefab(r, uid, flags)
        elif t == FERRY:
            r.skip(8 * 3 + 12)
        elif t == COMPOUND:
            r.skip(8)
            ch = []
            for _ in range(r.u32()):
                ct = r.u32()
                cu = r.u64()
                r.skip(12 * 3 + 4)
                cf = r.u32()
                r.skip(1)
                if ct == MODEL:
                    ch.append((cu, cf, *_read_model(r)))
                else:
                    _skip_simple(r, ct)
            cn = {n.uid: n for n in _read_nodes(r)}
            raw += [(*c, cn) for c in ch]
        else:
            _skip_simple(r, t)
    nodes = {n.uid: n for n in _read_nodes(r)}
    out = []
    for uid, flags, model, look, nu, scale, cn in raw:
        n = (cn.get(nu) if cn else None) or nodes.get(nu)
        out.append(ModelItem(uid, flags, model, look, n, scale))
    return out


def parse_sector(data: bytes) -> SectorData:
    r = R(data)
    version = r.u32()
    if version != 907:
        raise ValueError(f"формат сектора {version}, ожидался 907")
    r.skip(8 + 4)
    out = SectorData()
    for _ in range(r.u32()):
        t = r.u32()
        uid = r.u64()
        r.skip(12 * 3 + 4)
        flags = r.u32()
        r.skip(1)
        if t == ROAD:
            out.roads.append(_read_road(r, uid, flags))
        elif t == PREFAB:
            out.prefabs.append(_read_prefab(r, uid, flags))
        elif t == FERRY:
            port = r.u64(); prefab = r.u64(); node = r.u64(); r.skip(12)
            out.ferries.append(Ferry(uid, port, prefab, node, bool(flags & 1)))
        elif t == COMPANY:
            city = r.u64(); prefab = r.u64(); name = r.u64(); node = r.u64(); r.skip_arr(12)
            out.companies.append(Company(uid, city, name, prefab, node))
        elif t == COMPOUND:
            r.skip(8)
            for _ in range(r.u32()):
                ct = r.u32()
                r.skip(8 + 12 * 3 + 4 + 4 + 1)
                _skip_simple(r, ct)
            _read_nodes(r)   # узлы моделей внутри составного элемента дорогам не нужны
        else:
            _skip_simple(r, t)
    out.nodes = _read_nodes(r)
    r.skip_arr(8)
    if r.p != len(data):
        raise ValueError(f"сектор разобран не полностью: {r.p} из {len(data)} байт")
    return out
