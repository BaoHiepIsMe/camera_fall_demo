"""Chạy FallDetector độc lập trên webcam / RTSP / file video.

  python -m fall_detection.run --source 0
  python -m fall_detection.run --source fall01.mp4 --no-show --debug-log debug.csv
Bấm q để thoát.
"""
import argparse
import sys
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fall_detection.detector import FallDetector  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="0")
    ap.add_argument("--model", default=None, help="mặc định: models/fall_gru.onnx")
    ap.add_argument("--device", default=None)
    ap.add_argument("--save-dir", default="alerts")
    ap.add_argument("--camera-name", default="camera-1")
    ap.add_argument("--debug-log", default=None, help="CSV: t, track_id, prob, state, speed, lying")
    ap.add_argument("--skeleton-only", action="store_true")
    ap.add_argument("--no-show", action="store_true")
    args = ap.parse_args()

    src = args.source
    is_file = not src.isdigit() and not src.lower().startswith(("rtsp://", "rtmp://", "http://", "https://"))
    det = FallDetector(args.model, args.device, args.save_dir, args.debug_log, args.camera_name)
    cap = cv2.VideoCapture(int(src) if src.isdigit() else src)
    if not cap.isOpened():
        raise SystemExit(f"Không mở được nguồn video: {src}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    idx, n_fall, fps_sum, fps_n = 0, 0, 0.0, 0
    while True:
        ok, frame = cap.read()
        if not ok:
            if is_file:
                break
            print("Mất tín hiệu camera, thử kết nối lại...")
            cap.release()
            time.sleep(1.0)
            cap = cv2.VideoCapture(int(src) if src.isdigit() else src)
            continue
        t = idx / src_fps if is_file else time.monotonic()
        idx += 1
        canvas, events = det.process(frame, t, args.skeleton_only)
        n_fall += sum(1 for _, e in events if e == "FALL")
        if det.fps:
            fps_sum += det.fps
            fps_n += 1
        if not args.no_show:
            cv2.imshow("Fall detection", canvas)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    cap.release()
    if not args.no_show:
        cv2.destroyAllWindows()
    det.close()
    print(f"Xong: {idx} frame, {n_fall} lần FALL, FPS trung bình {fps_sum / max(fps_n, 1):.1f}")


if __name__ == "__main__":
    main()
