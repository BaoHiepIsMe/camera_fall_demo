# SafeNet Fall Demo

Demo A-Z: camera -> **YOLOv8-pose** (pre-trained, COCO keypoints) -> **heuristic
fall detector** -> alert in a Flutter app. It is a standalone demo living in
`demo/`; it is not part of the SafeNet product app and does not use the SafeNet
backend.

```
Camera / webcam / video / RTSP
        |
 server/server.py   (Python: YOLO-pose + tracker + fall rules + HTTP API)
        |  HTTP: snapshot.jpg, status, events, feedback
 Flutter app        (live view, "suspected fall" alert, confirm / false alarm)
```

The fall logic is a **demo heuristic, not a trained fall model**. It reports
"suspected fall" (see `server/fall_detector.py`):

1. A person goes from upright to lying (torso angle from vertical) in <= 1 s
   and the hips drop >= 25% of the standing height.
2. They stay lying for >= 2 s. Getting up earlier cancels it.
3. Lying down slowly (sofa), sitting down or bending over do not alert.

Known limits: a fall toward/away from the camera foreshortens the torso, heavy
occlusion hides keypoints, and the thresholds are untuned guesses. Tune them in
`FallConfig` using your own recordings.

## 1. Run the server

Python 3.10+. Needs: `ultralytics`, `opencv-python`, `fastapi`, `uvicorn`
(`pip install -r server/requirements.txt`).

```powershell
cd demo/camera_fall_demo/server
python server.py --source 0                        # webcam
python server.py --source C:\videos\fall.mp4       # video file (looped)
python server.py --source rtsp://user:pass@192.168.1.20:554/stream1
```

First run downloads `yolov8n-pose.pt` (about 6.5 MB) next to `server.py`.

Notes:

- If `torch` and `torchvision` versions do not match you get
  `operator torchvision::nms does not exist`. This repo's machine hit that;
  the fix used was a venv that reuses the system packages and pins a matching
  torchvision:
  `python -m venv .venv --system-site-packages` then
  `.venv\Scripts\python -m pip install --no-deps torchvision==0.23.0`
  (for torch 2.8.0), and run the server with `.venv\Scripts\python`.
- Inference runs on CPU unless a CUDA build of torch is installed
  (about 20 fps on a webcam with the nano model on this machine's CPU).
- `--token SECRET` (or env `DEMO_TOKEN`) requires header `X-Token` on every
  endpoint except `/health`. The server listens on `0.0.0.0`: use a token
  whenever others can reach it. Do not expose it to the Internet as-is.

Check it works: open `http://localhost:8000/stream.mjpg` in a browser. You
should see the skeleton overlay. Other endpoints: `/health`, `/status`,
`/snapshot.jpg`, `/events`, `/events/{id}/image.jpg`,
`POST /events/{id}/feedback`, `POST /debug/trigger`.

## 2. Run the app

```powershell
cd demo/camera_fall_demo
flutter run -d <device>      # flutter devices lists them
```

Server address to enter:

| Where the app runs | Address |
|---|---|
| Real phone on the same Wi-Fi | `http://<PC IP>:8000` (`ipconfig` to find it) |
| Android emulator | `http://10.0.2.2:8000` |
| Windows desktop | `http://localhost:8000` |

Windows may ask to allow Python through the firewall for phone access: allow it
on the private network.

In the app: connect, watch the live view (about 4 fps, polled snapshots), press
**Giả lập cảnh báo** to test the alert dialog without falling, or fall in front
of the camera for a real event. Answer **Đúng** / **Không phải té ngã** to record
feedback on the server.

## 3. Test a fall safely

Do not fall for real on a hard floor. Use a mattress or mat, or play a video of
someone falling (`--source video.mp4`). Place the camera 2-3 m away so the whole
body is visible.

## Tests

```powershell
cd server;  python -m unittest -v                 # detector + tracker (synthetic skeletons)
cd ..;      flutter test                           # widget test
$env:DEMO_SERVER="http://localhost:8000"; flutter test test/live_server_test.dart
```

## Not in this demo

Remote viewing over 4G (needs a relay or tunnel), push notifications when the
app is closed, clip recording (only one snapshot per event), multi-camera,
persistence (events live in server memory), and the SafeNet backend/FCM.
