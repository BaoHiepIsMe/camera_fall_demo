"""Data prep, training and evaluation for the learned fall classifier.

Runs in the Colab notebook (fall_train.ipynb) and in local unit tests. Needs
fall_features.py and fall_model.py next to it; the baseline comparison also
needs fall_detector.py (the rule-based detector used by the server).

GMDCSA-24 layout: "Subject N/{ADL,Fall}/NN.mp4" plus "Subject N/{ADL,Fall}.csv"
whose last column lists time ranges, e.g. "Falling (SW)[3.4 to 6]; Sitting[0 to 3.4]".
"""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from fall_features import (
    FPS,
    WINDOW_N,
    flip_horizontal,
    make_grid,
    resample_nearest,
    window_features,
)

MIN_VALID_FRAMES = 8  # a window needs at least 0.8 s of the person visible
POS_FROM_S = 0.5  # window ends this long after fall onset -> positive
POS_TO_S = 2.0  # ... until the onset leaves the 2 s window
HIT_WINDOW_S = 8.0  # an alert within this long after onset counts as detected
COOLDOWN_S = 10.0

_RANGE_RE = re.compile(
    r"(?:^|[,;:])\s*([A-Za-z][A-Za-z ]*?)\s*(?:\(\s*(\w+)\s*\))?\s*"
    r"\[\s*([\d.]+)\s*to\s*([\d.]+)\s*\]"
)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


@dataclass
class Interval:
    name: str
    start: float
    end: float


@dataclass
class VideoItem:
    path: str
    subject: str
    kind: str  # "Fall" | "ADL"
    intervals: List[Interval] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.subject}/{self.kind}/{os.path.basename(self.path)}"

    @property
    def onset(self) -> Optional[float]:
        """Start of the first interval whose name starts with 'fall'."""
        starts = [i.start for i in self.intervals if i.name.lower().startswith("fall")]
        return min(starts) if starts else None


def parse_classes(text: str) -> List[Interval]:
    out = []
    for m in _RANGE_RE.finditer(text):
        try:
            out.append(Interval(m.group(1).strip(), float(m.group(3)), float(m.group(4))))
        except ValueError:
            continue
    return out


def load_manifest(root: str) -> List[VideoItem]:
    items: List[VideoItem] = []
    for subject in sorted(os.listdir(root)):
        sdir = os.path.join(root, subject)
        if not (os.path.isdir(sdir) and subject.lower().startswith("subject")):
            continue
        for kind in ("ADL", "Fall"):
            csv_path = os.path.join(sdir, f"{kind}.csv")
            if not os.path.isfile(csv_path):
                continue
            with open(csv_path, encoding="utf-8-sig", newline="") as f:
                lines = f.read().splitlines()
            for line in lines[1:]:
                name = line.split(",", 1)[0].strip()
                video = os.path.join(sdir, kind, name)
                if not name.lower().endswith(".mp4") or not os.path.isfile(video):
                    continue
                items.append(
                    VideoItem(video, subject, kind, parse_classes(line.split(",", 2)[-1]))
                )
    return items


# ---------------------------------------------------------------------------
# Keypoint extraction (Colab: needs ultralytics + cv2)
# ---------------------------------------------------------------------------


def extract_track(model, video_path: str, conf: float = 0.4, imgsz: int = 640) -> Dict:
    """Largest person per frame -> {ts, bboxes, kpts, width, duration}."""
    import cv2

    cap = cv2.VideoCapture(video_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = float(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    ts: List[float] = []
    boxes: List[np.ndarray] = []
    kpts: List[np.ndarray] = []
    n = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = n / fps
        n += 1
        r = model.predict(frame, conf=conf, imgsz=imgsz, classes=[0], verbose=False)[0]
        if r.boxes is None or len(r.boxes) == 0 or r.keypoints is None:
            continue
        xyxy = r.boxes.xyxy.cpu().numpy()
        area = (xyxy[:, 2] - xyxy[:, 0]) * (xyxy[:, 3] - xyxy[:, 1])
        j = int(area.argmax())
        ts.append(t)
        boxes.append(xyxy[j])
        kpts.append(r.keypoints.data.cpu().numpy()[j])
    cap.release()
    return {
        "ts": np.array(ts, dtype=np.float64),
        "bboxes": np.array(boxes, dtype=np.float32).reshape(-1, 4),
        "kpts": np.array(kpts, dtype=np.float32).reshape(-1, 17, 3),
        "width": width,
        "duration": n / fps,
    }


# ---------------------------------------------------------------------------
# Windows and labels
# ---------------------------------------------------------------------------


def label_window(t_end: float, item: VideoItem) -> int:
    """1 = fall just happened, 0 = no fall, -1 = ambiguous (left out)."""
    onset = item.onset
    if item.kind != "Fall" or onset is None:
        return 0
    if t_end < onset:
        return 0
    if t_end < onset + POS_FROM_S:
        return -1
    if t_end <= onset + POS_TO_S:
        return 1
    return 0  # lying after the fall: not a *new* fall, handled by the rules


def windows_for_video(
    track: Dict, flip: bool = False
) -> Tuple[np.ndarray, np.ndarray]:
    """Features (n, WINDOW_N, D) and window end times (n,) for one video."""
    grid = make_grid(track["duration"])
    bboxes, kpts = track["bboxes"], track["kpts"]
    if flip and len(bboxes):
        bboxes, kpts = flip_horizontal(bboxes, kpts, track["width"])
    b, k, valid = resample_nearest(track["ts"], bboxes, kpts, grid)
    feats, t_ends = [], []
    for i in range(len(grid)):
        lo = i - WINDOW_N + 1
        idx = np.arange(lo, i + 1)
        inside = idx >= 0
        v = np.zeros(WINDOW_N, dtype=bool)
        v[inside] = valid[idx[inside]]
        if v.sum() < MIN_VALID_FRAMES:
            continue
        wb = np.zeros((WINDOW_N, 4), dtype=np.float32)
        wk = np.zeros((WINDOW_N, 17, 3), dtype=np.float32)
        wb[inside] = b[idx[inside]]
        wk[inside] = k[idx[inside]]
        feats.append(window_features(wb, wk, v))
        t_ends.append(grid[i])
    if not feats:
        return np.zeros((0, WINDOW_N, 56), dtype=np.float32), np.zeros(0)
    return np.stack(feats), np.array(t_ends)


def build_dataset(
    items: List[VideoItem], tracks: Dict[str, Dict], flip: bool = False
) -> Dict[str, np.ndarray]:
    X, y, subj, vid, tt = [], [], [], [], []
    for item in items:
        track = tracks.get(item.key)
        if track is None or len(track["ts"]) == 0:
            continue
        feats, t_ends = windows_for_video(track, flip=flip)
        for f, t in zip(feats, t_ends):
            lab = label_window(float(t), item)
            if lab < 0:
                continue
            X.append(f)
            y.append(lab)
            subj.append(item.subject)
            vid.append(item.key)
            tt.append(t)
    return {
        "X": np.stack(X) if X else np.zeros((0, WINDOW_N, 56), dtype=np.float32),
        "y": np.array(y, dtype=np.float32),
        "subject": np.array(subj),
        "video": np.array(vid),
        "t": np.array(tt),
    }


# ---------------------------------------------------------------------------
# Training (torch)
# ---------------------------------------------------------------------------


def train_model(X: np.ndarray, y: np.ndarray, epochs: int = 25, seed: int = 0, device: str = "cpu"):
    import torch
    from torch import nn

    from fall_model import FallLSTM

    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = FallLSTM().to(device)
    pos = float(y.sum())
    neg = float(len(y) - pos)
    loss_fn = nn.BCEWithLogitsLoss(
        pos_weight=torch.tensor(min(neg / max(pos, 1.0), 20.0), device=device)
    )
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-3)
    Xt = torch.tensor(X, device=device)
    yt = torch.tensor(y, device=device)
    n = len(y)
    for _ in range(epochs):
        model.train()
        order = rng.permutation(n)
        for s in range(0, n, 256):
            b = order[s : s + 256]
            opt.zero_grad()
            loss = loss_fn(model(Xt[b]), yt[b])
            loss.backward()
            opt.step()
    model.eval()
    return model.cpu()


def predict_proba(model, X: np.ndarray) -> np.ndarray:
    import torch

    if len(X) == 0:
        return np.zeros(0, dtype=np.float32)
    with torch.no_grad():
        return torch.sigmoid(model(torch.tensor(X))).numpy()


# ---------------------------------------------------------------------------
# Event-level evaluation
# ---------------------------------------------------------------------------


def events_from_probs(t_ends: np.ndarray, probs: np.ndarray, thr: float) -> List[float]:
    events: List[float] = []
    last = -1e9
    for t, p in zip(t_ends, probs):
        if p >= thr and t - last >= COOLDOWN_S:
            events.append(float(t))
            last = float(t)
    return events


@dataclass
class EventStats:
    falls: int = 0
    detected: int = 0
    false_alarms: int = 0
    negative_hours: float = 0.0
    latencies: List[float] = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.detected / self.falls if self.falls else float("nan")

    @property
    def fa_per_hour(self) -> float:
        return self.false_alarms / self.negative_hours if self.negative_hours else float("nan")

    def summary(self) -> str:
        lat = f"{np.median(self.latencies):.1f}s" if self.latencies else "-"
        return (
            f"recall {self.detected}/{self.falls} = {self.recall:.2f} | "
            f"false alarms {self.false_alarms} in {self.negative_hours * 60:.1f} min "
            f"(= {self.fa_per_hour:.1f}/h) | median latency {lat}"
        )


def score_events(
    item: VideoItem, duration: float, events: List[float], stats: EventStats
) -> None:
    """Add one video's alert times to stats."""
    onset = item.onset if item.kind == "Fall" else None
    if onset is None:
        stats.false_alarms += len(events)
        stats.negative_hours += duration / 3600.0
        return
    stats.falls += 1
    hits = [t for t in events if onset <= t <= onset + HIT_WINDOW_S]
    if hits:
        stats.detected += 1
        stats.latencies.append(min(hits) - onset)
    extra = [t for t in events if not (onset <= t <= onset + HIT_WINDOW_S)]
    stats.false_alarms += len(extra)
    stats.negative_hours += max(duration - HIT_WINDOW_S, 0.0) / 3600.0


def evaluate_probs(
    items: List[VideoItem],
    tracks: Dict[str, Dict],
    data: Dict[str, np.ndarray],
    probs: np.ndarray,
    thr: float,
) -> EventStats:
    stats = EventStats()
    for item in items:
        track = tracks.get(item.key)
        if track is None:
            continue
        mask = data["video"] == item.key
        order = np.argsort(data["t"][mask])
        ev = events_from_probs(data["t"][mask][order], probs[mask][order], thr)
        score_events(item, track["duration"], ev, stats)
    return stats


def heuristic_events(track: Dict) -> List[float]:
    """Alert times of the rule-based detector the server uses today."""
    from fall_detector import Detection, FallDetector

    det = FallDetector()
    events: List[float] = []
    for t, box, kp in zip(track["ts"], track["bboxes"], track["kpts"]):
        d = Detection(0, tuple(float(v) for v in box), [tuple(float(v) for v in p) for p in kp])
        for ev in det.update(float(t), [d]):
            events.append(float(ev.time))
    return events


def evaluate_heuristic(items: List[VideoItem], tracks: Dict[str, Dict]) -> EventStats:
    stats = EventStats()
    for item in items:
        track = tracks.get(item.key)
        if track is None:
            continue
        score_events(item, track["duration"], heuristic_events(track), stats)
    return stats


def pick_threshold(
    items: List[VideoItem],
    tracks: Dict[str, Dict],
    data: Dict[str, np.ndarray],
    probs: np.ndarray,
    max_fa_per_hour: float = 6.0,
) -> Tuple[float, EventStats]:
    """Highest-recall threshold whose false alarms stay under the budget."""
    best: Optional[Tuple[float, EventStats]] = None
    for thr in np.arange(0.3, 0.99, 0.02):
        s = evaluate_probs(items, tracks, data, probs, float(thr))
        if s.fa_per_hour <= max_fa_per_hour and (
            best is None or s.recall > best[1].recall
        ):
            best = (float(thr), s)
    if best is None:  # nothing meets the budget: take the strictest
        thr = 0.98
        best = (thr, evaluate_probs(items, tracks, data, probs, thr))
    return best
