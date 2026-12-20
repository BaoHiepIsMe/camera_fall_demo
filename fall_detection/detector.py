"""Phát hiện ngã bằng GRU + luật, dùng được từ vòng lặp camera có sẵn.

    det = FallDetector()
    canvas, events = det.process(frame, t)   # events = [(track_id, "FALL" | "RECOVERED")]

Logic lấy lại từ run_realtime.py của starter (FallModel, Track, vòng xử lý mỗi frame).
Thêm so với starter: low_ratio, update_missing, match_lost_track (theo yêu cầu).
features.py, rules.py, pose.py giữ nguyên văn: tiền xử lý phải giống lúc train.
Mọi tham số đọc từ models/fall_gru.json.
"""
import csv
import inspect
import json
import math
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:  # rules.py dùng `from features import ...`
    sys.path.insert(0, str(HERE))

from features import SKELETON, Resampler, frame_features, window_tensor  # noqa: E402
from pose import PoseEstimator  # noqa: E402
from rules import FALLEN, NORMAL, SUSPECT, FallRuleDetector  # noqa: E402

COLORS = {NORMAL: (0, 200, 0), SUSPECT: (0, 200, 255), FALLEN: (0, 0, 255)}  # BGR
LOST_DROP_S = 1.0      # mất dấu quá ngần này: xoá buffer (theo yêu cầu)
TRACK_TTL_S = 10.0     # mất dấu quá ngần này: xoá track (theo yêu cầu)
REMATCH_S = 3.0        # track mất dấu trong ngần này mới được nối lại với ID mới
REMATCH_IOU = 0.15     # nối lại nếu IoU >= ngưỡng này...
REMATCH_DIST = 0.6     # ...hoặc tâm cách nhau < 0.6 * chiều cao bbox lớn hơn


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-x))


class FallModel:
    """Model GRU ONNX: nhận cửa sổ (30, 53), trả về xác suất đang ngã."""

    def __init__(self, onnx_path):
        import onnxruntime as ort
        self.path = Path(onnx_path)
        self.meta = json.loads(self.path.with_suffix(".json").read_text(encoding="utf-8"))
        m = self.meta
        self.window = int(m["window"])
        self.fps = float(m["fps"])
        self.in_dim = int(m["in_dim"])
        self.trigger = float(m["trigger_threshold"])
        self.confirm_s = float(m["confirm_s"])
        self.low_ratio = float(m["low_ratio"])
        self.missing_start = bool(m.get("missing_start", False))
        self.pose_weights = m.get("pose_weights", "yolo26n-pose.pt")
        self.pose_conf = float(m.get("pose_conf", 0.3))
        self.sess = ort.InferenceSession(str(self.path), providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name

    def prob(self, window):
        x = window.astype(np.float32)[None]  # (1, 30, 53)
        logit = float(np.ravel(self.sess.run(None, {self.input_name: x})[0])[0])
        return _sigmoid(logit)


class Track:
    """Trạng thái riêng cho từng người (theo ID của tracker)."""

    def __init__(self, model):
        kwargs = dict(confirm_s=model.confirm_s, low_ratio=model.low_ratio)
        if "missing_start" in inspect.signature(FallRuleDetector.__init__).parameters:
            kwargs["missing_start"] = model.missing_start
        self.det = FallRuleDetector(**kwargs)
        self.buf = deque(maxlen=model.window)
        self.resampler = Resampler(model.fps)
        self.last_seen = -math.inf
        self.prob = 0.0
        self.box = None


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def match_lost_track(tracks, box, t, claimed):
    """Tìm track vừa mất dấu mà ID mới (box) có thể là cùng một người (tracker đổi ID).

    Chỉ xét track chưa được ID nào khác nhận trong frame này, mất dấu <= REMATCH_S,
    ưu tiên track đang SUSPECT/FALLEN (sự kiện ngã đang diễn ra), rồi tới IoU lớn nhất.
    Trả về ID cũ hoặc None."""
    best, best_score = None, None
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    for tid, tr in tracks.items():
        if tid in claimed or tr.box is None or t - tr.last_seen > REMATCH_S:
            continue
        iou = _iou(tr.box, box)
        ox, oy = (tr.box[0] + tr.box[2]) / 2, (tr.box[1] + tr.box[3]) / 2
        h = max(tr.box[3] - tr.box[1], box[3] - box[1], 1.0)
        dist = math.hypot(cx - ox, cy - oy) / h
        if iou < REMATCH_IOU and dist > REMATCH_DIST:
            continue
        score = (tr.det.state != NORMAL, iou - dist)
        if best_score is None or score > best_score:
            best, best_score = tid, score
    return best


class FallDetector:
    def __init__(self, model_path=None, device=None, save_dir="alerts", debug_log=None,
                 camera_name="camera-1", quiet=False):
        model_path = Path(model_path) if model_path else HERE / "models" / "fall_gru.onnx"
        self.model = FallModel(model_path)
        m = self.model
        weights = Path(m.pose_weights)
        if not weights.is_absolute() and (model_path.parent / weights).exists():
            weights = model_path.parent / weights
        self.pose = PoseEstimator(str(weights), conf=m.pose_conf, imgsz=640, device=device)
        self.tracks = {}
        self.camera_name = camera_name
        self.save_dir = Path(save_dir) if save_dir else None
        self.fps = 0.0
        self._tick = None
        self.last_persons = 0
        self.states = {}  # {track_id: state} ở frame gần nhất
        if self.save_dir:
            self.save_dir.mkdir(parents=True, exist_ok=True)
        self._csv = None
        if debug_log:
            self._debug_f = open(debug_log, "w", newline="", encoding="utf-8")
            self._debug = csv.writer(self._debug_f)
            self._debug.writerow(["t", "track_id", "prob", "state", "speed", "lying"])
        else:
            self._debug = None
        if not quiet:
            print(f"Cửa sổ {m.window} frame @ {m.fps:g} fps | ngưỡng kích hoạt {m.trigger} | "
                  f"xác nhận {m.confirm_s}s | low_ratio {m.low_ratio} | missing_start {m.missing_start}")

    def close(self):
        if self._debug is not None:
            self._debug_f.close()
            self._debug = None

    # ------------------------------------------------------------------
    def process(self, frame, t, skeleton_only=False):
        m = self.model
        persons = self.pose.track(frame)
        canvas = np.zeros_like(frame) if skeleton_only else frame.copy()
        events = []
        seen = set()
        claimed = {p["id"] for p in persons if p["id"] in self.tracks}

        for p in persons:
            pid = p["id"]
            if pid not in self.tracks:
                old = match_lost_track(self.tracks, p["box"], t, claimed)
                if old is not None:
                    self.tracks[pid] = self.tracks.pop(old)
                else:
                    self.tracks[pid] = Track(m)
                claimed.add(pid)
            tr = self.tracks[pid]
            seen.add(pid)
            f = frame_features(p["kxy"], p["kconf"], p["box"])
            if t - tr.last_seen > LOST_DROP_S:  # mất dấu lâu: bỏ cửa sổ cũ
                tr.buf.clear()
                tr.resampler.reset()
                tr.prob = 0.0
            tr.last_seen = t
            tr.box = tuple(float(v) for v in p["box"])

            if tr.resampler.ready(t):
                tr.buf.append(f)
                if len(tr.buf) == tr.buf.maxlen:
                    tr.prob = m.prob(window_tensor(list(tr.buf)))
            trigger = tr.prob >= m.trigger

            state, event = tr.det.update(t, f, trigger)
            if event:
                events.append((pid, event))
            self._draw_person(canvas, p, tr, state)
            self._log(t, pid, tr, state)

        # Track không thấy ở frame này
        for pid, tr in self.tracks.items():
            if pid in seen:
                continue
            state, event = tr.det.update_missing(t)
            if event:
                events.append((pid, event))
            self._log(t, pid, tr, state, missing=True)

        for pid in [k for k, v in self.tracks.items() if t - v.last_seen > TRACK_TTL_S]:
            del self.tracks[pid]

        self.states = {pid: tr.det.state for pid, tr in self.tracks.items()}
        self.last_persons = len(persons)
        now = time.monotonic()
        if self._tick is not None:
            self.fps = 0.9 * self.fps + 0.1 / max(now - self._tick, 1e-6) if self.fps else 1.0 / max(now - self._tick, 1e-6)
        self._tick = now
        cv2.putText(canvas, f"{self.fps:.1f} FPS", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (255, 255, 255), 2)

        for pid, event in events:
            self._on_event(canvas, pid, event)
        return canvas, events

    # ------------------------------------------------------------------
    def _draw_person(self, img, p, tr, state):
        color = COLORS[state]
        x1, y1, x2, y2 = (int(v) for v in p["box"])
        cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
        for a, b in SKELETON:
            if p["kconf"][a] >= 0.3 and p["kconf"][b] >= 0.3:
                cv2.line(img, tuple(int(v) for v in p["kxy"][a]),
                         tuple(int(v) for v in p["kxy"][b]), color, 2)
        label = f"#{p['id']} {state} p={tr.prob:.2f}"
        cv2.putText(img, label, (x1, max(15, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)

    def _log(self, t, pid, tr, state, missing=False):
        if self._debug is None:
            return
        info = tr.det.last
        self._debug.writerow([f"{t:.3f}", pid, f"{tr.prob:.4f}", state,
                              "" if missing else f"{info.get('speed', 0.0):.3f}",
                              "" if missing else int(bool(info.get("lying")))])

    def _on_event(self, canvas, pid, event):
        now = datetime.now()
        if event == "FALL":
            print(f"[NGÃ] người #{pid} lúc {now:%H:%M:%S}")
            if self.save_dir:
                stamp = now.strftime("%Y%m%d_%H%M%S")
                snap = self.save_dir / f"fall_{stamp}_id{pid}.jpg"
                cv2.imwrite(str(snap), canvas)
                csv_path = self.save_dir / "events.csv"
                new = not csv_path.exists()
                with open(csv_path, "a", newline="", encoding="utf-8") as fh:
                    w = csv.writer(fh)
                    if new:
                        w.writerow(["time", "camera", "track_id", "event", "snapshot"])
                    w.writerow([now.astimezone().isoformat(), self.camera_name, pid, event, str(snap)])
        else:
            print(f"[ỔN] người #{pid} đã đứng dậy lúc {now:%H:%M:%S}")
