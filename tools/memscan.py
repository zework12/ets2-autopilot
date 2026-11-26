"""Разведка памяти игры: где лежат мировые координаты (double x, y, z) рядом с тягачом.

    python -m tools.memscan            — найти свой тягач и всё, что рядом, и посмотреть, что двигается

Только чтение (ReadProcessMemory) процесса eurotrucks2.exe, одиночная игра.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_VM_READ, PROCESS_QUERY_INFORMATION = 0x10, 0x400
MEM_COMMIT, MEM_PRIVATE = 0x1000, 0x20000
PAGE_READWRITE, PAGE_WRITECOPY = 0x04, 0x08
PAGE_GUARD = 0x100


class MBI(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", W.DWORD), ("PartitionId", W.WORD), ("RegionSize", ctypes.c_size_t),
                ("State", W.DWORD), ("Protect", W.DWORD), ("Type", W.DWORD)]


k32.VirtualQueryEx.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.ReadProcessMemory.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.POINTER(ctypes.c_size_t)]
k32.ReadProcessMemory.restype = W.BOOL
k32.OpenProcess.restype = W.HANDLE


def find_pid(name="eurotrucks2.exe") -> int | None:
    import subprocess
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1 and parts[0].lower() == name:
            return int(parts[1])
    return None


class Proc:
    def __init__(self, pid: int):
        self.h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
        if not self.h:
            raise OSError(f"не открыть процесс: {ctypes.get_last_error()}")

    def regions(self, min_size=4096, max_size=1 << 30):
        addr = 0
        mbi = MBI()
        while k32.VirtualQueryEx(self.h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            base = mbi.BaseAddress or 0
            size = mbi.RegionSize
            if (mbi.State == MEM_COMMIT and mbi.Type == MEM_PRIVATE and mbi.Protect in (PAGE_READWRITE,)
                    and not (mbi.Protect & PAGE_GUARD) and min_size <= size <= max_size):
                yield base, size
            addr = base + size
            if addr >= 0x7FFFFFFFFFFF:
                break

    def read(self, addr: int, size: int) -> bytes | None:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        if not k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)) or got.value == 0:
            return None
        return buf.raw[: got.value]


def scan_doubles(p: Proc, x, y, z, rxz=250.0, ry=60.0, chunk=1 << 24):
    """Адреса троек double (x, y, z) рядом с точкой."""
    hits = []
    for base, size in p.regions():
        off = 0
        while off < size:
            n = min(chunk, size - off)
            data = p.read(base + off, n)
            off += n
            if not data or len(data) < 24:
                continue
            a = np.frombuffer(data[: len(data) // 8 * 8], dtype=np.float64)
            with np.errstate(invalid="ignore"):
                ix = np.nonzero(np.abs(a[:-2] - x) < rxz)[0]
            if not len(ix):
                continue
            ok = (np.abs(a[ix + 1] - y) < ry) & (np.abs(a[ix + 2] - z) < rxz)
            for i in ix[ok]:
                hits.append(base + off - n + int(i) * 8)
    return hits


def scan_floats(p: Proc, x, y, z, rxz=250.0, ry=60.0, chunk=1 << 24):
    """Адреса троек float32 (x, y, z) рядом с точкой (смещение по 4 байта)."""
    hits = []
    for base, size in p.regions():
        off = 0
        while off < size:
            n = min(chunk, size - off)
            data = p.read(base + off, n)
            off += n
            if not data or len(data) < 12:
                continue
            a = np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32)
            with np.errstate(invalid="ignore"):
                ix = np.nonzero(np.abs(a[:-2] - x) < rxz)[0]
                if not len(ix):
                    continue
                ok = (np.abs(a[ix + 1] - y) < ry) & (np.abs(a[ix + 2] - z) < rxz)
            for i in ix[ok]:
                hits.append(base + off - n + int(i) * 4)
    return hits


def read_xyz_f(p: Proc, addrs):
    out = []
    for a in addrs:
        d = p.read(a, 12)
        out.append(np.frombuffer(d, dtype=np.float32).astype(np.float64) if d and len(d) == 12 else np.full(3, np.nan))
    return np.array(out)


def read_xyz(p: Proc, addrs):
    out = []
    for a in addrs:
        d = p.read(a, 24)
        out.append(np.frombuffer(d, dtype=np.float64) if d and len(d) == 24 else np.full(3, np.nan))
    return np.array(out)


def main():
    from autopilot.bridge import Bridge
    pid = find_pid()
    if pid is None:
        print("игра не запущена")
        return
    p = Proc(pid)
    b = Bridge()
    ts = b.read()
    print(f"тягач x={ts.x:.2f} y={ts.y:.2f} z={ts.z:.2f}")
    t0 = time.time()
    use_f = "--float" in sys.argv
    hits = (scan_floats if use_f else scan_doubles)(p, ts.x, ts.y, ts.z)
    rd = read_xyz_f if use_f else read_xyz
    print(f"троек рядом ({'float' if use_f else 'double'}): {len(hits)} ({time.time() - t0:.1f} с)")
    a1 = rd(p, hits)
    t1 = time.time()
    time.sleep(1.0)
    ts2 = b.read()
    a2 = rd(p, hits)
    dt = time.time() - t1
    own = np.hypot(a1[:, 0] - ts.x, a1[:, 2] - ts.z) < 1.0
    mv = np.hypot(a2[:, 0] - a1[:, 0], a2[:, 2] - a1[:, 2]) / dt
    print(f"совпадают с тягачом: {int(own.sum())}")
    moving = (mv > 1.0) & (mv < 60) & ~own
    print(f"двигаются (1–60 м/с): {int(moving.sum())}, стоят: {int((mv < 0.01).sum())}")
    # сгруппировать по положению
    pts = a2[moving]
    groups = []
    for i, q in enumerate(pts):
        for g in groups:
            if np.hypot(q[0] - g[0][0], q[2] - g[0][2]) < 1.5:
                g[1].append(i)
                break
        else:
            groups.append((q, [i]))
    fx, fz = ts2.heading_vec
    print(f"движущихся объектов: {len(groups)}")
    for q, idx in groups[:25]:
        d = q - [ts2.x, ts2.y, ts2.z]
        print(f"   вперёд {d[0] * fx + d[2] * fz:7.1f} м, вправо {d[0] * -fz + d[2] * fx:6.1f} м, копий {len(idx)}")
    np.save(Path(__file__).resolve().parents[1] / "logs" / "memscan_hits.npy",
            np.array([h for h, m in zip(hits, moving) if m], dtype=np.uint64))


if __name__ == "__main__":
    main()
