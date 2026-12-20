"""Đặc trưng hình học từ 17 keypoint COCO (đầu ra của YOLO pose).

File này chỉ dùng numpy, nên chạy và test được mà không cần GPU hay ultralytics.
"""
import math

import numpy as np

NUM_KPT = 17
# Chỉ số keypoint theo chuẩn COCO
NOSE = 0
L_SHOULDER, R_SHOULDER = 5, 6
L_HIP, R_HIP = 11, 12
# Các cặp trái/phải, dùng khi lật ảnh ngang để tăng cường dữ liệu
FLIP_PAIRS = [(1, 2), (3, 4), (5, 6), (7, 8), (9, 10), (11, 12), (13, 14), (15, 16)]
# Các đoạn xương để vẽ skeleton
SKELETON = [(5, 6), (5, 7), (7, 9), (6, 8), (8, 10), (5, 11), (6, 12), (11, 12),
            (11, 13), (13, 15), (12, 14), (14, 16), (0, 5), (0, 6)]
MIN_VIS = 0.2               # dưới ngưỡng này coi như keypoint không nhìn thấy
FEAT_DIM = NUM_KPT * 3 + 2  # (x, y, conf) cho mỗi điểm + tỉ lệ khung + góc thân

_FLIP_PERM = list(range(NUM_KPT))
for _a, _b in FLIP_PAIRS:
    _FLIP_PERM[_a], _FLIP_PERM[_b] = _b, _a


class Resampler:
    """Lấy mẫu đều theo thời gian: ready(t) trả True khoảng `fps` lần mỗi giây,
    bất kể video gốc là 18, 25 hay 30 fps. Nhờ vậy cửa sổ 30 frame luôn dài ~2 giây
    khi trộn nhiều dataset có fps khác nhau (lấy mỗi n frame thì không đảm bảo được)."""

    def __init__(self, fps):
        self.dt = 1.0 / fps
        self.next_t = None

    def reset(self):
        self.next_t = None

    def ready(self, t):
        if self.next_t is not None and t < self.next_t - 1e-6:
            return False
        if self.next_t is None or t - self.next_t > self.dt:
            self.next_t = t  # frame đầu, hoặc bị trễ nhiều (mất frame): bắt nhịp lại
        self.next_t += self.dt
        return True


def _mid(kxy, kconf, a, b, min_conf):
    """Trung điểm của 2 keypoint; nếu chỉ thấy 1 điểm thì lấy điểm đó."""
    idx = [i for i in (a, b) if kconf[i] >= min_conf]
    if not idx:
        return None
    return kxy[idx].mean(axis=0)


def frame_features(kxy, kconf, box, min_conf=0.3):
    """Tính đặc trưng của 1 người trong 1 frame.

    kxy:   (17, 2) toạ độ pixel của keypoint
    kconf: (17,)   độ tin cậy của từng keypoint
    box:   (x1, y1, x2, y2) bounding box của người
    """
    kxy = np.asarray(kxy, dtype=np.float32)
    kconf = np.asarray(kconf, dtype=np.float32)
    x1, y1, x2, y2 = [float(v) for v in box]
    w = max(x2 - x1, 1.0)
    h = max(y2 - y1, 1.0)

    shoulder = _mid(kxy, kconf, L_SHOULDER, R_SHOULDER, min_conf)
    hip = _mid(kxy, kconf, L_HIP, R_HIP, min_conf)

    torso_len = None
    torso_angle = None
    if shoulder is not None and hip is not None:
        dx, dy = shoulder - hip
        torso_len = float(math.hypot(dx, dy))
        if torso_len > 1e-6:
            # 0 độ = đứng thẳng (vai ở trên hông), 90 độ = nằm ngang,
            # > 90 độ = đầu thấp hơn hông. Trục y của ảnh hướng xuống.
            torso_angle = float(math.degrees(math.atan2(abs(dx), -dy)))

    # Tâm dùng để đo vận tốc rơi: ưu tiên tâm hông, nếu không thấy hông thì dùng tâm bbox
    if hip is not None:
        center = (float(hip[0]), float(hip[1]))
    else:
        center = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)

    return {
        "kxy": kxy,
        "kconf": kconf,
        "box": (x1, y1, x2, y2),
        "box_h": h,
        "aspect": w / h,
        "center": center,
        "torso_len": torso_len,
        "torso_angle": torso_angle,
    }


def is_lying(f, angle_thr=60.0, aspect_thr=1.2):
    """Tư thế nằm: thân nghiêng nhiều so với phương thẳng đứng, hoặc bbox nằm ngang."""
    angle = f["torso_angle"]
    if angle is None:
        return f["aspect"] >= aspect_thr
    return angle >= angle_thr or (f["aspect"] >= aspect_thr and angle >= 0.6 * angle_thr)


def window_tensor(frames):
    """Chuyển 1 cửa sổ frame (đã lấy mẫu đều theo thời gian) thành input cho model.

    Keypoint được trừ đi tâm của frame đầu tiên và chia cho chiều cao bbox lớn nhất
    trong cửa sổ, nên model nhìn thấy cả chuyển động rơi xuống chứ không chỉ tư thế.
    Trả về mảng (T, FEAT_DIM) float32.
    """
    T = len(frames)
    scale = max(f["box_h"] for f in frames)
    origin = np.asarray(frames[0]["center"], dtype=np.float32)
    out = np.zeros((T, FEAT_DIM), dtype=np.float32)
    for i, f in enumerate(frames):
        conf = f["kconf"]
        visible = (conf >= MIN_VIS) & np.any(f["kxy"] != 0, axis=1)
        xy = (f["kxy"] - origin) / scale
        xy[~visible] = 0.0
        out[i, :NUM_KPT * 2] = xy.reshape(-1)
        out[i, NUM_KPT * 2:NUM_KPT * 3] = np.where(visible, conf, 0.0)
        out[i, -2] = min(f["aspect"], 3.0) / 3.0
        # -1 nghĩa là không tính được góc thân (không thấy vai hoặc hông)
        out[i, -1] = f["torso_angle"] / 180.0 if f["torso_angle"] is not None else -1.0
    return out


def augment_window(x, rng):
    """Tăng cường dữ liệu cho 1 cửa sổ (T, FEAT_DIM): lật ngang, co giãn, nhiễu, mất điểm."""
    x = x.copy()
    T = x.shape[0]
    xy = x[:, :NUM_KPT * 2].reshape(T, NUM_KPT, 2)
    conf = x[:, NUM_KPT * 2:NUM_KPT * 3]
    if rng.random() < 0.5:
        xy = xy[:, _FLIP_PERM].copy()
        xy[..., 0] *= -1
        conf = conf[:, _FLIP_PERM]
    visible = conf > 0
    xy = xy * rng.uniform(0.9, 1.1)
    xy = xy + rng.normal(0.0, 0.01, xy.shape) * visible[..., None]
    drop = rng.random((T, NUM_KPT)) < 0.05
    xy[drop] = 0.0
    conf = np.where(drop, 0.0, conf)
    x[:, :NUM_KPT * 2] = xy.reshape(T, -1)
    x[:, NUM_KPT * 2:NUM_KPT * 3] = conf
    return x.astype(np.float32)
