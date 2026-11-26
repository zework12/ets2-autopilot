"""Препятствия вокруг фуры по глубине кадра: столбы, контейнеры, заборы — всё, что видит камера игры.

Глубина (ReShade + ap_depth, depth.py) и точная камера игры (плагин ETS2LA, camera.py) дают для каждой
точки кадра её место в мире. Стенки и столбы видны как точки разной высоты в одной клетке 0,5 м,
земля — как точки одной высоты. Клетка с перепадом высот ≥ RISE и не выше фуры — препятствие.

Работает в своём потоке ~5 раз в секунду, накапливает клетки (так видно и то, что уже ушло из кадра)
и забывает их через FORGET с. Своя фура и прицеп в кадре (вид сверху) вырезаются по телеметрии.
Используется во дворах (yard.py): при поиске пути и для остановки, если на пути выросло препятствие.
"""
from __future__ import annotations

import math
import threading
import time

import numpy as np

CELL = 0.5
STEP = 2              # каждый второй пиксель глубины (480×270 → 240×135)
MAX_RANGE = 45.0      # дальше глубина неточная, м
RISE = 0.45           # перепад высот в клетке, м: ниже — бордюр/неровность
LOW, HIGH = 0.25, 4.2 # над землёй (по высоте фуры): ниже — земля, выше — навес, под которым проедем
FORGET = 120.0        # клетку, которую давно не видели, забываем (машины уезжают)
HITS = 2              # столько кадров подряд с перепадом — препятствие


class DepthMap:
    def __init__(self, cfg, vision):
        self.cfg = cfg
        self.vision = vision
        self.cells: dict[tuple[int, int], list] = {}     # (i, j) → [попаданий, время последнего]
        self.lock = threading.Lock()
        self.ok = False
        self.frames = 0
        self.ts = None
        self._stop = threading.Event()
        self._last_frame = -1
        from .camera import Camera
        self.cam = Camera()
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def feed(self, ts):
        """Свежее состояние тягача из главного цикла (поза фуры и прицепа для вырезания)."""
        self.ts = ts

    def stop(self):
        self._stop.set()

    # ---------------- запросы
    def points(self, x: float, z: float, r: float = 80.0, min_hits: int = HITS) -> np.ndarray:
        """Центры клеток-препятствий ближе r к (x, z): (n, 2)."""
        now = time.time()
        with self.lock:
            out = [((i + 0.5) * CELL, (j + 0.5) * CELL) for (i, j), (h, t) in self.cells.items()
                   if h >= min_hits and now - t < FORGET]
        if not out:
            return np.zeros((0, 2))
        a = np.asarray(out)
        return a[np.hypot(a[:, 0] - x, a[:, 1] - z) < r]

    def near_path(self, xz: np.ndarray, half: float) -> int | None:
        """Индекс первой точки пути, у которой препятствие ближе half (м), или None."""
        if xz is None or not len(xz):
            return None
        p = self.points(float(xz[0, 0]), float(xz[0, 1]), r=float(np.hypot(*(xz[-1] - xz[0]))) + 30.0)
        if not len(p):
            return None
        for k, (px, pz) in enumerate(xz):
            if float(np.min(np.hypot(p[:, 0] - px, p[:, 1] - pz))) < half:
                return k
        return None

    # ---------------- поток
    def _loop(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self._step()
            except Exception:
                self.ok = False
            time.sleep(max(0.05, 0.2 - (time.time() - t0)))

    def _step(self):
        v, ts = self.vision, self.ts
        if v is None or ts is None or ts.paused:
            return
        raw = getattr(v, "_depth", None)
        fr = getattr(v, "_depth_frame", -1)
        if raw is None or fr == self._last_frame:
            return
        view = self.cam.read()
        if view is None:
            self.ok = False
            return
        self._last_frame = fr
        raw = np.asarray(raw, dtype=np.float32)[::STEP, ::STEP]
        h, w = raw.shape
        valid = (raw > 1e-6) & (raw < 0.5)
        if valid.mean() < 0.2:
            return                                         # меню, загрузка — не мир
        near = float(getattr(self.cfg, "depth_near", 0.213))
        d = np.where(valid, near / np.maximum(raw, 1e-9), 0.0)    # метры вдоль оси камеры
        u = (np.arange(w) * STEP + STEP / 2) / (w * STEP) * 2.0 - 1.0
        vv = 1.0 - (np.arange(h) * STEP + STEP / 2) / (h * STEP) * 2.0
        nx, ny = np.meshgrid(u, vv)
        ok = valid & (d > 1.5) & (d < MAX_RANGE)
        d, nx, ny = d[ok], nx[ok], ny[ok]
        f, r, up = np.asarray(view.fwd), np.asarray(view.right), np.asarray(view.up)
        P = (np.array([view.x, view.y, view.z])[None, :] + d[:, None] * f[None, :]
             + (d * nx / view.px)[:, None] * r[None, :] + (d * ny / view.py)[:, None] * up[None, :])
        hy = P[:, 1] - ts.y
        keep = (hy > LOW - 0.6) & (hy < HIGH + 0.5)
        P, hy = P[keep], hy[keep]
        # своя фура и прицеп
        P, hy = self._cut_self(P, hy, ts)
        if not len(P):
            return
        ii = np.floor(P[:, 0] / CELL).astype(np.int64)
        jj = np.floor(P[:, 2] / CELL).astype(np.int64)
        key = ii * 1_000_003 + jj
        order = np.argsort(key)
        key, ii, jj, hy = key[order], ii[order], jj[order], hy[order]
        starts = np.r_[0, np.nonzero(np.diff(key))[0] + 1]
        hmax = np.maximum.reduceat(hy, starts)
        hmin = np.minimum.reduceat(hy, starts)
        cnt = np.diff(np.r_[starts, len(key)])
        solid = (cnt >= 3) & (hmax - hmin >= RISE) & (hmax > LOW + RISE * 0.5) & (hmin < HIGH)
        # «пусто» — в клетке видна только земля (верх клетки у земли); крышу контейнера сверху пустой не считаем
        ground = (cnt >= 3) & (hmax < LOW)
        seen = set(zip(ii[starts][ground].tolist(), jj[starts][ground].tolist()))
        hit = set(zip(ii[starts][solid].tolist(), jj[starts][solid].tolist()))
        now = time.time()
        with self.lock:
            for c in hit:
                e = self.cells.get(c)
                if e is None:
                    self.cells[c] = [1, now]
                else:
                    e[0] = min(e[0] + 1, 50)
                    e[1] = now
            # видели клетку пустой — препятствия там уже нет (машина уехала)
            for c in seen - hit:
                e = self.cells.get(c)
                if e is not None:
                    e[0] -= 1
                    if e[0] <= 0:
                        del self.cells[c]
            if len(self.cells) > 60000 or self.frames % 50 == 0:
                old = [c for c, (_, t) in self.cells.items() if now - t > FORGET]
                for c in old:
                    del self.cells[c]
        self.frames += 1
        self.ok = True

    @staticmethod
    def _cut_self(P, hy, ts):
        x, z = P[:, 0], P[:, 2]
        keep = np.ones(len(P), bool)
        fx, fz = -math.sin(ts.heading), -math.cos(ts.heading)
        # тягач: от 3 м позади точки телеметрии до 7 м впереди, ±1,7 м
        a = (x - ts.x) * fx + (z - ts.z) * fz
        b = (x - ts.x) * -fz + (z - ts.z) * fx
        keep &= ~((a > -3.5) & (a < 7.5) & (np.abs(b) < 1.8))
        if getattr(ts, "trailer", False):
            L = float(getattr(ts, "trailer_length", 0.0) or 14.0)
            tx, tz = -math.sin(ts.trailer_heading), -math.cos(ts.trailer_heading)
            a = (x - ts.trailer_x) * tx + (z - ts.trailer_z) * tz
            b = (x - ts.trailer_x) * -tz + (z - ts.trailer_z) * tx
            keep &= ~((a > -L - 1.0) & (a < L + 1.0) & (np.abs(b) < 1.9))
        return P[keep], hy[keep]
