"""Demo server: cameras -> YOLO-pose -> heuristic fall detector -> HTTP API.

Starts with NO camera. Add cameras from the app (scan / brand / password), or
pass --source for a quick test with a video file or an RTSP URL:

    python server.py
    python server.py --source video.mp4
    python server.py --source rtsp://user:pass@192.168.1.20:554/stream1

DEMO ONLY. By default there is no authentication; use --token when the server
is reachable from outside your own machine/LAN. Cameras are kept in memory
only: restarting the server forgets them (and their passwords).
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import sys
import threading
import urllib.parse
from pathlib import Path
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional

# RTSP qua TCP: UDP mất gói làm vỡ khung H.264 (lỗi "error while decoding MB").
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2  # noqa: E402
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from camera_setup import (
    BRANDS,
    build_rtsp_url,
    mask_source,
    probe_camera,
    scan_lan,
)
from fall_detector import Detection, FallDetector, FallState
from safenet_reporter import SafeNetReporter, reporter_from_env
from simple_tracker import SimpleTracker

log = logging.getLogger("fall_demo")

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".bmp")
MAX_EVENTS = 50
STATE_COLORS = {
    FallState.NORMAL: (80, 200, 80),
    FallState.CANDIDATE: (0, 165, 255),
    FallState.ALERTED: (0, 0, 255),
}
STATE_LABELS = {
    FallState.NORMAL: "",
    FallState.CANDIDATE: "FALL? (checking)",
    FallState.ALERTED: "SUSPECTED FALL",
}


class Feedback(BaseModel):
    label: str  # "confirmed" | "false_alarm"


class CameraConnect(BaseModel):
    brand: str = "other"
    host: str
    port: Optional[int] = None
    username: Optional[str] = None
    password: str = ""
    path: Optional[str] = None  # overrides the brand's RTSP path


def _parse_source(value: str):
    return int(value) if value.isdigit() else value


class EventStore:
    """Fall events of all cameras, with globally unique ids."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: Deque[dict] = deque(maxlen=MAX_EVENTS)
        self.images: Dict[str, bytes] = {}
        self.next_id = 1

    def add(
        self,
        camera_id: str,
        camera_name: str,
        track_id: int,
        reason: dict,
        jpeg: Optional[bytes],
    ) -> dict:
        with self.lock:
            event_id = str(self.next_id)
            self.next_id += 1
            event = {
                "id": event_id,
                "cameraId": camera_id,
                "cameraName": camera_name,
                "time": datetime.now(timezone.utc).isoformat(),
                "trackId": track_id,
                "reason": reason,
                "label": None,
            }
            if len(self.events) == MAX_EVENTS:
                self.images.pop(self.events[0]["id"], None)
            self.events.append(event)
            if jpeg:
                self.images[event_id] = jpeg
        log.warning("Suspected fall event %s (camera %s)", event_id, camera_name)
        return event

    def list(self, after: int = 0) -> List[dict]:
        with self.lock:
            return [e for e in self.events if int(e["id"]) > after]

    def image(self, event_id: str) -> Optional[bytes]:
        with self.lock:
            return self.images.get(event_id)

    def set_label(self, event_id: str, label: str) -> Optional[dict]:
        with self.lock:
            for e in self.events:
                if e["id"] == event_id:
                    e["label"] = label
                    return dict(e)
        return None


class Engine:
    """One camera: capture + inference thread and its live state."""

    def __init__(
        self,
        camera_id: str,
        name: str,
        host: str,
        source,
        args: argparse.Namespace,
        store: EventStore,
    ) -> None:
        self.camera_id = camera_id
        self.name = name
        self.host = host
        self.source = source
        self.args = args
        self.store = store
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.latest_jpeg: Optional[bytes] = None
        self.last_frame_time = 0.0
        self.fps = 0.0
        self.people = 0
        self.states: Dict[int, str] = {}
        self.source_ok = False
        # Đặt bởi CameraManager khi camera này ứng với một camera trong SafeNet.
        self.reporter: Optional[SafeNetReporter] = None
        self.safenet_camera_id = ""
        self.thread = threading.Thread(target=self._run, daemon=True)

    # ---- public helpers -------------------------------------------------
    def start(self) -> None:
        self.thread.start()

    def shutdown(self) -> None:
        self.stop.set()

    def wait_ready(self, timeout: float) -> bool:
        """True once a frame was read from the source."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.source_ok:
                return True
            time.sleep(0.2)
        return False

    def worst_state(self) -> str:
        values = set(self.states.values())
        if FallState.ALERTED.value in values:
            return FallState.ALERTED.value
        if FallState.CANDIDATE.value in values:
            return FallState.CANDIDATE.value
        return FallState.NORMAL.value

    def info(self) -> dict:
        with self.lock:
            age = time.time() - self.last_frame_time if self.last_frame_time else None
            return {
                "id": self.camera_id,
                "name": self.name,
                "host": self.host,
                "sourceOk": self.source_ok,
                "fps": round(self.fps, 1),
                "people": self.people,
                "state": self.worst_state(),
                "lastFrameAgeSeconds": None if age is None else round(age, 1),
            }

    def add_event(self, track_id: int, reason: dict, jpeg: Optional[bytes]) -> dict:
        event = self.store.add(self.camera_id, self.name, track_id, reason, jpeg)
        # Chỉ sự kiện có xác suất của mô hình mới lên SafeNet (BE bắt buộc
        # confidence); detector legacy và nút thử thủ công không có.
        confidence = reason.get("confidence")
        if self.reporter and self.safenet_camera_id:
            if isinstance(confidence, (int, float)):
                self.reporter.submit(self.safenet_camera_id, track_id, confidence, jpeg)
            else:
                log.info("Sự kiện không có confidence, không gửi lên SafeNet")
        return event

    # ---- worker ---------------------------------------------------------
    def _open(self) -> Optional[cv2.VideoCapture]:
        cap = cv2.VideoCapture(self.source)
        if not cap.isOpened():
            return None
        is_live = isinstance(self.source, int) or not os.path.isfile(str(self.source))
        # Nguồn live: AI chậm hơn camera thì khung dồn lại gây trễ. Chỉ lấy khung mới nhất.
        return LatestFrameReader(cap) if is_live else cap

    def _run(self) -> None:
        import torch
        from ultralytics import YOLO

        device = "0" if torch.cuda.is_available() else "cpu"
        gru = None
        if self.args.detector == "gru":
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from fall_detection.detector import FallDetector as GruFallDetector

            alerts = Path(__file__).resolve().parent.parent / "alerts"
            gru = GruFallDetector(device=device, save_dir=str(alerts),
                                  camera_name=self.name, debug_log=self.args.debug_log)
            model = None
        else:
            model = YOLO(self.args.model)
        detector = FallDetector()
        tracker = SimpleTracker()

        src = self.source
        is_image = isinstance(src, str) and src.lower().endswith(IMAGE_EXT)
        static_frame = cv2.imread(src) if is_image else None
        is_file = isinstance(src, str) and not is_image and os.path.isfile(src)
        cap: Optional[cv2.VideoCapture] = None
        frame_interval = 0.0
        fps_window: Deque[float] = deque(maxlen=30)

        while not self.stop.is_set():
            loop_start = time.monotonic()
            if is_image:
                frame = static_frame.copy() if static_frame is not None else None
                time.sleep(0.1)
            else:
                if cap is None:
                    cap = self._open()
                    if cap is None:
                        self.source_ok = False
                        log.warning(
                            "Cannot open %s, retrying", mask_source(self.source)
                        )
                        self.stop.wait(2.0)
                        continue
                    file_fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
                    frame_interval = 1.0 / file_fps if is_file and file_fps > 1 else 0.0
                ok, frame = cap.read()
                if not ok:
                    if is_file:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)  # loop the video
                        continue
                    cap.release()
                    cap = None
                    self.source_ok = False
                    self.stop.wait(1.0)
                    continue
            if frame is None:
                self.source_ok = False
                self.stop.wait(1.0)
                continue

            if gru is not None:
                # GRU + luật (fall_detection/): tự vẽ khung, skeleton, trạng thái, FPS.
                now = time.monotonic()
                annotated, gru_events = gru.process(frame, now)
                self.fps = gru.fps
                n_people = gru.last_persons
                gru_states = gru.states
                fall_events = []
                # TRẠNG THÁI cho app: SUSPECT -> candidate, FALLEN -> alerted
                states = {
                    k: {"NORMAL": FallState.NORMAL, "SUSPECT": FallState.CANDIDATE,
                        "FALLEN": FallState.ALERTED}[v]
                    for k, v in gru_states.items()
                }
                gru_fall_ids = [tid for tid, ev in gru_events if ev == "FALL"]
            else:
                result = model.predict(
                    frame,
                    conf=self.args.conf,
                    imgsz=self.args.imgsz,
                    device=device,
                    classes=[0],
                    verbose=False,
                )[0]
                annotated = result.plot(conf=False, labels=False)

                detections: List[Detection] = []
                boxes = result.boxes
                if boxes is not None and len(boxes) and result.keypoints is not None:
                    xyxy = boxes.xyxy.cpu().numpy()
                    kpts = result.keypoints.data.cpu().numpy()  # (N, 17, 3)
                    box_list = [tuple(float(v) for v in b) for b in xyxy]
                    ids = tracker.update(box_list)
                    for tid, box, kp in zip(ids, box_list, kpts):
                        detections.append(
                            Detection(tid, box, [tuple(float(v) for v in k) for k in kp])
                        )
                else:
                    tracker.update([])

                now = time.monotonic()
                fall_events = detector.update(now, detections)
                states = detector.states()
                n_people = len(detections)
                gru_fall_ids = []

                for det in detections:
                    st = states.get(det.track_id, FallState.NORMAL)
                    x1, y1, x2, y2 = (int(v) for v in det.bbox)
                    color = STATE_COLORS[st]
                    cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
                    label = f"#{det.track_id} {STATE_LABELS[st]}".strip()
                    cv2.putText(
                        annotated, label, (x1, max(y1 - 6, 14)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2, cv2.LINE_AA,
                    )

                fps_window.append(now)
                if len(fps_window) > 1:
                    span = fps_window[-1] - fps_window[0]
                    self.fps = (len(fps_window) - 1) / span if span > 0 else 0.0
                cv2.putText(
                    annotated,
                    f"people: {len(detections)}  fps: {self.fps:.1f}",
                    (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA,
                )

            h, w = annotated.shape[:2]
            if w > self.args.max_width:
                scale = self.args.max_width / w
                annotated = cv2.resize(annotated, (self.args.max_width, int(h * scale)))
            ok, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 70])
            jpeg = buf.tobytes() if ok else None

            with self.lock:
                if jpeg:
                    self.latest_jpeg = jpeg
                    self.source_ok = True  # a frame is now available to clients
                self.last_frame_time = time.time()
                self.people = n_people
                self.states = {k: v.value for k, v in states.items()}

            for tid in gru_fall_ids:
                reason = {"model": "fall_gru"}
                prob = getattr(gru.tracks.get(tid), "prob", None)
                if isinstance(prob, (int, float)):
                    reason["confidence"] = round(float(prob), 4)
                self.add_event(tid, reason, jpeg)
            for ev in fall_events:
                self.add_event(
                    ev.track_id,
                    {
                        "torsoAngleDeg": None if ev.torso_angle is None else round(ev.torso_angle, 1),
                        "dropRatio": round(ev.drop_ratio, 2),
                        "transitionSeconds": round(ev.transition_s, 2),
                    },
                    jpeg,
                )

            if frame_interval:
                remaining = frame_interval - (time.monotonic() - loop_start)
                if remaining > 0:
                    time.sleep(remaining)

        if cap is not None:
            cap.release()


class LatestFrameReader:
    """Đọc nguồn live liên tục trong thread riêng, chỉ giữ khung mới nhất.

    read() trả khung mới hơn lần đọc trước; khung cũ bị bỏ nên độ trễ không cộng dồn
    khi AI xử lý chậm hơn FPS của camera.
    """

    def __init__(self, cap: cv2.VideoCapture) -> None:
        self._cap = cap
        self._cond = threading.Condition()
        self._frame = None
        self._seq = 0
        self._read_seq = 0
        self._ok = True
        self._stop = threading.Event()
        self.dropped = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            ok, frame = self._cap.read()
            with self._cond:
                if not ok:
                    self._ok = False
                    self._cond.notify_all()
                    return
                if self._seq > self._read_seq:
                    self.dropped += 1
                self._frame = frame
                self._seq += 1
                self._cond.notify_all()

    def get(self, prop: int) -> float:
        return self._cap.get(prop)

    def set(self, prop: int, value: float) -> bool:
        return self._cap.set(prop, value)

    def read(self, timeout: float = 5.0):
        with self._cond:
            if not self._cond.wait_for(lambda: self._seq > self._read_seq or not self._ok, timeout):
                return False, None
            if self._seq <= self._read_seq:
                return False, None
            self._read_seq = self._seq
            return True, self._frame

    def release(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)
        self._cap.release()


class CameraManager:
    """The cameras currently connected (in memory only)."""

    def __init__(
        self, args: argparse.Namespace, reporter: Optional[SafeNetReporter] = None
    ) -> None:
        self.args = args
        self.reporter = reporter
        self.store = EventStore()
        self.lock = threading.Lock()
        self.engines: Dict[str, Engine] = {}
        self._next = 1

    def add(
        self, name: str, host: str, source, safenet_camera_id: str = ""
    ) -> Engine:
        with self.lock:
            cid = str(self._next)
            self._next += 1
        engine = Engine(cid, name, host, source, self.args, self.store)
        if self.reporter and safenet_camera_id:
            engine.reporter = self.reporter
            engine.safenet_camera_id = safenet_camera_id
        engine.start()
        return engine

    def register(self, engine: Engine) -> None:
        with self.lock:
            self.engines[engine.camera_id] = engine

    def get(self, camera_id: str) -> Optional[Engine]:
        with self.lock:
            return self.engines.get(camera_id)

    def find_host(self, host: str) -> Optional[Engine]:
        with self.lock:
            return next((e for e in self.engines.values() if e.host == host), None)

    def remove(self, camera_id: str) -> bool:
        with self.lock:
            engine = self.engines.pop(camera_id, None)
        if engine is None:
            return False
        engine.shutdown()
        return True

    def list(self) -> List[Engine]:
        with self.lock:
            return list(self.engines.values())

    def shutdown(self) -> None:
        for e in self.list():
            e.shutdown()


class SafeNetCameraSync:
    """Chạy AI trên mọi camera SafeNet đang bật phát hiện té ngã.

    Đọc danh sách camera từ API SafeNet định kỳ; mỗi camera bật phát hiện té
    ngã có một Engine đọc luồng MediaMTX `<media_rtsp>/<cameraId>` (gateway
    đẩy lên). Tắt phát hiện hoặc gỡ camera trong app thì Engine dừng.
    MediaMTX hỏi API SafeNet khi đọc: user `gateway`, mật khẩu = token dịch vụ.
    """

    MEDIA_USER = "gateway"

    def __init__(self, manager: "CameraManager", api, media_rtsp: str, token: str,
                 refresh_seconds: float = 30.0) -> None:
        self.manager = manager
        self.api = api
        self.refresh = refresh_seconds
        base = urllib.parse.urlsplit(media_rtsp.rstrip("/"))
        auth = f"{self.MEDIA_USER}:{urllib.parse.quote(token, safe='')}@"
        self._base = f"{base.scheme}://{auth}{base.netloc}{base.path}"
        self._engines: Dict[str, str] = {}  # SafeNet cameraId -> engine id
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="safenet-sync", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()

    def sync_once(self) -> bool:
        try:
            rows = self.api.registrations()
        except Exception as exc:  # noqa: BLE001 - mạng/HTTP: thử lại lần sau
            log.warning("Không đọc được danh sách camera SafeNet: %s", exc.__class__.__name__)
            return False
        wanted = {r.camera_id: r for r in rows.values() if r.fall_detection}
        for camera_id, engine_id in list(self._engines.items()):
            if camera_id not in wanted:
                self.manager.remove(engine_id)
                del self._engines[camera_id]
                log.info("Dừng AI cho camera %s", camera_id)
        for camera_id, reg in wanted.items():
            if camera_id in self._engines:
                continue
            source = f"{self._base}/{urllib.parse.quote(reg.stream_path, safe='')}"
            engine = self.manager.add(f"SafeNet {camera_id[:8]}", "", source, camera_id)
            self.manager.register(engine)
            self._engines[camera_id] = engine.camera_id
            log.info("Chạy AI cho camera %s", camera_id)
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sync_once()
            self._stop.wait(self.refresh)


def create_app(args: argparse.Namespace) -> FastAPI:
    reporter = reporter_from_env(args.safenet_api, dict(os.environ))
    manager = CameraManager(args, reporter)
    sync: Optional[SafeNetCameraSync] = None
    if reporter and args.safenet_media_rtsp:
        from safenet_gateway import SafeNetApi

        token = os.environ.get("CAMERA_SERVICE_TOKEN", "")
        sync = SafeNetCameraSync(manager, SafeNetApi(args.safenet_api, token), args.safenet_media_rtsp, token)
    elif reporter and not args.safenet_camera_id:
        log.warning("Thiếu --safenet-camera-id hoặc --safenet-media-rtsp: cảnh báo chỉ lưu ở máy này")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if args.source:
            source = _parse_source(args.source)
            engine = manager.add("Nguồn thử", "", source, args.safenet_camera_id)
            manager.register(engine)
        if sync:
            sync.start()
        yield
        if sync:
            sync.close()
        manager.shutdown()
        if reporter:
            reporter.close()

    app = FastAPI(title="SafeNet fall-detection demo", lifespan=lifespan)
    app.state.manager = manager

    def require_token(
        x_token: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ) -> None:
        if args.token and (x_token or token) != args.token:
            raise HTTPException(status_code=401, detail="Invalid token")

    auth = [Depends(require_token)]
    no_cache = {"Cache-Control": "no-store"}
    connect_lock = threading.Lock()

    def engine_or_404(camera_id: str) -> Engine:
        engine = manager.get(camera_id)
        if engine is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        return engine

    @app.get("/health")
    def health():
        return {
            "ok": True,
            "model": args.model,
            "cameras": len(manager.list()),
            "tokenRequired": bool(args.token),
        }

    @app.get("/brands", dependencies=auth)
    def brands():
        return {
            "brands": [
                {
                    "id": b.id,
                    "name": b.name,
                    "username": b.username,
                    "port": b.port,
                    "path": b.paths[0],
                    "passwordHint": b.password_hint,
                    "verified": b.verified,
                }
                for b in BRANDS.values()
            ]
        }

    @app.get("/discover", dependencies=auth)
    def discover():
        """Scan this machine's LAN for devices that look like IP cameras."""
        found = scan_lan()
        connected = {e.host for e in manager.list()}
        return {
            "cameras": [
                {
                    "ip": c.ip,
                    "brandId": c.brand_id,
                    "brandName": c.brand_name,
                    "ports": c.ports,
                    "evidence": c.evidence,
                    "connected": c.ip in connected,
                }
                for c in found
            ]
        }

    # ---- cameras --------------------------------------------------------
    @app.get("/cameras", dependencies=auth)
    def cameras():
        return {"cameras": [e.info() for e in manager.list()]}

    @app.post("/cameras/connect", dependencies=auth)
    def camera_connect(body: CameraConnect):
        """Log in to a camera, and start analysing it if the login works."""
        brand = BRANDS.get(body.brand)
        if brand is None:
            raise HTTPException(status_code=422, detail="Unknown brand")
        try:
            ip = ipaddress.ip_address(body.host.strip())
        except ValueError:
            raise HTTPException(status_code=422, detail="host must be an IP address")
        if not (ip.is_private or ip.is_link_local):
            raise HTTPException(status_code=422, detail="Only local network addresses")
        host = str(ip)
        port = body.port or brand.port
        username = brand.username if body.username is None else body.username
        paths = [body.path] if body.path else list(brand.paths)

        with connect_lock:
            if manager.find_host(host) is not None:
                return {
                    "ok": False,
                    "code": "duplicate",
                    "message": "Camera này đã được kết nối rồi.",
                }
            result = probe_camera(host, port, paths, username, body.password)
            if not result.ok:
                return {"ok": False, "code": result.code, "message": result.message}
            url = build_rtsp_url(host, port, result.path, username, body.password)
            engine = manager.add(f"{brand.name} {host}", host, url)
            if not engine.wait_ready(15.0):
                engine.shutdown()
                return {
                    "ok": False,
                    "code": "no_video",
                    "message": "Đăng nhập được nhưng không đọc được hình. Camera có "
                    "thể dùng chuẩn nén hoặc luồng không tương thích.",
                }
            manager.register(engine)
        return {
            "ok": True,
            "code": "ok",
            "message": "Đã kết nối camera.",
            "camera": engine.info(),
        }

    @app.delete("/cameras/{camera_id}", dependencies=auth)
    def camera_delete(camera_id: str):
        if not manager.remove(camera_id):
            raise HTTPException(status_code=404, detail="Camera not found")
        return {"ok": True}

    @app.get("/cameras/{camera_id}/snapshot.jpg", dependencies=auth)
    def snapshot(camera_id: str):
        engine = engine_or_404(camera_id)
        with engine.lock:
            jpeg = engine.latest_jpeg
        if jpeg is None:
            raise HTTPException(status_code=503, detail="No frame yet")
        return Response(jpeg, media_type="image/jpeg", headers=no_cache)

    @app.get("/cameras/{camera_id}/stream.mjpg", dependencies=auth)
    def stream(camera_id: str):
        engine = engine_or_404(camera_id)

        def gen():
            last = None
            while not engine.stop.is_set():
                with engine.lock:
                    jpeg = engine.latest_jpeg
                if jpeg is not None and jpeg is not last:
                    last = jpeg
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpeg)).encode()
                        + b"\r\n\r\n"
                        + jpeg
                        + b"\r\n"
                    )
                time.sleep(0.03)

        return StreamingResponse(
            gen(), media_type="multipart/x-mixed-replace; boundary=frame", headers=no_cache
        )

    @app.post("/cameras/{camera_id}/debug/trigger", dependencies=auth)
    def debug_trigger(camera_id: str):
        """Create a fake event from the current frame to test the app alert flow."""
        engine = engine_or_404(camera_id)
        with engine.lock:
            jpeg = engine.latest_jpeg
        return engine.add_event(0, {"manualTest": True}, jpeg)

    # ---- events (all cameras) ------------------------------------------
    @app.get("/events", dependencies=auth)
    def events(after: int = 0):
        return {"events": manager.store.list(after)}

    @app.get("/events/{event_id}/image.jpg", dependencies=auth)
    def event_image(event_id: str):
        jpeg = manager.store.image(event_id)
        if jpeg is None:
            raise HTTPException(status_code=404, detail="No image")
        return Response(jpeg, media_type="image/jpeg", headers=no_cache)

    @app.post("/events/{event_id}/feedback", dependencies=auth)
    def feedback(event_id: str, body: Feedback):
        if body.label not in ("confirmed", "false_alarm"):
            raise HTTPException(status_code=422, detail="label must be confirmed|false_alarm")
        event = manager.store.set_label(event_id, body.label)
        if event is None:
            raise HTTPException(status_code=404, detail="Event not found")
        return event

    return app


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument(
        "--source",
        default="",
        help="optional test source: video file, image or RTSP URL (default: none)",
    )
    p.add_argument("--model", default="yolov8n-pose.pt", help="YOLO pose weights (detector legacy)")
    p.add_argument("--detector", choices=["gru", "legacy"], default="gru",
                   help="gru = fall_detection/ (GRU + luật); legacy = heuristic cũ")
    p.add_argument("--debug-log", default=None, dest="debug_log",
                   help="CSV mỗi frame mỗi track: t, track_id, prob, state, speed, lying (chỉ gru)")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--token", default=os.environ.get("DEMO_TOKEN", ""), help="optional shared token")
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--conf", type=float, default=0.4)
    p.add_argument("--max-width", type=int, default=960, dest="max_width")
    p.add_argument(
        "--safenet-api",
        default=os.environ.get("SAFENET_API_URL", ""),
        dest="safenet_api",
        help="SafeNet BE, ví dụ https://<host>/api/v1. Token đọc từ biến môi trường\n"
        "CAMERA_SERVICE_TOKEN. Bỏ trống: không gửi cảnh báo lên SafeNet.",
    )
    p.add_argument(
        "--safenet-camera-id",
        default=os.environ.get("SAFENET_CAMERA_ID", ""),
        dest="safenet_camera_id",
        help="UUID camera trong SafeNet ứng với --source",
    )
    p.add_argument(
        "--safenet-media-rtsp",
        default=os.environ.get("SAFENET_MEDIA_RTSP", ""),
        dest="safenet_media_rtsp",
        help="MediaMTX của gateway, ví dụ rtsp://127.0.0.1:8554. Đặt thì tự chạy AI\n"
        "trên mọi camera SafeNet bật phát hiện té ngã (cần --safenet-api).",
    )
    return p.parse_args()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cli = parse_args()
    uvicorn.run(create_app(cli), host=cli.host, port=cli.port, log_level="warning")
