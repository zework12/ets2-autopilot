"""Машины впереди по картинке игры.

Снимаем экран с игрой ~15 раз в секунду, ищем легковые, грузовики, автобусы и мотоциклы
моделью YOLOX-S (видеокарта через DirectML), оцениваем расстояние по ширине машины на
картинке и проверяем, попадает ли она на наш путь. Выход — расстояние до ближайшей машины
на нашей полосе и скорость сближения.

Ограничения: камера в игре должна смотреть вперёд из кабины (клавиша 1), угол обзора —
как в config.json (camera_hfov_deg). Если вертеть головой мышью, оценка сбивается.
"""

from __future__ import annotations

import math
import threading
import time
from pathlib import Path

import numpy as np

from .paths import LOGS as _LOGS, MODELS as _MODELS
MODEL = _MODELS / "yolox_s.onnx"
INPUT = 640
VEHICLES = {2: ("легковая", 1.85), 3: ("мотоцикл", 0.8), 5: ("автобус", 2.55), 7: ("грузовик", 2.5)}
SCORE_MIN = 0.35


def _grids(size=INPUT, strides=(8, 16, 32)):
    grids, st = [], []
    for s in strides:
        n = size // s
        yv, xv = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
        st.append(np.full((n * n, 1), s))
    return np.concatenate(grids).astype(np.float32), np.concatenate(st).astype(np.float32)


def _nms(boxes, scores, thr=0.45):
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
        yy1 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
        xx2 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
        yy2 = np.minimum(boxes[i, 3], boxes[order[1:], 3])
        inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
        a = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        b = (boxes[order[1:], 2] - boxes[order[1:], 0]) * (boxes[order[1:], 3] - boxes[order[1:], 1])
        iou = inter / np.maximum(a + b - inter, 1e-9)
        order = order[1:][iou < thr]
    return keep


class Detector:
    def __init__(self):
        import onnxruntime as ort
        if not MODEL.exists():
            raise RuntimeError(f"нет модели {MODEL.name}")
        prov = [p for p in ("DmlExecutionProvider", "CPUExecutionProvider") if p in ort.get_available_providers()]
        self.sess = ort.InferenceSession(str(MODEL), providers=prov)
        self.inp = self.sess.get_inputs()[0].name
        self.grids, self.strides = _grids()
        self.provider = self.sess.get_providers()[0]

    def detect(self, bgr: np.ndarray, score_min: float = SCORE_MIN):
        """bgr: (H, W, 3) uint8 → [(x1, y1, x2, y2, score, cls)] в пикселях кадра."""
        import cv2
        h, w = bgr.shape[:2]
        r = min(INPUT / h, INPUT / w)
        nh, nw = int(h * r), int(w * r)
        canvas = np.full((INPUT, INPUT, 3), 114, dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        x = canvas.transpose(2, 0, 1)[None].astype(np.float32)
        from .gpu import LOCK
        with LOCK:                       # видеокарта одна на все нейросети (gpu.py)
            out = self.sess.run(None, {self.inp: x})[0][0]
        out[:, :2] = (out[:, :2] + self.grids) * self.strides
        out[:, 2:4] = np.exp(out[:, 2:4]) * self.strides
        cls_scores = out[:, 5:] * out[:, 4:5]
        cls = cls_scores.argmax(1)
        score = cls_scores[np.arange(len(cls)), cls]
        m = (score > score_min) & np.isin(cls, list(VEHICLES))
        if not m.any():
            return []
        b = out[m, :4]
        boxes = np.stack([b[:, 0] - b[:, 2] / 2, b[:, 1] - b[:, 3] / 2,
                          b[:, 0] + b[:, 2] / 2, b[:, 1] + b[:, 3] / 2], 1) / r
        keep = _nms(boxes, score[m])
        return [(*boxes[i], float(score[m][i]), int(cls[m][i])) for i in keep]


VEH_HEIGHT = {2: 1.5, 3: 1.4, 5: 3.2, 7: 3.4}        # высота машины, м (по ней расстояние надёжнее сбоку)


class Track:
    """Одна машина, за которой следим от кадра к кадру."""
    _next = 1

    def __init__(self, box, d, lat, t, cls):
        self.id = Track._next
        Track._next += 1
        self.box, self.d, self.lat, self.cls = box, d, lat, cls
        self.dd = 0.0            # скорость изменения расстояния, м/с (− сближаемся)
        self.lat_v = 0.0         # боковая скорость, м/с (+ вправо)
        self.hits, self.misses = 1, 0
        self.t = self.t0 = t
        self.in_lane = 0         # сколько кадров подряд на нашей полосе
        self.off_hist: list = []  # (время, смещение от нашего пути)
        self.oncoming = False
        self.side_frames = 0     # сколько кадров была явно в соседнем ряду
        self.onc_score = 0      # сколько раз подряд сближалась быстрее, чем едем мы сами
        self.raw = [(t, d)]      # сырые расстояния: скорость по ним видна раньше фильтра

    def raw_slope(self, full=False):
        """Скорость изменения расстояния по сырым замерам за ~1 с (м/с) или None.
        full=True → (скорость, её погрешность)."""
        pts = [(a, b) for a, b in self.raw if self.t - a < 1.0]
        if len(pts) < 5 or pts[-1][0] - pts[0][0] < 0.25:
            return None
        ts = np.array([a for a, _ in pts])
        ds = np.array([b for _, b in pts])
        tc = ts - ts.mean()
        sxx = float(tc @ tc)
        k = float(tc @ (ds - ds.mean())) / sxx
        if not full:
            return k
        res = ds - ds.mean() - k * tc
        se = math.sqrt(float(res @ res) / max(len(pts) - 2, 1) / sxx)
        return k, se

    def update(self, box, d, lat, t):
        dt = max(t - self.t, 1e-3)
        # альфа-бета-фильтр: расстояние по рамке шумит, скорость берём сглаженную
        pred = self.d + self.dd * dt
        r = d - pred
        self.d = pred + 0.45 * r
        self.dd = float(np.clip(self.dd + 0.20 * r / dt, -40.0, 25.0))
        pl = self.lat + self.lat_v * dt
        rl = lat - pl
        self.lat = pl + 0.5 * rl
        self.lat_v = float(np.clip(self.lat_v + 0.25 * rl / dt, -6.0, 6.0))
        self.box, self.t = box, t
        self.raw.append((t, d))
        del self.raw[:-20]
        self.hits += 1
        self.misses = 0


def _iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(ua, 1e-9)


class Tracker:
    def __init__(self):
        self.tracks: list[Track] = []

    def step(self, meas, t):
        """meas: [(box, d, lat, cls)] → живые дорожки."""
        used = set()
        pairs = []
        for ti, tr in enumerate(self.tracks):
            for mi, (box, d, lat, cls) in enumerate(meas):
                iou = _iou(tr.box, box)
                near = abs(d - tr.d) < 0.25 * tr.d + 4.0 and abs(lat - tr.lat) < 2.0
                if iou > 0.2 or (near and iou > 0.02):
                    pairs.append((iou + (0.3 if near else 0.0), ti, mi))
        pairs.sort(reverse=True)
        done_t = set()
        for _, ti, mi in pairs:
            if ti in done_t or mi in used:
                continue
            box, d, lat, _cls = meas[mi]
            self.tracks[ti].update(box, d, lat, t)
            done_t.add(ti)
            used.add(mi)
        for ti, tr in enumerate(self.tracks):
            if ti not in done_t:
                tr.misses += 1
        for mi, (box, d, lat, cls) in enumerate(meas):
            if mi not in used:
                self.tracks.append(Track(box, d, lat, t, cls))
        self.tracks = [tr for tr in self.tracks if tr.misses <= 4]
        return self.tracks


class Vision:
    """Камера: машины впереди (для круиза) и в зеркалах (для перестроений)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.det = Detector()
        self._lock = threading.Lock()
        self._path_fr = None          # путь в осях тягача: (вперёд, вправо)
        self._cam_right = -0.6        # кабина: водитель левее центра
        self.ego_speed = 0.0
        self._lead = None
        self.lead_info = ""
        self.fps = 0.0
        self.last_boxes = []
        self.lead_box = None
        self.tracker = Tracker()
        self.mirrors = {"left": Tracker(), "right": Tracker()}
        self.mirror_boxes = {"left": [], "right": []}
        self.side_busy = {"left": "", "right": ""}   # что мешает перестроиться ('' — свободно)
        self._mirror_t = 0.0
        self._side_front: list = []
        self._depth = None             # глубина текущего кадра (480×270), обратный Z
        self.depth_ok = False
        self.obstacle = None           # м до препятствия на пути (по глубине) или None
        self.lead_young = False        # машину впереди заметили только что
        self._img = None
        self._snap_id = -1
        self._snap_t = 0.0
        self._depth_reader = None
        try:
            from .depth import DepthReader
            self._depth_reader = DepthReader()
        except Exception:
            self._depth_reader = None
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._stop.set()

    def set_path(self, ts, path):
        """Запомнить путь в осях тягача, чтобы понимать, чья машина на нашей полосе."""
        fx, fz = ts.heading_vec
        rx, rz = -fz, fx
        d = path.xz - np.array([ts.x, ts.z])
        fwd = d @ np.array([fx, fz])
        right = d @ np.array([rx, rz])
        with self._lock:
            self._path_fr = (fwd, right)
            self.ego_speed = max(ts.speed, 0.0)

    def lead(self):
        """(расстояние, скорость сближения со знаком: − значит догоняем) или None."""
        with self._lock:
            return self._lead

    def lane_free(self, side: str) -> str:
        """'' — перестраиваться в эту сторону можно, иначе что мешает (зеркало или машина впереди сбоку)."""
        busy = self.side_busy.get(side, "")
        if busy:
            return busy
        sign = -1.0 if side == "left" else 1.0
        with self._lock:
            near = list(self._side_front)
        for d, off in near:
            # машина впереди на той полосе, куда собрались, ближе 35 м
            if d < 35.0 and 1.8 < off * sign < 5.6:
                return f"машина впереди {'слева' if sign < 0 else 'справа'} {d:.0f} м"
        return ""

    # ---------------- поток камеры
    def _loop(self):
        import mss
        with mss.mss() as sct:
            mon = sct.monitors[max(1, min(int(self.cfg.monitor), len(sct.monitors) - 1))]
            W, H = mon["width"], mon["height"]
            t_fps = time.perf_counter()
            n = 0
            while not self._stop.is_set():
                t0 = time.perf_counter()
                period = 1.0 / max(2.0, float(self.cfg.vision_fps))       # всё меняется из меню на ходу
                if getattr(self, "idle", False):
                    period = 1.0          # автопилот выключен — камера раз в секунду (25.11: ноут грузило)
                img = np.asarray(sct.grab(mon))[:, :, :3]
                self._img = img
                self._depth = None
                if getattr(self.cfg, "depth", True) and self._depth_reader is not None:
                    fr = self._depth_reader.sh.frame
                    if self._depth_reader.ok() and fr != getattr(self, "_depth_frame", -1):
                        self._depth = self._depth_reader.read()
                        self._depth_frame = fr
                self.depth_ok = self._depth is not None
                f = (W / 2) / math.tan(math.radians(self.cfg.camera_hfov_deg) / 2)
                boxes = self.det.detect(img, float(self.cfg.vision_score))
                # своя кабина и приборная панель — не машины
                boxes = [b for b in boxes if not ((b[3] > 0.9 * H and b[2] - b[0] > 0.25 * W) or b[2] - b[0] > 0.7 * W)]
                # что попало в области зеркал — не «впереди»
                mrects = self._mirror_rects(W, H)
                boxes = [b for b in boxes if not any(self._inside(b, r) for r in mrects.values())]
                if self._depth is not None:
                    boxes = [b for b in boxes if (self._depth_dist(b, W, H) or 0.0) >= 0]
                self.last_boxes = boxes
                self._update(boxes, W, H, f, t0)
                if getattr(self.cfg, "mirrors", True) and t0 - self._mirror_t > 0.4:
                    self._mirror_t = t0
                    self._update_mirrors(img, mrects, t0)
                n += 1
                if t0 - t_fps > 2:
                    self.fps = n / (t0 - t_fps)
                    n, t_fps = 0, t0
                time.sleep(max(0.0, period - (time.perf_counter() - t0)))

    @staticmethod
    def _inside(b, r):
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        return r[0] <= cx <= r[2] and r[1] <= cy <= r[3]

    def _mirror_rects(self, W, H):
        out = {}
        for side in ("left", "right"):
            fr = getattr(self.cfg, f"mirror_{side}", None)
            if fr and len(fr) == 4 and fr[2] > fr[0] and fr[3] > fr[1]:
                out[side] = (fr[0] * W, fr[1] * H, fr[2] * W, fr[3] * H)
        return out

    def _measure(self, b, W, H, f):
        """Расстояние и смещение вбок для рамки или None, если ей нельзя верить."""
        x1, y1, x2, y2, sc, c = b
        bw, bh = x2 - x1, y2 - y1
        if bw < 6 or bh < 6:
            return None
        # обрезана краем кадра — размер врёт
        if x1 < 0.004 * W or x2 > 0.996 * W:
            return None
        dz = self._depth_dist(b, W, H)
        if dz is not None and dz < 0:
            return None
        if dz is not None:
            # по высоте рамки машина далеко, а глубина говорит «рядом» — глубина взята не с этой
            # машины (столб, отбойник, край своей кабины перед ней): верим размеру
            d_h = f * VEH_HEIGHT.get(c, 1.6) / bh
            if dz < 0.5 * d_h and y2 < 0.97 * H:
                dz = d_h
            # глубина — расстояние вдоль оси камеры; сдвиг вбок — по лучу через центр рамки
            if dz > float(self.cfg.vision_range_m) or dz < 1.5:
                return None
            cx = (x1 + x2) / 2
            return dz, (cx - W / 2) / f * dz + self._cam_right
        d_w = f * VEHICLES[c][1] / bw
        d_h = f * VEH_HEIGHT.get(c, 1.6) / bh
        # сбоку машина длиннее, чем шире: по ширине выйдет слишком близко — тогда по высоте
        d = d_h if bw / bh > 1.9 else 0.5 * (d_w + d_h)
        if d > float(self.cfg.vision_range_m) or d < 2.0:
            return None
        cx = (x1 + x2) / 2
        lat = (cx - W / 2) / f * d + self._cam_right
        return d, lat

    def _obstacle(self, path):
        """Расстояние до чего угодно (стена, прицеп, машина) прямо на нашем пути, по глубине."""
        dep = self._depth
        if dep is None or path is None or not getattr(self.cfg, "obstacle_depth", True):
            return None
        valid = dep[(dep > 0.0) & (dep < 0.2)]
        if len(valid) < 1000 or float(np.std(valid)) < 1e-4:
            return None                                  # меню/пауза/загрузка: кадр не мира
        fwd, right = path
        if len(fwd) < 5:
            return None
        gh, gw = dep.shape
        n = float(getattr(self.cfg, "depth_near", 0.213))
        h = float(getattr(self.cfg, "eye_height", 2.7))
        p = math.radians(float(getattr(self.cfg, "camera_pitch_deg", 12.9)))
        th = math.tan(math.radians(self.cfg.camera_hfov_deg) / 2)
        tv = th * gh / gw
        cp, sp = math.cos(p), math.sin(p)

        def to_px(D, L, u):
            z = D * cp + (h - u) * sp
            y = (u - h) * cp + D * sp
            if z < 1.0:
                return None
            return ((L / (z * th)) + 1) / 2 * gw, (1 - y / (z * tv)) / 2 * gh, z

        for D in (4, 6, 8, 10, 13, 16, 20, 25, 30, 36, 43, 50):
            if D > fwd[-1]:
                break
            L = float(np.interp(D, fwd, right)) - self._cam_right
            # дорога в этой точке должна быть видна (не закрыта капотом/кабиной)
            g = to_px(D + 3.0, L, 0.0)
            if g is None or not (0 <= g[0] < gw and 0 <= g[1] < gh):
                continue
            gy, gx = int(g[1]), int(g[0])
            gp = dep[max(gy - 1, 0):gy + 2, max(gx - 2, 0):gx + 3].ravel()
            gp = gp[(gp > 0.0) & (gp < 0.2)]
            if len(gp) == 0:
                continue                                  # там своя кабина или небо — не видно
            a = to_px(D, L - 1.1, 0.7)
            b = to_px(D, L + 1.1, 2.0)
            if a is None or b is None:
                continue
            x0, x1 = int(max(min(a[0], b[0]), 0)), int(min(max(a[0], b[0]) + 1, gw))
            y0, y1 = int(max(min(a[1], b[1]), 0)), int(min(max(a[1], b[1]) + 1, gh))
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            box = dep[y0:y1, x0:x1].ravel()
            box = box[(box > 0.0) & (box < 0.2)]          # без неба и своей кабины
            if len(box) < 6:
                continue
            z_exp = a[2]
            near = n / box < z_exp + 2.5                  # поверхность не дальше точки пути + 2.5 м
            if near.mean() > 0.45:
                return float(D)
        return None

    def _depth_dist(self, b, W, H):
        """Расстояние до машины по глубине внутри рамки (нижняя середина — корпус, без неба)."""
        dep = self._depth
        if dep is None:
            return None
        gh, gw = dep.shape
        x1, y1, x2, y2 = b[:4]
        bw, bh = x2 - x1, y2 - y1
        xa, xb = int((x1 + 0.25 * bw) / W * gw), int((x2 - 0.25 * bw) / W * gw) + 1
        ya, yb = int((y1 + 0.35 * bh) / H * gh), int((y2 - 0.1 * bh) / H * gh) + 1
        p = dep[max(ya, 0):min(yb, gh), max(xa, 0):min(xb, gw)].ravel()
        if len(p) and np.mean((p >= 0.2) | (p <= 0.0008)) > 0.6:
            return -1.0                          # в рамке в основном своя кабина — не машина
        p = p[(p > 0.0008) & (p < 0.2)]          # 0 — небо, ≥0.2 — кабина
        if len(p) < 3:
            return None
        # ближайшая плотная часть (корпус машины, а не дорога за ней): 70-й процентиль глубины
        d = float(np.percentile(p, 70))
        return float(getattr(self.cfg, "depth_near", 0.213)) / d

    def _update(self, boxes, W, H, f, t):
        with self._lock:
            path = self._path_fr
            ego = self.ego_speed
        meas = []
        for b in boxes:
            m = self._measure(b, W, H, f)
            if m is not None:
                meas.append((tuple(b[:4]), m[0], m[1], b[5]))
        tracks = self.tracker.step(meas, t)
        best, best_tr, info = None, None, ""
        side_front = []
        for tr in tracks:
            if tr.misses:
                continue
            path_lat = 0.0
            if path is not None and len(path[0]) > 2:
                fwd, right = path
                path_lat = float(np.interp(tr.d, fwd, right))
            off = tr.lat - path_lat
            v_abs = ego + tr.dd                      # своя скорость машины
            tr.off_hist.append((t, off))
            tr.off_hist = [(a, b) for a, b in tr.off_hist if t - a < 1.2]
            if tr.hits >= 2 and not tr.oncoming:
                side_front.append((tr.d, off))
            # встречная: сближается заметно быстрее, чем едем мы сами (стоящая — ровно с нашей
            # скоростью). Фильтр скорости шумит и раскачивается — по нему стоящую машину
            # принимали за встречную и переставали видеть. Считаем по сырым замерам за ~1 с
            # с учётом их разброса: встречная, только если быстрее нас даже с запасом на шум
            sl = tr.raw_slope(full=True)
            slope = sl[0] if sl is not None else None
            if sl is not None and tr.d > 12.0:
                if ego + sl[0] + 2.0 * sl[1] < -5.0:
                    tr.onc_score = min(tr.onc_score + 1, 6)
                else:
                    tr.onc_score = max(tr.onc_score - 1, 0)
                if tr.onc_score >= 3:
                    tr.oncoming = True
                elif tr.onc_score == 0:
                    tr.oncoming = False              # ошиблись на шуме — снова видим её
            if tr.oncoming:
                continue
            corridor = 1.6 + 0.006 * tr.d
            if abs(off) < corridor:
                tr.in_lane += 1
            else:
                tr.in_lane = 0
            if abs(off) > corridor + 0.6:
                tr.side_frames += 1                  # явно ехала в соседнем ряду
            # влезает в нашу полосу: сбоку, но быстро смещается к нам
            # влезает: за последнюю секунду сместилась к нам больше чем на 0.6 м и уже
            # наполовину на нашей полосе (центр ближе 2.6 м)
            moved = abs(tr.off_hist[0][1]) - abs(off) if len(tr.off_hist) >= 5 else 0.0
            cutin = (not tr.in_lane and abs(off) < corridor + 1.0 and tr.hits >= 8
                     and moved > 0.6 and off * tr.lat_v < 0 and tr.d < 60.0)
            # своей считаем, только когда видим её ~0.3 с (5 кадров): мелькнувшая на кадр-два
            # рамка — обычно ошибка распознавания. Ближе 15 м — уже через 3 кадра
            confirmed = tr.in_lane >= 3 and (tr.hits >= 5 or tr.d < 15.0)
            # машина из соседнего ряда, которую обгоняем: вблизи её сбоку закрывают зеркало и
            # стойка, рамка съезжает к нам — и она «оказывается» на нашей полосе. Такой верим,
            # только если она держится на нашей полосе дольше ~0.7 с (или явно влезает — мягко)
            if tr.side_frames >= 8 and tr.in_lane < 10:
                confirmed = False
            if not (confirmed or cutin):
                continue
            # похоже на встречную (сближается быстрее нашей скорости), но пока не уверены — ждём,
            # а не тормозим. Близкую (до 25 м) не пропускаем
            if slope is not None and ego + slope < -5.0 and tr.d > 25.0:
                continue
            # пока скорость не устоялась (мало кадров) — не верим резкому сближению
            if tr.hits < 6:
                tr_dd = float(np.clip(tr.dd, -6.0, 6.0))
            else:
                tr_dd = tr.dd
            if best is None or tr.d < best[0]:
                best = (tr.d, tr_dd)
                best_tr = tr
                info = "влезает" if cutin else ""
        self.lead_box = best_tr.box if best_tr is not None else None
        # недавно замеченная машина (< ~0.7 с): тормозить перед ней только мягко
        young = best_tr is not None and best_tr.hits < 10 and best_tr.d > 15.0
        if best_tr is not None and best_tr.id != self._snap_id and ego > 8.0:
            self._snap_id = best_tr.id
            self._snapshot(best_tr, best_tr.lat - (float(np.interp(best_tr.d, *path)) if path is not None
                                                   and len(path[0]) > 2 else 0.0), ego, t)
        obs = self._obstacle(path)
        hist = self.__dict__.setdefault("_obs_hist", [])
        hist.append(obs)
        del hist[:-3]
        # препятствие — только если видно 3 кадра подряд (не мелькнуло)
        self.obstacle = max(hist) if len(hist) == 3 and all(h is not None for h in hist) else None
        with self._lock:
            self._side_front = side_front
            self._lead = best
            self.lead_info = info
            self.lead_young = young

    def _snapshot(self, tr, off, ego, t):
        """Кадр, на котором машина впервые стала «впереди», — чтобы потом разобрать ложные торможения.
        logs/snap/, не чаще раза в 2 с, хранится последние 150."""
        img = self._img
        if img is None or t - self._snap_t < 2.0:
            return
        self._snap_t = t
        try:
            import cv2
            d = _LOGS / "snap"
            d.mkdir(parents=True, exist_ok=True)
            small = cv2.resize(np.ascontiguousarray(img), (img.shape[1] // 2, img.shape[0] // 2))
            for b in self.last_boxes:
                cv2.rectangle(small, (int(b[0] / 2), int(b[1] / 2)), (int(b[2] / 2), int(b[3] / 2)), (0, 200, 0), 1)
            x1, y1, x2, y2 = (int(v / 2) for v in tr.box)
            cv2.rectangle(small, (x1, y1), (x2, y2), (0, 0, 255), 2)
            sl = tr.raw_slope()
            txt = (f"d={tr.d:.0f} off={off:+.1f} dd={tr.dd:+.1f} raw={sl if sl is None else round(sl, 1)} "
                   f"hits={tr.hits} ego={ego * 3.6:.0f} cls={tr.cls}")
            cv2.putText(small, txt, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3)
            cv2.putText(small, txt, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
            cv2.imwrite(str(d / time.strftime("lead_%H%M%S.jpg")), small, [cv2.IMWRITE_JPEG_QUALITY, 70])
            old = sorted(d.glob("lead_*.jpg"))
            for p in old[:-150]:
                p.unlink(missing_ok=True)
        except Exception:
            pass

    # ---------------- зеркала
    def _update_mirrors(self, img, rects, t):
        ego = self.ego_speed
        for side, r in rects.items():
            x1, y1, x2, y2 = (int(v) for v in r)
            crop = img[y1:y2, x1:x2]
            if crop.size == 0:
                continue
            ch, cw = crop.shape[:2]
            boxes = self.det.detect(np.ascontiguousarray(crop), max(0.3, float(self.cfg.vision_score) - 0.05))
            meas = []
            for b in boxes:
                bx1, by1, bx2, by2, sc, c = b
                # свой прицеп виден во внутренней части зеркала (в поворотах — крупно);
                # соседняя полоса — во внешней. Внутреннюю треть не смотрим
                # рамка во всю ширину у нижнего края — дорога с приборами игры, не машина
                if by2 > 0.96 * ch and (bx2 - bx1) > 0.75 * cw:
                    continue
                cxr = (bx1 + bx2) / 2 / cw
                if (side == "left" and cxr > 0.65) or (side == "right" and cxr < 0.35):
                    continue
                size = (by2 - by1) / ch               # чем ближе машина, тем больше в зеркале
                meas.append(((bx1, by1, bx2, by2), 1.0 / max(size, 1e-3), 0.0, c))
            tracks = self.mirrors[side].step(meas, t)
            busy = ""
            shown = []
            for tr in tracks:
                if tr.misses:
                    continue
                size = 1.0 / tr.d
                growing = tr.dd < -0.4 * tr.d        # быстро растёт — догоняет
                shown.append((tr.box[0] + x1, tr.box[1] + y1, tr.box[2] + x1, tr.box[3] + y1))
                if tr.hits >= 2 and (size > 0.22 or (size > 0.10 and growing)):
                    busy = "машина рядом" if size > 0.22 else "догоняет машина"
            self.side_busy[side] = busy
            self.mirror_boxes[side] = shown
