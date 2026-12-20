"""Bộ phát hiện ngã theo luật, có máy trạng thái NORMAL -> SUSPECT -> FALLEN.

Ý tưởng:
  1. Phát hiện "cú rơi": tâm hông đi xuống nhanh (đo theo số lần chiều dài thân / giây,
     nên không phụ thuộc người đứng xa hay gần camera).
     Khi dùng model GRU, cú rơi do model báo (tham số trigger), thay cho luật vận tốc.
  2. Ngay sau cú rơi (trong drop_window giây) người ở tư thế "đã xuống thấp" -> SUSPECT.
     "Đã xuống thấp" = nằm (thân nghiêng / bbox nằm ngang), hoặc (nếu low_ratio > 0)
     chiều cao bbox còn dưới low_ratio lần chiều cao lúc đứng. Dấu hiệu thứ hai bắt được
     người nằm dọc theo hướng nhìn của camera: ảnh 2D trông thân vẫn "thẳng" nhưng thấp hẳn.
  3. Vẫn ở dưới thấp thêm confirm_s giây -> FALLEN, phát sự kiện "FALL" đúng 1 lần.
     Frame không thấy người trong lúc SUSPECT (bị che, pose bỏ sót người nằm) vẫn được tính
     là còn ở dưới: gọi update_missing().
  4. Đứng/ngồi dậy liên tục recover_s giây -> NORMAL, phát sự kiện "RECOVERED".

Nhờ bước 2-3 mà ngồi xuống nhanh (thân vẫn thẳng) hay nằm xuống giường chậm rãi
(không có cú rơi) đều không bị báo ngã.
"""
import math
from collections import deque

from features import is_lying

NORMAL, SUSPECT, FALLEN = "NORMAL", "SUSPECT", "FALLEN"


class FallRuleDetector:
    def __init__(self, speed_thr=1.5, speed_window=0.4, drop_window=1.5,
                 confirm_s=2.0, recover_s=2.0, angle_thr=60.0, aspect_thr=1.2, low_ratio=0.0):
        self.speed_thr = speed_thr        # ngưỡng vận tốc rơi (chiều dài thân / giây)
        self.speed_window = speed_window  # khoảng thời gian để đo vận tốc (giây)
        self.drop_window = drop_window    # cú rơi và tư thế nằm phải cách nhau tối đa bao lâu
        self.confirm_s = confirm_s        # ở dưới thấp bao lâu sau cú rơi thì xác nhận ngã
        self.recover_s = recover_s        # đứng dậy bao lâu thì coi là đã ổn
        self.angle_thr = angle_thr
        self.aspect_thr = aspect_thr
        self.low_ratio = low_ratio        # 0 = tắt dấu hiệu "bbox thấp hẳn so với lúc đứng"

        self.state = NORMAL
        self.hist = deque()               # (t, tâm_y)
        self.torso_ref = None             # chiều dài thân khi đứng thẳng (pixel)
        self.height_ref = None            # chiều cao bbox khi đứng thẳng (pixel)
        self.last_drop_t = -math.inf
        self.suspect_t = None
        self.upright_since = None
        self.last = {}                    # thông tin frame gần nhất, để hiển thị / debug

    def _update_refs(self, f, down):
        if f["torso_len"] and f["torso_angle"] is not None and f["torso_angle"] < 30:
            if self.torso_ref is None:
                self.torso_ref = f["torso_len"]
            else:
                self.torso_ref = 0.9 * self.torso_ref + 0.1 * f["torso_len"]
            if f["aspect"] < 0.8 and not down and self.state == NORMAL:  # dáng đứng: chiều cao tham chiếu
                if self.height_ref is None:
                    self.height_ref = f["box_h"]
                else:
                    self.height_ref = 0.9 * self.height_ref + 0.1 * f["box_h"]

    def _ref_len(self, f):
        if self.torso_ref:
            return self.torso_ref
        return 0.3 * f["box_h"]  # chưa thấy người đứng thẳng: ước lượng thân ~30% chiều cao bbox

    def _downward_speed(self, t, f):
        cy = f["center"][1]
        self.hist.append((t, cy))
        while self.hist and t - self.hist[0][0] > self.speed_window:
            self.hist.popleft()
        t0, y0 = self.hist[0]
        if t - t0 < 0.5 * self.speed_window:
            return 0.0
        # Dương = đi xuống (trục y của ảnh hướng xuống)
        return (cy - y0) / (t - t0) / self._ref_len(f)

    def is_down(self, f):
        """Người đang ở dưới thấp: nằm, hoặc bbox thấp hẳn so với lúc đứng (nếu bật low_ratio)."""
        if is_lying(f, self.angle_thr, self.aspect_thr):
            return True
        return bool(self.low_ratio > 0 and self.height_ref and f["box_h"] < self.low_ratio * self.height_ref)

    def update(self, t, f, trigger=None):
        """Cập nhật với 1 frame có thấy người.

        t: thời gian tính bằng giây (time.monotonic() hoặc frame_idx / fps).
        f: dict từ features.frame_features.
        trigger: None = dùng luật vận tốc; True/False = kết quả "đang ngã" từ model.
        Trả về (state, event) với event là None, "FALL" hoặc "RECOVERED".
        """
        down = self.is_down(f)  # so với chiều cao tham chiếu trước khi cập nhật
        self._update_refs(f, down)
        speed = self._downward_speed(t, f)
        drop = speed >= self.speed_thr if trigger is None else bool(trigger)
        if drop:
            self.last_drop_t = t

        if down:
            self.upright_since = None
        elif self.upright_since is None:
            self.upright_since = t
        upright_for = 0.0 if self.upright_since is None else t - self.upright_since

        event = None
        if self.state == NORMAL:
            if down and t - self.last_drop_t <= self.drop_window:
                self.state, self.suspect_t = SUSPECT, t
        elif self.state == SUSPECT:
            if not down and upright_for >= 0.5:
                self.state = NORMAL
            elif down and t - self.suspect_t >= self.confirm_s:
                self.state, event = FALLEN, "FALL"
        elif self.state == FALLEN:
            if upright_for >= self.recover_s:
                self.state, event = NORMAL, "RECOVERED"

        self.last = {"speed": speed, "drop": drop, "lying": down}
        return self.state, event

    def update_missing(self, t):
        """Gọi ở frame không thấy người này. Đang SUSPECT mà mất dấu đủ lâu thì vẫn xác nhận ngã:
        người vừa ngã hay bị đồ vật che, hoặc nằm ở tư thế mà model pose bỏ sót.
        Hàm này không bao giờ tự bắt đầu SUSPECT."""
        if self.state == SUSPECT and t - self.suspect_t >= self.confirm_s:
            self.state = FALLEN
            return self.state, "FALL"
        return self.state, None
