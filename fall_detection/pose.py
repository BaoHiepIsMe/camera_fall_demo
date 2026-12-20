"""Ước lượng tư thế người bằng Ultralytics YOLO26-pose (17 keypoint COCO, nhiều người)."""
import numpy as np
from ultralytics import YOLO


class PoseEstimator:
    def __init__(self, weights="yolo26n-pose.pt", conf=0.3, imgsz=640, device=None):
        # Lần chạy đầu, ultralytics tự tải file weights về
        self.model = YOLO(weights)
        self.conf = conf
        self.imgsz = imgsz
        self.device = device

    @staticmethod
    def _parse(result):
        if result.boxes is None or len(result.boxes) == 0 or result.keypoints is None:
            return []
        boxes = result.boxes.xyxy.cpu().numpy()
        if result.boxes.id is not None:
            ids = result.boxes.id.int().cpu().numpy()
        else:
            # Tracker chưa gán ID (vd. frame đầu): dùng ID âm tạm thời
            ids = -1 - np.arange(len(boxes))
        kxy = result.keypoints.xy.cpu().numpy()
        if result.keypoints.conf is not None:
            kconf = result.keypoints.conf.cpu().numpy()
        else:
            kconf = np.ones(kxy.shape[:2], dtype=np.float32)
        return [
            {"id": int(i), "box": b, "kxy": k, "kconf": c}
            for i, b, k, c in zip(ids, boxes, kxy, kconf)
        ]

    def detect(self, frame):
        """Phát hiện người trong 1 ảnh, không theo dõi ID (dùng khi trích dataset)."""
        r = self.model.predict(frame, conf=self.conf, imgsz=self.imgsz,
                               device=self.device, verbose=False)[0]
        return self._parse(r)

    def track(self, frame):
        """Phát hiện + theo dõi ID từng người qua các frame (dùng khi chạy thời gian thực)."""
        r = self.model.track(frame, persist=True, conf=self.conf, imgsz=self.imgsz,
                             device=self.device, tracker="bytetrack.yaml", verbose=False)[0]
        return self._parse(r)
