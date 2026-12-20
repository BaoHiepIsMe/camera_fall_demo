"""Features for the learned fall classifier (numpy only).

Shared by training (Colab notebook) and by the server, so both see identical
inputs. A "window" is the last WINDOW_S seconds of ONE tracked person,
resampled to FPS frames per second.

Per frame (D = 56 numbers):
  17 keypoints x (x, y, seen): x, y relative to the box centre and divided by
      the box diagonal (a lying and a standing body have a similar diagonal, so
      the scale does not jump during a fall); (0, 0, 0) when not seen
  box width / diagonal, box height / diagonal
  box centre displacement from the first valid frame of the window, divided by
      that first frame's diagonal (how far and which way the body moved)
  valid flag (a person was detected in this frame)
"""

from __future__ import annotations

from typing import Tuple

import numpy as np

FPS = 10
WINDOW_S = 2.0
WINDOW_N = int(round(FPS * WINDOW_S))  # 20 frames
NUM_KPTS = 17
KPT_CONF = 0.3
FEATURE_DIM = NUM_KPTS * 3 + 2 + 2 + 1  # 56

# COCO keypoint index of the left/right counterpart (for mirroring).
FLIP_INDEX = [0, 2, 1, 4, 3, 6, 5, 8, 7, 10, 9, 12, 11, 14, 13, 16, 15]


def make_grid(duration_s: float, fps: int = FPS) -> np.ndarray:
    return np.arange(0.0, duration_s, 1.0 / fps)


def resample_nearest(
    ts: np.ndarray,
    bboxes: np.ndarray,
    kpts: np.ndarray,
    grid: np.ndarray,
    max_gap_s: float = 0.5 / FPS * 2,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Nearest observed frame for every grid time.

    ts (N,), bboxes (N,4) x1y1x2y2, kpts (N,17,3). Frames without a person must
    be left out (or have NaN boxes). Returns bboxes (G,4), kpts (G,17,3) and a
    boolean valid (G,) that is False when no frame is within max_gap_s.
    """
    G = len(grid)
    out_b = np.zeros((G, 4), dtype=np.float32)
    out_k = np.zeros((G, NUM_KPTS, 3), dtype=np.float32)
    valid = np.zeros(G, dtype=bool)
    if len(ts) == 0:
        return out_b, out_k, valid
    ts = np.asarray(ts, dtype=np.float64)
    idx = np.searchsorted(ts, grid)
    idx = np.clip(idx, 1, len(ts) - 1) if len(ts) > 1 else np.zeros(G, dtype=int)
    if len(ts) > 1:
        left = ts[idx - 1]
        right = ts[idx]
        nearest = np.where(np.abs(grid - left) <= np.abs(right - grid), idx - 1, idx)
    else:
        nearest = idx
    gap = np.abs(ts[nearest] - grid)
    ok = gap <= max_gap_s
    b = np.asarray(bboxes, dtype=np.float32)[nearest]
    ok &= ~np.isnan(b).any(axis=1)
    out_b[ok] = b[ok]
    out_k[ok] = np.asarray(kpts, dtype=np.float32)[nearest][ok]
    valid[:] = ok
    return out_b, out_k, valid


def window_features(
    bboxes: np.ndarray, kpts: np.ndarray, valid: np.ndarray
) -> np.ndarray:
    """(WINDOW_N, 4), (WINDOW_N, 17, 3), (WINDOW_N,) -> (WINDOW_N, FEATURE_DIM)."""
    n = len(valid)
    feats = np.zeros((n, FEATURE_DIM), dtype=np.float32)
    first = None  # (cx, cy, diag) of the first valid frame
    for i in range(n):
        if not valid[i]:
            continue
        x1, y1, x2, y2 = (float(v) for v in bboxes[i])
        w, h = max(x2 - x1, 1e-3), max(y2 - y1, 1e-3)
        diag = float(np.hypot(w, h))
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if first is None:
            first = (cx, cy, diag)
        row = feats[i]
        for k in range(NUM_KPTS):
            x, y, c = (float(v) for v in kpts[i, k])
            if c >= KPT_CONF:
                row[k * 3] = (x - cx) / diag
                row[k * 3 + 1] = (y - cy) / diag
                row[k * 3 + 2] = 1.0
        base = NUM_KPTS * 3
        row[base] = w / diag
        row[base + 1] = h / diag
        row[base + 2] = (cx - first[0]) / first[2]
        row[base + 3] = (cy - first[1]) / first[2]
        row[base + 4] = 1.0
    return feats


def flip_horizontal(
    bboxes: np.ndarray, kpts: np.ndarray, image_width: float
) -> Tuple[np.ndarray, np.ndarray]:
    """Mirror boxes and keypoints left-right (training augmentation)."""
    b = bboxes.copy()
    b[:, 0] = image_width - bboxes[:, 2]
    b[:, 2] = image_width - bboxes[:, 0]
    k = kpts[:, FLIP_INDEX, :].copy()
    k[:, :, 0] = image_width - k[:, :, 0]
    return b, k
