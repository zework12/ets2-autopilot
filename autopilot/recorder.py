"""Запись примеров для лёгкой нейросети: картинка с экрана, глубина, телеметрия и путь автопилота.

Пишется в фоне 10 раз в секунду, пока фура едет (и под автопилотом, и когда рулит водитель).
Куски по 30 с — сжатые .npz в cfg.record_dir/<дата_время>/. Управление не трогает: если диск
заполнен или что-то сломалось, запись просто выключается.

В куске:
  img    (N, 72, 128, 3) uint8   — экран целиком, уменьшенный (BGR, с оверлеем автопилота)
  depth  (N, 45, 80) float16     — сырая глубина кадра (если есть ReShade + ap_depth), иначе нули
  meta   (N, K) float64          — столбцы META (см. ниже)
  path   (N, 40, 2) float32      — путь автопилота вперёд в мировых x/z через ~1 м (NaN — пути нет)
Метка для обучения — будущая траектория самой фуры (x, z по времени): её дают соседние строки meta.
"""
from __future__ import annotations

import json
import queue
import shutil
import threading
import time
from pathlib import Path

import numpy as np

META = ["t", "mode", "paused", "x", "y", "z", "heading", "pitch", "speed", "accel", "yaw_rate",
        "steer_in", "steer_eff", "throttle_in", "brake_in", "throttle_eff", "brake_eff",
        "cmd_steer", "cmd_thr", "cmd_brk", "gear", "speed_limit", "nav_distance",
        "trailer", "trailer_x", "trailer_z", "trailer_heading", "trailer_length",
        "lblinker", "rblinker", "seg", "seg_kind", "on_lane", "lat_err", "lane_change", "yard"]
MODES = {"выкл": 0, "руль": 1, "полный": 2}
IMG_W, IMG_H = 128, 72
DEPTH_W, DEPTH_H = 80, 45
PATH_N = 40
CHUNK = 300            # 30 с при 10 Гц


class Recorder:
    def __init__(self, cfg, events=None):
        self.cfg = cfg
        self.events = events or (lambda m: None)
        self.period = 1.0 / float(getattr(cfg, "record_hz", 10.0))
        self.root = Path(getattr(cfg, "record_dir", r"D:\ETS2-AI\data"))
        self.max_gb = float(getattr(cfg, "record_max_gb", 30.0))
        self.min_free_gb = float(getattr(cfg, "record_min_free_gb", 20.0))
        self.dir: Path | None = None
        self.q: queue.Queue = queue.Queue(maxsize=4)
        self.buf: list = []
        self.last_t = 0.0
        self.alive = True
        self.chunks = 0
        self.size = 0
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._worker, daemon=True)
        self._th.start()

    # ---------------- из главного цикла (дёшево)
    def offer(self, ts, mode: str, vision, path, cmd, planner, yard_state) -> None:
        if not self.alive or ts.paused or abs(ts.speed) < 0.3:
            return
        now = time.time()
        if now - self.last_t < self.period:
            return
        img = getattr(vision, "_img", None) if vision is not None else None
        if img is None:
            return
        self.last_t = now
        depth = getattr(vision, "_depth", None) if vision is not None else None
        seg = int(planner.seg) if planner is not None else -1
        kind = int(planner.m.kind[seg]) if planner is not None and seg >= 0 else -1
        p = None
        if path is not None and getattr(path, "xz", None) is not None and len(path.xz):
            p = np.asarray(path.xz[:PATH_N], dtype=np.float32)
        row = [now, MODES.get(mode, -1), float(ts.paused), ts.x, ts.y, ts.z, ts.heading, ts.pitch, ts.speed,
               ts.accel, ts.yaw_rate, ts.steer_in, ts.steer_eff, ts.throttle_in, ts.brake_in, ts.throttle_eff,
               ts.brake_eff, cmd[0], cmd[1], cmd[2], ts.gear, ts.speed_limit, ts.nav_distance,
               float(ts.trailer), ts.trailer_x, ts.trailer_z, ts.trailer_heading, ts.trailer_length,
               float(ts.lblinker), float(ts.rblinker), seg, kind,
               float(path is not None and abs(path.lateral_error) < 3.0) if path is not None else 0.0,
               float(path.lateral_error) if path is not None else np.nan,
               float(path.lane_change) if path is not None else 0.0,
               {"": 0, None: 0}.get(yard_state, 1)]
        try:
            self.q.put_nowait((img, depth, row, p))      # не успеваем — кадр пропускаем, цикл не ждёт
        except queue.Full:
            pass

    def stop(self):
        self._stop.set()
        self._th.join(timeout=5.0)

    # ---------------- фон
    def _worker(self):
        import cv2
        while not self._stop.is_set():
            try:
                img, depth, row, p = self.q.get(timeout=0.5)
            except queue.Empty:
                if self.buf and time.time() - self.buf[-1][2][0] > 5.0:
                    self._flush()                         # пауза/стоянка — дописать кусок
                continue
            try:
                small = cv2.resize(np.ascontiguousarray(img), (IMG_W, IMG_H), interpolation=cv2.INTER_AREA)
                if depth is not None:
                    d = cv2.resize(np.asarray(depth, dtype=np.float32), (DEPTH_W, DEPTH_H),
                                   interpolation=cv2.INTER_NEAREST).astype(np.float16)
                else:
                    d = np.zeros((DEPTH_H, DEPTH_W), np.float16)
                pa = np.full((PATH_N, 2), np.nan, np.float32)
                if p is not None:
                    pa[:len(p)] = p
                self.buf.append((small, d, row, pa))
                if len(self.buf) >= CHUNK:
                    self._flush()
            except Exception as e:                        # запись не должна мешать езде
                self.alive = False
                self.events(f"запись примеров выключена: {e!r}")
                return
        self._flush()

    def _flush(self):
        if not self.buf:
            return
        try:
            if self.dir is None:
                self.dir = self.root / time.strftime("%Y%m%d_%H%M%S")
                self.dir.mkdir(parents=True, exist_ok=True)
                (self.dir / "columns.json").write_text(json.dumps(
                    {"meta": META, "modes": MODES, "img": [IMG_H, IMG_W], "depth": [DEPTH_H, DEPTH_W]},
                    ensure_ascii=False), encoding="utf-8")
            free = shutil.disk_usage(self.root).free / 1e9
            if free < self.min_free_gb or self._used_gb() > self.max_gb:
                self.alive = False
                self.events(f"запись примеров остановлена: свободно {free:.0f} ГБ, папка {self._used_gb():.1f} ГБ")
                self.buf = []
                return
            imgs = np.stack([b[0] for b in self.buf])
            deps = np.stack([b[1] for b in self.buf])
            meta = np.asarray([b[2] for b in self.buf], dtype=np.float64)
            paths = np.stack([b[3] for b in self.buf])
            f = self.dir / f"{time.strftime('%H%M%S')}_{self.chunks:05d}.npz"
            np.savez_compressed(f, img=imgs, depth=deps, meta=meta, path=paths)
            self.size += f.stat().st_size
            self.chunks += 1
        except Exception as e:
            self.alive = False
            self.events(f"запись примеров выключена: {e!r}")
        self.buf = []

    def _used_gb(self) -> float:
        if not hasattr(self, "_base_gb"):
            try:
                self._base_gb = sum(x.stat().st_size for x in self.root.rglob("*.npz")) / 1e9
            except OSError:
                self._base_gb = 0.0
        return self._base_gb + self.size / 1e9
