"""Дворы компаний (складов): где тягач появляется, куда ставить прицеп, где выезд на дорогу.

Внутри двора дорожек нет (у префабов складов ноль nav curves) — есть только:
  * точки (spawn points .ppd): тип 13 — место тягача компании, 1/25 — прицепы,
    2/19/20 — места сдачи (лёгкое / среднее / трудное);
  * узлы префаба — ворота, через них двор стыкуется с дорогой;
  * контуры с карты (map points): здания и площадки, рисуются в навигаторе;
  * препятствия ("obst") — геометрия коллизии самого префаба и моделей карты внутри двора
    (контейнеры, ящики, ограждения…), см. collision.py.

Собирается из файлов игры: python -m autopilot.map.yards [--out файл] [путь к игре] → data/yards.pkl
"""

from __future__ import annotations

import math
import pickle
import struct
import sys
from pathlib import Path

import re
import time

import numpy as np

from ..scs.ppd import _HDR, _quat_forward, parse_ppd
from ..scs.sector import parse_sector_models, token_str
from . import collision as C
from .build import DEFAULT_GAME, Builder, _read_text, _strip_comments, quat_forward

SP_COMPANY = 13
SP_TRAILER = (1, 25)
SP_UNLOAD = {2: "лёгкое", 19: "среднее", 20: "трудное"}


def yards_path() -> Path:
    from ..paths import DATA
    return DATA / "yards.pkl"


def _spawns(data: bytes, h):
    n, off = h[5], h[16]
    if not n:
        return []
    size = (h[17] - off) // n
    out = []
    for i in range(n):
        px, py, pz, w, x, y, z = struct.unpack_from("<3f4f", data, off + i * size)
        typ = struct.unpack_from("<I", data, off + i * size + 28)[0]
        out.append((typ, px, py, pz, _quat_forward(w, x, y, z)))
    return out


def _floor_plane(pts):
    """Пол двора в координатах префаба: плоскость y = a·x + b·z + c по точкам (x, y, z)."""
    P = np.asarray(pts, dtype=float)
    if len(P) >= 3:
        A = np.c_[P[:, 0], P[:, 2], np.ones(len(P))]
        sol, *_ = np.linalg.lstsq(A, P[:, 1], rcond=None)
        a, b, c = sol
        if math.hypot(a, b) < 0.08 and np.abs(A @ sol - P[:, 1]).max() < 1.5:   # уклон до 8%
            return a, b, c
    return 0.0, 0.0, float(np.median(P[:, 1])) if len(P) else 0.0


def load_model_descs(fs) -> tuple[dict, dict]:
    """token → путь .pmd: модели карты (model_def) и префабы (prefab_model.model_desc)."""
    models, prefabs = {}, {}
    _, files = fs.listdir("def/world")
    for f in files:
        if f.startswith("model"):
            t = _strip_comments(_read_text(fs, f"def/world/{f}"))
            for m in re.finditer(r"model_def\s*:\s*model\.(\w+)\s*\{([^{}]*)\}", t, re.S):
                d = re.search(r'model_desc\s*:\s*"([^"]+)"', m.group(2))
                if d:
                    models[m.group(1)] = d.group(1).lstrip("/")
        elif f.startswith("prefab.") or f == "prefab.sii":
            t = _strip_comments(_read_text(fs, f"def/world/{f}"))
            for m in re.finditer(r"prefab_model\s*:\s*prefab\.(\w+)\s*\{([^}]*)\}", t, re.S):
                d = re.search(r'model_desc\s*:\s*"([^"]+)"', m.group(2))
                if d:
                    prefabs[m.group(1)] = d.group(1).lstrip("/")
    return models, prefabs


def _walk(fs, p: str) -> list:
    try:
        ds, files = fs.listdir(p)
    except Exception:
        return []
    out = [f"{p}/{f}" for f in files]
    for d in ds:
        out += _walk(fs, f"{p}/{d}")
    return out


def load_hookups(fs) -> dict:
    """Хукапы с моделью (unit/hookup/**): имя → (путь .pmd, путь .pmc или None).
    Префабы ставят по локаторам контейнеры, будки и пр. (lod_model.*) — это отдельные модели
    со своей коллизией, в коллизии самого префаба их нет."""
    out = {}
    for f in _walk(fs, "unit/hookup"):
        if not f.endswith((".sii", ".sui")):
            continue
        try:
            t = _strip_comments(_read_text(fs, f))
        except Exception:
            continue
        for m in re.finditer(r"(\w+)\s*:\s*([\w.]+)\s*\{([^{}]*)\}", t, re.S):
            body = m.group(3)
            mod = re.search(r'model(?:\[\])?\s*:\s*"([^"]+)"', body)
            col = re.search(r'coll\s*:\s*"([^"]+)"', body)
            # только статичные модели: шлагбаумы/ворота (animated_gate, tollgate) открываются сами
            if (mod or col) and m.group(1) == "lod_model_hookup":
                out[m.group(2)] = (mod.group(1).lstrip("/") if mod else None,
                                   col.group(1).lstrip("/") if col else None)
    return out


def _hookup_tris(fs, cache, hookups, name):
    """Коллизия модели хукапа в её координатах (N, 3, 3) или None."""
    key = ("hookup", name)
    if key not in cache:
        tris = None
        mod, col = hookups.get(name, (None, None))
        if col:
            try:
                tris = C.pmc_tris(fs.read(col))
            except Exception:
                tris = None
        if (tris is None or not len(tris)) and mod and mod.endswith(".pmd"):
            tris = _pmg(fs, cache, mod)
        cache[key] = tris if tris is not None and len(tris) else None
    return cache[key]


def _locator_tris(fs, cache, hookups, pmd_path):
    """Коллизия моделей, которые префаб ставит по своим локаторам, в координатах префаба."""
    key = ("loc", pmd_path)
    if key not in cache:
        out = []
        if pmd_path and pmd_path.endswith(".pmd"):
            try:
                locs = C.locators(fs.read(pmd_path[:-4] + ".pmg"))
            except Exception:
                locs = []
            for name, pos, sc, q in locs:
                if "parked" in name:          # машины/прицепы — отдельно (parked_boxes)
                    continue
                t = _hookup_tris(fs, cache, hookups, name.split("#")[0])
                if t is None:
                    continue
                R = C.quat_matrix(q)
                out.append((t.reshape(-1, 3) * sc) @ R.T + pos)
        cache[key] = (np.concatenate(out).reshape(-1, 3, 3) if out else None)
    return cache[key]


def _outer_of(polys, spawns):
    """Площадка двора (как yard.area_colors): самый большой контур цвета 0–3 с точками двора внутри."""
    pts = [(sp[1], sp[2]) for sp in spawns]
    best = None
    for fl, r in polys:
        p = np.asarray(r, dtype=float)
        if len(p) < 3 or ((fl >> 16) & 0xF) >= 4:
            continue
        inside = sum(C.poly_contains(p, x, z) for x, z in pts) if pts else 0
        if pts and inside < 0.6 * len(pts):
            continue
        a = abs(float(np.dot(p[:, 0], np.roll(p[:, 1], -1)) - np.dot(p[:, 1], np.roll(p[:, 0], -1)))) / 2
        if best is None or a > best[0]:
            best = (a, p)
    return None if best is None else best[1]


def _pmg(fs, cache, pmd_path):
    if pmd_path not in cache:
        tris = None
        if pmd_path and pmd_path.endswith(".pmd"):
            try:
                tris = C.coll_tris(fs.read(pmd_path[:-4] + ".pmg"))
            except Exception:
                tris = None
        cache[pmd_path] = tris
    return cache[pmd_path]


def _parked(fs, cache, pmd_path):
    key = ("parked", pmd_path)
    if key not in cache:
        boxes = np.zeros((0, 2, 3, 2))
        if pmd_path and pmd_path.endswith(".pmd"):
            try:
                boxes = C.parked_boxes(fs.read(pmd_path[:-4] + ".pmg"))
            except Exception:
                pass
        cache[key] = boxes
    return cache[key]


def _map_polys(data: bytes, h):
    """Замкнутые контуры из map points: [(флаги, [(x, z), ...])]."""
    n, off = h[8], h[20]
    if not n:
        return []
    size = (h[21] - off) // n
    pts = []
    for i in range(n):
        vf, nf = struct.unpack_from("<II", data, off + i * size)
        x, _y, z = struct.unpack_from("<3f", data, off + i * size + 8)
        nb = struct.unpack_from("<6i", data, off + i * size + 20)
        cnt = struct.unpack_from("<I", data, off + i * size + 44)[0]
        pts.append((vf, nf, x, z, [k for k in nb[:cnt] if k >= 0]))
    polys, seen = [], set()
    for i, p in enumerate(pts):
        if i in seen or p[1] != 0 or len(p[4]) != 2:     # nav flags != 0 — точки навигатора, не контуры
            continue
        ring, j, prev = [], i, -1
        while j not in seen:
            seen.add(j)
            ring.append((pts[j][2], pts[j][3]))
            nxt = [k for k in pts[j][4] if k != prev and k < len(pts)]
            if not nxt:
                break
            prev, j = j, nxt[0]
        if len(ring) >= 3:
            polys.append((p[0], ring))
    return polys


def build(game_dir: str = DEFAULT_GAME, out: Path | None = None) -> Path:
    t0 = time.time()
    b = Builder(game_dir)
    b.load_sectors()
    model_desc, prefab_model = load_model_descs(b.fs)
    hookups = load_hookups(b.fs)
    n_loc_yards = 0
    pfs = {p.uid: p for p in b.prefabs}
    cache = {}
    pmg_cache = {}
    yards = []
    for c in b.companies:
        pf = pfs.get(c.prefab)
        if pf is None or not pf.nodes:
            continue
        tok = token_str(pf.model)
        if tok not in cache:
            path = b.prefab_paths.get(tok)
            data = b.fs.read(path) if path else None
            try:
                cache[tok] = (parse_ppd(data), _HDR.unpack_from(data, 0), data) if data else None
            except ValueError:
                cache[tok] = None
        if cache[tok] is None:
            continue
        ppd, h, data = cache[tok]
        if pf.origin >= len(ppd.nodes) or len(ppd.nodes) != len(pf.nodes):
            continue
        o = ppd.nodes[pf.origin]
        n0 = b.nodes.get(pf.nodes[0])
        if n0 is None:
            continue
        f0 = quat_forward(n0.rot)
        delta = math.atan2(f0[1], f0[0]) - math.atan2(o.dz, o.dx)
        cs, sn = math.cos(delta), math.sin(delta)

        def tp(x, z):
            lx, lz = x - o.x, z - o.z
            return n0.x + lx * cs - lz * sn, n0.z + lx * sn + lz * cs

        def td(dx, dz):
            return dx * cs - dz * sn, dx * sn + dz * cs

        n_nodes = len(pf.nodes)
        gates = []
        for i, pn in enumerate(ppd.nodes):
            uid = pf.nodes[(i - pf.origin) % n_nodes]
            wx, wz = tp(pn.x, pn.z)
            # направление узла ppd смотрит ВНУТРЬ префаба (вход); наружу — обратное
            dx, dz = td(pn.dx, pn.dz)
            gates.append((uid, wx, wz, -dx, -dz))
        spawns = []
        floor_pts = [(pn.x, pn.y, pn.z) for pn in ppd.nodes]
        for typ, px, py, pz, (fx, fz) in _spawns(data, h):
            wx, wz = tp(px, pz)
            spawns.append((typ, wx, wz, *td(fx, fz)))
            floor_pts.append((px, py, pz))
        polys = [(fl, [tp(x, z) for x, z in ring]) for fl, ring in _map_polys(data, h)]
        # коллизия самого префаба (контейнеры, будки, заборы, нарисованные в модели склада)
        tris = _pmg(b.fs, pmg_cache, prefab_model.get(tok))
        # + модели по локаторам префаба (контейнеры lod_model.cont_st и т.п., коллизия в .pmc)
        lt = _locator_tris(b.fs, pmg_cache, hookups, prefab_model.get(tok))
        if lt is not None and len(lt):
            n_loc_yards += 1
            tris = lt if tris is None or not len(tris) else np.concatenate([tris, lt])
        top = []
        boxes = _parked(b.fs, pmg_cache, prefab_model.get(tok))
        if len(boxes):
            lx, lz = boxes[..., 0] - o.x, boxes[..., 1] - o.z
            top.append(np.stack([n0.x + lx * cs - lz * sn, n0.z + lx * sn + lz * cs], -1).reshape(-1, 3, 2))
        if tris is not None and len(tris):
            a, bb, cc = _floor_plane(floor_pts)
            t = tris.copy()
            t[:, :, 1] -= a * t[:, :, 0] + bb * t[:, :, 2] + cc
            t = C.band(t)
            if len(t):
                lx, lz = t[:, :, 0] - o.x, t[:, :, 2] - o.z
                top.append(np.stack([n0.x + lx * cs - lz * sn, n0.z + lx * sn + lz * cs], -1))
        yards.append({
            "uid": pf.uid, "city": token_str(c.city), "company": token_str(c.name), "model": tok,
            "gates": gates, "spawns": spawns, "polys": polys, "y": n0.y - o.y,
            "_top": top, "_outer": _outer_of(polys, spawns),
        })
    print(f"[yards] хукапов с моделью {len(hookups)}, дворов с моделями по локаторам {n_loc_yards}")
    print(f"[yards] дворов {len(yards)}, коллизия префабов: {sum(1 for y in yards if y['_top'])} "
          f"({time.time() - t0:.0f} с)")

    # модели карты (.aux) внутри площадок дворов
    grid = {}
    G = 256.0
    for k, y in enumerate(yards):
        p = y["_outer"]
        if p is None:
            continue
        lo, hi = p.min(0) - 3.0, p.max(0) + 3.0
        y["_box"] = (lo, hi)
        for gx in range(int(lo[0] // G), int(hi[0] // G) + 1):
            for gz in range(int(lo[1] // G), int(hi[1] // G) + 1):
                grid.setdefault((gx, gz), []).append(k)
    n_models = 0
    _, files = b.fs.listdir("map/europe")
    for f in sorted(x for x in files if x.endswith(".aux")):
        try:
            items = parse_sector_models(b.fs.read(f"map/europe/{f}"))
        except ValueError as exc:
            print(f"[yards] {f}: {exc}")
            continue
        for m in items:
            n = m.node
            if n is None:
                continue
            ks = grid.get((int(n.x // G), int(n.z // G)))
            if not ks:
                continue
            hit = []
            for k in ks:
                (lo, hi), p = yards[k]["_box"], yards[k]["_outer"]
                if lo[0] <= n.x <= hi[0] and lo[1] <= n.z <= hi[1] and (
                        C.poly_contains(p, n.x, n.z) or C.poly_dist(p, n.x, n.z) < 3.0):
                    hit.append(k)
            if not hit:
                continue
            tris = _pmg(b.fs, pmg_cache, model_desc.get(token_str(m.model)))
            if tris is None or not len(tris):
                continue
            Rm = C.quat_matrix(n.rot)
            v = tris.reshape(-1, 3) * np.asarray(m.scale, dtype=float)
            v = v @ Rm.T
            t = v.reshape(-1, 3, 3)
            t = C.band(t)                      # высота над узлом модели (стоит на земле)
            if not len(t):
                continue
            xz = np.stack([t[:, :, 0] + n.x, t[:, :, 2] + n.z], -1)
            for k in hit:
                yards[k]["_top"].append(xz)
            n_models += 1
    cnt = []
    for y in yards:
        y["obst"] = C.outlines(y.pop("_top"))
        y.pop("_outer", None)
        y.pop("_box", None)
        cnt.append(len(y["obst"]))
    print(f"[yards] моделей карты внутри дворов: {n_models}; препятствий на двор: "
          f"в среднем {np.mean(cnt):.1f}, медиана {np.median(cnt):.0f}, без препятствий {cnt.count(0)}")
    out = out or yards_path()
    with open(out, "wb") as f:
        pickle.dump(yards, f, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"[yards] дворов {len(yards)} → {out} ({time.time() - t0:.0f} с)")
    return out


def load() -> list:
    try:
        with open(yards_path(), "rb") as f:
            return pickle.load(f)
    except OSError:
        return []


def nearest(yards: list, x: float, z: float, radius: float = 250.0):
    best, bd = None, radius
    for y in yards:
        for _t, sx, sz, _fx, _fz in y["spawns"] or [(0, *y["gates"][0][1:3], 0, 0)]:
            d = math.hypot(sx - x, sz - z)
            if d < bd:
                best, bd = y, d
    return best


if __name__ == "__main__":
    args = sys.argv[1:]
    out_ = None
    if "--out" in args:
        i = args.index("--out")
        out_ = Path(args[i + 1])
        del args[i:i + 2]
    build(args[0] if args else DEFAULT_GAME, out_)
