"""Где на самом деле дорога — по картинке (готовая нейросеть YOLOP, models/yolop-640-640.onnx, MIT).

YOLOP размечает на кадре «можно ехать». Обучена на записях из машины, поэтому работает только
с камерой из кабины; с другими видами молчит.

Сверка: точки пути автопилота по карте (12–35 м впереди, высоты — по карте, как у ленты на дороге,
ar.path_heights) переводятся на экран точной камерой игры (camera.py — та же, что рисует ленту) и
проверяются по маске YOLOP. Глубина кадра не нужна: она шумная (14.11 — «шахматка» и сдвиг).
Если путь впереди уходит туда, где нейросеть дороги не видит, — карта расходится с дорогой,
и автопилот сбрасывает скорость (app.py _road_check).
"""
from __future__ import annotations

import math
import threading
import time
from pathlib import Path

import numpy as np

from .paths import MODELS as _MODELS
MODEL = _MODELS / "yolop-640-640.onnx"
CAB_DIST = 5.0        # камера ближе стольких метров к тягачу (по горизонтали) — вид из кабины
PERIOD = 0.12         # ~8 раз в секунду
MW, MH = 480, 270     # маска хранится в таком размере
LAT_TOL = 0.6         # дорога в стольких метрах вбок от точки пути — точка «на дороге»
MIN_SHARE = 0.05      # дороги на кадре меньше — нейросеть её толком не видит, не судим


class RoadSeg:
    def __init__(self, cfg, vision):
        import onnxruntime as ort
        self.cfg = cfg
        self.vision = vision
        prov = [p for p in ("DmlExecutionProvider", "CPUExecutionProvider") if p in ort.get_available_providers()]
        from .gpu import LOCK
        with LOCK:
            self.sess = ort.InferenceSession(str(MODEL), providers=prov)
        self.provider = self.sess.get_providers()[0]
        self.ts = None
        self.cab = False
        self.ok = False
        self.t = 0.0
        self.ms = 0.0
        self.mask = None           # (MH, MW) uint8: 1 — дорога
        self.view = None           # камера того кадра
        from .camera import Camera
        self.cam = Camera()
        self._last_img = None
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def feed(self, ts):
        self.ts = ts

    def stop(self):
        self._stop.set()

    # ---------------- запрос из цикла управления
    def offroad(self, pts3: np.ndarray):
        """Доля точек мира (n, 3), которые на кадре видны, но не на дороге. None — судить не по чему."""
        mask, view = self.mask, self.view
        if (not self.ok or not self.cab or mask is None or view is None or time.time() - self.t > 0.6
                or pts3 is None or len(pts3) < 5 or getattr(self, "share", 0.0) < MIN_SHARE):
            return None
        seen = bad = 0
        for x, y, z in pts3:
            pr = view.project(float(x), float(y), float(z))
            if pr is None:
                continue
            u, v, d = pr
            if not (0.02 < u < 0.98 and 0.3 < v < 0.98):
                continue
            iu, iv = int(u * MW), int(v * MH)
            tol = max(1, int(LAT_TOL * view.px * MW / 2 / max(d, 1.0)))   # пикселей на LAT_TOL метров
            row = mask[iv, max(0, iu - tol): iu + tol + 1]
            seen += 1
            if not row.any():
                bad += 1
        if seen < 0.5 * len(pts3):
            return None
        return bad / seen

    # ---------------- путь по картинке («ИИ рулит»)
    def _ground(self, view, ts, iu, iv):
        """Пиксели маски → точки на плоскости дороги под фурой → оси фуры (вперёд a, вправо b), м."""
        nx = (iu + 0.5) / MW * 2.0 - 1.0
        ny = 1.0 - (iv + 0.5) / MH * 2.0
        f, r, u = np.asarray(view.fwd), np.asarray(view.right), np.asarray(view.up)
        d = f[None, :] + (nx / view.px)[:, None] * r[None, :] + (ny / view.py)[:, None] * u[None, :]
        ok = d[:, 1] < -1e-3
        t = (ts.y - view.y) / np.where(ok, d[:, 1], -1.0)
        P = np.array([view.x, view.y, view.z])[None, :] + t[:, None] * d
        fx, fz = -math.sin(ts.heading), -math.cos(ts.heading)
        dx, dz = P[:, 0] - ts.x, P[:, 2] - ts.z
        return dx * fx + dz * fz, dx * -fz + dz * fx, ok

    def _lane_path(self, view, ts):
        """Середина своей полосы по линиям разметки YOLOP (запасной вариант — одна линия + полполосы).
        dict(xz — мировые точки через 1 м от фуры вперёд, lat — насколько фура правее середины) или None."""
        y0 = int(MH * 0.45)
        iv, iu = np.nonzero(self.lines[y0:])
        if len(iv) < 30:
            return None
        a, b, ok = self._ground(view, ts, iu, iv + y0)
        m = ok & (a > 4.0) & (a < 36.0) & (np.abs(b) < 9.0)
        a, b = a[m], b[m]
        ref = float(getattr(self, "_ref", 0.0)) if time.time() - getattr(self, "_ref_t", 0.0) < 1.0 else 0.0
        ref = float(np.clip(ref, -1.5, 1.5))
        # сначала — ширина полосы там, где видны обе линии (в игре 3,5–4,5 м; пунктир с разрывами)
        bins = []
        for a0 in np.arange(6.0, 34.0, 2.0):
            sel = np.abs(a - a0) < 1.0
            if sel.sum() < 2:
                continue
            bb = b[sel]
            L, R = bb[bb < ref - 0.3], bb[bb > ref + 0.3]
            bins.append((a0, float(L.max()) if len(L) else None, float(R.min()) if len(R) else None))
        widths = [r - l for _, l, r in bins if l is not None and r is not None and 3.0 < r - l < 5.6]
        lw = float(np.median(widths)) if len(widths) >= 2 else float(getattr(self, "_lw", 4.2))
        self._lw = 0.8 * float(getattr(self, "_lw", lw)) + 0.2 * lw
        half = 0.5 * self._lw
        cs = []
        for a0, l, r in bins:
            if l is not None and r is not None and 3.0 < r - l < 5.6:
                c = 0.5 * (l + r)
            elif l is not None and ref - l < half + 1.2 and (r is None or r - l >= 5.6):
                c = l + half
            elif r is not None and r - ref < half + 1.2 and (l is None or r - l >= 5.6):
                c = r - half
            else:
                continue
            if abs(c - ref) > 1.6:
                continue
            cs.append((a0, c))
            ref = c
        if len(cs) < 4:
            return None
        A = np.asarray(cs)
        deg = 2 if len(A) >= 6 else 1
        k = np.polyfit(A[:, 0], A[:, 1], deg)
        res = np.abs(np.polyval(k, A[:, 0]) - A[:, 1])
        if (res > 0.7).any() and (res <= 0.7).sum() >= 4:
            A = A[res <= 0.7]
            k = np.polyfit(A[:, 0], A[:, 1], min(deg, 2 if len(A) >= 6 else 1))
        aa = np.arange(0.0, float(min(A[:, 0].max() + 4.0, 36.0)), 1.0)
        bb = np.polyval(k, aa)
        self._ref, self._ref_t = float(np.polyval(k, 6.0)), time.time()
        fx, fz = -math.sin(ts.heading), -math.cos(ts.heading)
        xz = np.stack([ts.x + aa * fx - bb * fz, ts.z + aa * fz + bb * fx], 1)
        return {"xz": xz, "lat": -float(bb[0]), "n": len(A), "t": time.time()}

    def vision_path(self):
        """Свежий путь по картинке или None."""
        vp = getattr(self, "vpath", None)
        if vp is None or not self.cab or time.time() - vp["t"] > 0.5:
            return None
        return vp

    # ---------------- поток
    def _loop(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self._step()
            except Exception:
                self.ok = False
            time.sleep(max(0.02, PERIOD - (time.time() - t0)))

    def _infer(self, bgr):
        import cv2
        h, w = bgr.shape[:2]
        k = 640 / max(h, w)
        nh, nw = int(h * k), int(w * k)
        can = np.full((640, 640, 3), 114, np.uint8)
        top = (640 - nh) // 2
        can[top:top + nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
        x = cv2.cvtColor(can, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        x = (x - (0.485, 0.456, 0.406)) / (0.229, 0.224, 0.225)
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        from .gpu import LOCK
        with LOCK:
            _, da, ll = self.sess.run(None, {"images": x})
        return (da[0].argmax(0)[top:top + nh, :nw].astype(np.uint8),
                ll[0].argmax(0)[top:top + nh, :nw].astype(np.uint8))

    def _step(self):
        import cv2
        v, ts = self.vision, self.ts
        if v is None or ts is None or ts.paused:
            return
        img = getattr(v, "_img", None)
        if img is None or img is self._last_img:
            return
        view = self.cam.read()
        if view is None:
            self.cab = False
            return
        self.cab = math.hypot(view.x - ts.x, view.z - ts.z) < CAB_DIST
        if not self.cab:
            return
        self._last_img = img
        t0 = time.time()
        da, ll = self._infer(np.ascontiguousarray(img))
        self.mask = cv2.resize(da, (MW, MH), interpolation=cv2.INTER_NEAREST)
        self.lines = cv2.resize(ll, (MW, MH), interpolation=cv2.INTER_NEAREST)
        self.vpath = self._lane_path(view, ts)
        self.share = float(self.mask[int(MH * 0.45):].mean())   # сколько дороги видно ниже горизонта
        self.view = view
        self.ms = (time.time() - t0) * 1000.0
        self.t = time.time()
        self.ok = True
