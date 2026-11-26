"""Разведка 2: какие тройки float рядом с тягачом двигаются (машины трафика).
Выводит игру вперёд (пауза снимается), два снимка с паузой между ними, возвращает окно."""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.memscan import Proc, find_pid  # noqa: E402

u = ctypes.windll.user32


def front(h):
    fg = u.GetForegroundWindow()
    t_fg = u.GetWindowThreadProcessId(fg, None)
    t_me = ctypes.windll.kernel32.GetCurrentThreadId()
    u.AttachThreadInput(t_me, t_fg, True)
    u.BringWindowToTop(h)
    u.SetForegroundWindow(h)
    u.AttachThreadInput(t_me, t_fg, False)


def snapshot(p, x, y, z, rxz=200.0, ry=40.0, chunk=1 << 24):
    """{(база куска, длина): индексы троек} и сами значения."""
    found = {}
    for base, size in p.regions():
        off = 0
        while off < size:
            n = min(chunk, size - off)
            data = p.read(base + off, n)
            start = base + off
            off += n
            if not data or len(data) < 12:
                continue
            a = np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32)
            with np.errstate(invalid="ignore"):
                ix = np.nonzero(np.abs(a[:-2] - x) < rxz)[0]
                if not len(ix):
                    continue
                ok = (np.abs(a[ix + 1] - y) < ry) & (np.abs(a[ix + 2] - z) < rxz)
            ix = ix[ok]
            if len(ix):
                found[(start, len(data))] = (ix, np.stack([a[ix], a[ix + 1], a[ix + 2]], 1).astype(np.float64))
    return found


def reread(p, found):
    out = {}
    for (start, n), (ix, _) in found.items():
        data = p.read(start, n)
        if not data:
            continue
        a = np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32)
        out[(start, n)] = np.stack([a[ix], a[ix + 1], a[ix + 2]], 1).astype(np.float64)
    return out


def main():
    from autopilot.bridge import Bridge
    b = Bridge()
    p = Proc(find_pid())
    game = u.FindWindowW(None, "Euro Truck Simulator 2")
    prev = u.GetForegroundWindow()
    front(game)
    time.sleep(1.0)
    import importlib.util as _iu
    spec = _iu.spec_from_file_location("desk", r"C:\Users\Admin\AppData\Local\Temp\claude\bb3a1ff31f2af667\c6144576-efc6-4a1c-ab60-0a77992297dd\scratchpad\desk.py")
    desk = _iu.module_from_spec(spec)
    spec.loader.exec_module(desk)
    unpaused = False
    if b.read().paused:
        desk.key("ESC", 80)
        time.sleep(1.5)
        unpaused = True
    ts = b.read()
    print("пауза:", ts.paused, f"тягач x={ts.x:.1f} z={ts.z:.1f}")
    t0 = time.time()
    s1 = snapshot(p, ts.x, ts.y, ts.z)
    t1 = time.time()
    print(f"снимок 1: {sum(len(v[0]) for v in s1.values())} троек ({t1 - t0:.1f} с)")
    time.sleep(1.5)
    s2 = reread(p, s1)
    t2 = time.time()
    ts2 = b.read()
    if unpaused and not ts2.paused:
        desk.key("ESC", 80)
        time.sleep(0.5)
    front(prev)
    dt = t2 - t1                      # грубо: между снимками
    rows = []
    for key, (ix, v1) in s1.items():
        v2 = s2.get(key)
        if v2 is None:
            continue
        d = np.hypot(v2[:, 0] - v1[:, 0], v2[:, 2] - v1[:, 2])
        spd = d / dt
        for i in np.nonzero((spd > 1.0) & (spd < 60.0) & (np.abs(v2[:, 1] - v1[:, 1]) < 3.0))[0]:
            rows.append((key[0] + int(ix[i]) * 4, v2[i], float(spd[i])))
    print(f"двигаются: {len(rows)} троек")
    fx, fz = ts2.heading_vec
    groups = []
    for addr, q, spd in rows:
        for g in groups:
            if np.hypot(q[0] - g["q"][0], q[2] - g["q"][2]) < 2.0:
                g["n"] += 1
                g["addrs"].append(addr)
                break
        else:
            groups.append({"q": q, "n": 1, "spd": spd, "addrs": [addr]})
    print(f"движущихся объектов: {len(groups)}")
    for g in sorted(groups, key=lambda g: np.hypot(g['q'][0] - ts2.x, g['q'][2] - ts2.z))[:30]:
        d = g["q"] - [ts2.x, ts2.y, ts2.z]
        print(f"   вперёд {d[0] * fx + d[2] * fz:7.1f}  вправо {d[0] * -fz + d[2] * fx:7.1f}  "
              f"скорость≈{g['spd'] * 3.6:5.0f} км/ч  копий {g['n']}  пример адреса {hex(g['addrs'][0])}")
    np.save(Path(__file__).resolve().parents[1] / "logs" / "memscan_moving.npy",
            np.array([a for a, _, _ in rows], dtype=np.uint64))


if __name__ == "__main__":
    main()
