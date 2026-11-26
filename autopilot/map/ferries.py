"""Паромы и поезд под Ла-Маншем: где причалы и какие между ними рейсы.

Причалы — элементы карты «ferry» (токен порта, префаб причала, узел въезда), рейсы —
def/ferry/connection/*.sii (conn.<откуда>.<куда>, время в пути в минутах).
Сборка: python -m autopilot.map.ferries  →  data/ferries.json
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from ..scs.hashfs import GameFs
from ..scs.sector import parse_sector, token_str
from .build import DEFAULT_GAME, _read_text

from ..paths import DATA as _DATA
FERRY_PATH = _DATA / "ferries.json"


def build(game_dir: str = DEFAULT_GAME) -> Path:
    t0 = time.time()
    fs = GameFs(game_dir)
    ports = []
    _, files = fs.listdir("map/europe")
    for f in sorted(f for f in files if f.endswith(".base")):
        s = parse_sector(fs.read(f"map/europe/{f}"))
        if not s.ferries:
            continue
        nodes = {n.uid: n for n in s.nodes}
        for fe in s.ferries:
            nd = nodes.get(fe.node)
            ports.append({"port": token_str(fe.port), "prefab": int(fe.prefab), "node": int(fe.node),
                          "x": None if nd is None else nd.x, "z": None if nd is None else nd.z,
                          "train": fe.train})
    # узлы, которых не оказалось в том же секторе, — ищем по всем
    missing = {p["node"] for p in ports if p["x"] is None}
    if missing:
        for f in sorted(f for f in files if f.endswith(".base")):
            for n in parse_sector(fs.read(f"map/europe/{f}")).nodes:
                if n.uid in missing:
                    for p in ports:
                        if p["node"] == n.uid:
                            p["x"], p["z"] = n.x, n.z
    conns = []
    _, cf = fs.listdir("def/ferry/connection")
    for f in cf:
        txt = _read_text(fs, f"def/ferry/connection/{f}")
        m = re.search(r"ferry_connection\s*:\s*conn\.(\w+)\.(\w+)", txt)
        if not m:
            continue
        tm = re.search(r"\btime:\s*(\d+)", txt)
        conns.append({"from": m.group(1), "to": m.group(2), "time": int(tm.group(1)) if tm else 120})
    FERRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    FERRY_PATH.write_text(json.dumps({"ports": ports, "conns": conns}, ensure_ascii=False, indent=1),
                          encoding="utf-8")
    print(f"[ferry] причалов {len(ports)}, рейсов {len(conns)} ({time.time() - t0:.0f} с) → {FERRY_PATH}")
    # острова дорог: чтобы сразу знать, что по дорогам не доехать (иначе поиск пути ~минута впустую)
    import numpy as np
    from .lanemap import LaneMap
    t1 = time.time()
    lab = LaneMap().build_islands()
    np.save(FERRY_PATH.parent / "islands.npy", lab)
    print(f"[ferry] островов {len(np.unique(lab))} ({time.time() - t1:.0f} с)")
    return FERRY_PATH


def load():
    if not FERRY_PATH.exists():
        return None
    return json.loads(FERRY_PATH.read_text(encoding="utf-8"))


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_GAME)
