"""Разведка 3: объект своего тягача в памяти → его «класс» (указатель vtable в модуле игры) →
другие объекты того же класса (машины трафика?)."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import struct
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.memscan import Proc, find_pid, scan_doubles  # noqa: E402

psapi = ctypes.WinDLL("psapi")


def module_range(p: Proc):
    psapi.EnumProcessModulesEx.argtypes = [W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), W.DWORD]
    psapi.GetModuleInformation.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, W.DWORD]
    mods = (ctypes.c_void_p * 1024)()
    need = W.DWORD()
    psapi.EnumProcessModulesEx(p.h, mods, ctypes.sizeof(mods), ctypes.byref(need), 3)

    class MI(ctypes.Structure):
        _fields_ = [("base", ctypes.c_void_p), ("size", W.DWORD), ("entry", ctypes.c_void_p)]
    mi = MI()
    psapi.GetModuleInformation(p.h, mods[0], ctypes.byref(mi), ctypes.sizeof(mi))
    return mi.base, mi.base + mi.size


def main():
    from autopilot.bridge import Bridge
    b = Bridge()
    p = Proc(find_pid())
    lo, hi = module_range(p)
    print(f"модуль игры {hex(lo)}–{hex(hi)}")
    ts = b.read()
    hits = scan_doubles(p, ts.x, ts.y, ts.z, rxz=1.0, ry=1.0)
    print("тягач (double):", [hex(h) for h in hits])
    for h in hits:
        back = 0x400
        data = p.read(h - back, back + 0x100)
        q = np.frombuffer(data[: len(data) // 8 * 8], dtype=np.uint64)
        vt = [(i * 8 - back, int(v)) for i, v in enumerate(q) if lo <= int(v) < hi]
        print(f" {hex(h)}: указателей в модуль игры до/около: {len(vt)}; ближайшие перед координатами:",
              [(hex(o), hex(v - lo)) for o, v in vt if o < 0][-6:])
        # кандидаты начала объекта: указатель в модуль, перед которым нет данных из модуля
        cands = [(o, v) for o, v in vt if o < 0]
        for o, v in cands[-4:]:
            t0 = time.time()
            needle = struct.pack("<Q", v)
            n_found = 0
            pos_rel = -o
            others = []
            for base, size in p.regions():
                off = 0
                while off < size:
                    nbytes = min(1 << 24, size - off)
                    chunk = p.read(base + off, nbytes)
                    start = base + off
                    off += nbytes
                    if not chunk:
                        continue
                    k = chunk.find(needle)
                    while k >= 0:
                        if k % 8 == 0:
                            n_found += 1
                            if len(others) < 400:
                                others.append(start + k)
                        k = chunk.find(needle, k + 8)
            # прочитать у каждого «координаты» на том же смещении
            near = []
            for a in others:
                d = p.read(a + pos_rel, 24)
                if not d:
                    continue
                x, y, z = struct.unpack("<3d", d)
                if abs(x - ts.x) < 3000 and abs(z - ts.z) < 3000 and abs(y - ts.y) < 300:
                    near.append((round(x - ts.x), round(y - ts.y), round(z - ts.z)))
            print(f"   vtable +{hex(v - lo)} (смещение {o}): объектов {n_found}, с координатами рядом {len(near)} "
                  f"{near[:12]} ({time.time() - t0:.0f} с)")


if __name__ == "__main__":
    main()
