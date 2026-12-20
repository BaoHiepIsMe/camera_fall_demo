"""Gửi cảnh báo té ngã và ảnh khung hình lên SafeNet BE.

Hai bước, theo thứ tự:
  1. POST /internal/cameras/{cameraId}/fall-events  -> BE lưu, đẩy cảnh báo ngay
  2. PUT  /internal/cameras/{cameraId}/fall-events/{fallEventId}/snapshot
     -> BE lưu ảnh vào bucket riêng tư; app xem qua signed URL ngắn hạn

Cảnh báo không bao giờ phải chờ ảnh. Gửi lại dùng đúng clientRequestId nên BE
không tạo trùng. Token lấy từ biến môi trường CAMERA_SERVICE_TOKEN (không nhận
qua tham số dòng lệnh để khỏi lộ trong danh sách tiến trình). Không ghi token
hay ảnh vào log.
"""

from __future__ import annotations

import base64
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger("fall_demo.safenet")

# BE nhận ảnh tối đa 512 KB (sau khi giải base64).
MAX_SNAPSHOT_BYTES = 512 * 1024
REQUEST_TIMEOUT_S = 15
BACKOFF_S = (1, 2, 4, 8, 16, 30)
QUEUE_SIZE = 100


@dataclass(frozen=True)
class FallReport:
    camera_id: str  # UUID camera trong BE
    track_id: int
    confidence: float  # 0..1, xác suất của mô hình
    jpeg: Optional[bytes]
    detected_at: str  # ISO 8601 có múi giờ
    client_request_id: str


class _Rejected(Exception):
    """BE trả lỗi 4xx: gửi lại cũng vô ích."""


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (TypeError, ValueError):
        return False


def shrink_jpeg(jpeg: bytes, limit: int = MAX_SNAPSHOT_BYTES) -> Optional[bytes]:
    """Nén lại cho vừa giới hạn của BE; None nếu không nén nổi."""
    if len(jpeg) <= limit:
        return jpeg
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    for width, quality in ((960, 60), (640, 60), (640, 45), (480, 40)):
        h, w = img.shape[:2]
        if w > width:
            img = cv2.resize(img, (width, int(h * width / w)))
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok and len(buf) <= limit:
            return buf.tobytes()
    return None


class SafeNetReporter:
    """Hàng đợi + một luồng gửi: luồng AI không bao giờ chờ mạng."""

    def __init__(self, api_base: str, token: str, model: str = "fall_gru") -> None:
        if not api_base.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise ValueError("SafeNet API phải là https (hoặc localhost khi thử)")
        if not token:
            raise ValueError("Thiếu CAMERA_SERVICE_TOKEN")
        self.api_base = api_base.rstrip("/")
        self._token = token
        self.model = model
        self._queue: "queue.Queue[FallReport]" = queue.Queue(maxsize=QUEUE_SIZE)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # ---- public -------------------------------------------------------
    def submit(
        self,
        camera_id: str,
        track_id: int,
        confidence: float,
        jpeg: Optional[bytes],
    ) -> bool:
        if not _is_uuid(camera_id):
            log.error("SafeNet camera id không phải UUID, bỏ qua cảnh báo")
            return False
        report = FallReport(
            camera_id=camera_id,
            track_id=max(0, int(track_id)),
            confidence=min(1.0, max(0.0, float(confidence))),
            jpeg=jpeg,
            detected_at=datetime.now(timezone.utc).isoformat(),
            client_request_id=str(uuid.uuid4()),
        )
        try:
            self._queue.put_nowait(report)
            return True
        except queue.Full:
            log.error("Hàng đợi gửi SafeNet đầy, bỏ cảnh báo track %s", track_id)
            return False

    def close(self) -> None:
        self._stop.set()

    # ---- worker -------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                report = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            fall_id = self._with_retry("cảnh báo", lambda: self._post_fall(report))
            if fall_id and report.jpeg:
                image = shrink_jpeg(report.jpeg)
                if image is None:
                    log.warning("Ảnh té ngã quá lớn, chỉ gửi cảnh báo")
                    continue
                self._with_retry(
                    "ảnh", lambda: self._put_snapshot(report.camera_id, fall_id, image)
                )

    def _with_retry(self, what: str, call):
        for attempt, wait in enumerate((0,) + BACKOFF_S):
            if wait and self._stop.wait(wait):
                return None
            try:
                return call()
            except _Rejected as exc:
                log.error("SafeNet từ chối %s: %s", what, exc)
                return None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                log.warning("Gửi %s lên SafeNet lỗi (lần %d): %s", what, attempt + 1, exc)
        log.error("Bỏ cuộc gửi %s lên SafeNet sau %d lần", what, len(BACKOFF_S) + 1)
        return None

    def _post_fall(self, report: FallReport) -> Optional[str]:
        body = {
            "clientRequestId": report.client_request_id,
            "detectedAt": report.detected_at,
            "confidence": round(report.confidence, 4),
            "trackId": report.track_id,
            "model": self.model,
        }
        data = self._request(
            "POST", f"/internal/cameras/{report.camera_id}/fall-events", body
        )
        fall_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(fall_id, str) or not _is_uuid(fall_id):
            raise _Rejected("phản hồi không có id sự kiện")
        log.warning("Đã gửi cảnh báo té ngã lên SafeNet (track %s)", report.track_id)
        return fall_id

    def _put_snapshot(self, camera_id: str, fall_id: str, image: bytes) -> bool:
        self._request(
            "PUT",
            f"/internal/cameras/{camera_id}/fall-events/{fall_id}/snapshot",
            {"imageBase64": base64.b64encode(image).decode("ascii")},
        )
        log.info("Đã gửi ảnh té ngã lên SafeNet (%d KB)", len(image) // 1024)
        return True

    def _request(self, method: str, path: str, body: dict):
        req = urllib.request.Request(
            self.api_base + path,
            data=json.dumps(body).encode("utf-8"),
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:
                payload = json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            code = _error_code(exc)
            if 400 <= exc.code < 500 and exc.code != 429:
                raise _Rejected(f"HTTP {exc.code} {code}") from None
            raise urllib.error.URLError(f"HTTP {exc.code} {code}") from None
        return payload.get("data") if isinstance(payload, dict) else None


def _error_code(exc: "urllib.error.HTTPError") -> str:
    try:
        body = json.loads(exc.read().decode("utf-8"))
        return str(body.get("error", {}).get("code", ""))
    except Exception:  # noqa: BLE001 - chỉ để ghi log
        return ""


def reporter_from_env(api_base: Optional[str], env: dict) -> Optional[SafeNetReporter]:
    """Bật khi có đủ địa chỉ API và token; thiếu thì chạy như cũ (chỉ local)."""
    token = env.get("CAMERA_SERVICE_TOKEN", "")
    if not api_base:
        return None
    if not token:
        log.warning("Có --safenet-api nhưng thiếu CAMERA_SERVICE_TOKEN: không gửi lên SafeNet")
        return None
    return SafeNetReporter(api_base, token)
