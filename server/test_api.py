import argparse
import os
import tempfile
import time
import unittest

import cv2
import numpy as np
from fastapi.testclient import TestClient

import server


def make_args(source: str = "", token: str = "") -> argparse.Namespace:
    return argparse.Namespace(
        source=source,
        model="yolov8n-pose.pt",
        host="127.0.0.1",
        port=0,
        token=token,
        imgsz=320,
        conf=0.4,
        max_width=640,
    )


def wait_for(predicate, timeout=60.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.3)
    return False


class NoCameraTests(unittest.TestCase):
    def test_starts_empty(self):
        with TestClient(server.create_app(make_args())) as client:
            self.assertEqual(client.get("/health").json()["cameras"], 0)
            self.assertEqual(client.get("/cameras").json(), {"cameras": []})

    def test_unknown_camera_is_404(self):
        with TestClient(server.create_app(make_args())) as client:
            self.assertEqual(client.get("/cameras/99/snapshot.jpg").status_code, 404)
            self.assertEqual(client.delete("/cameras/99").status_code, 404)

    def test_connect_rejects_public_and_non_ip_hosts(self):
        with TestClient(server.create_app(make_args())) as client:
            for host in ("8.8.8.8", "example.com"):
                r = client.post("/cameras/connect", json={"host": host, "password": "x"})
                self.assertEqual(r.status_code, 422, host)

    def test_connect_unreachable_camera_reports_error(self):
        with TestClient(server.create_app(make_args())) as client:
            r = client.post(
                "/cameras/connect",
                json={"brand": "dahua", "host": "127.0.0.1", "port": 1, "password": "x"},
            ).json()
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "unreachable")
            self.assertEqual(client.get("/cameras").json()["cameras"], [])

    def test_token_is_required_when_set(self):
        with TestClient(server.create_app(make_args(token="s3"))) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/cameras").status_code, 401)
            self.assertEqual(
                client.get("/cameras", headers={"X-Token": "s3"}).status_code, 200
            )


class WithCameraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(cls.tmp.name, "blank.jpg")
        cv2.imwrite(path, np.full((240, 320, 3), 128, dtype=np.uint8))
        cls.client_cm = TestClient(server.create_app(make_args(source=path)))
        cls.client = cls.client_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_cm.__exit__(None, None, None)
        cls.tmp.cleanup()

    def test_camera_flow(self):
        ok = wait_for(
            lambda: any(c["sourceOk"] for c in self.client.get("/cameras").json()["cameras"])
        )
        self.assertTrue(ok, "camera never produced a frame")
        cam = self.client.get("/cameras").json()["cameras"][0]
        self.assertEqual(cam["state"], "normal")

        snap = self.client.get(f"/cameras/{cam['id']}/snapshot.jpg")
        self.assertEqual(snap.status_code, 200)
        self.assertEqual(snap.headers["content-type"], "image/jpeg")

        # fake event -> list -> image -> feedback
        ev = self.client.post(f"/cameras/{cam['id']}/debug/trigger").json()
        self.assertEqual(ev["cameraId"], cam["id"])
        listed = self.client.get("/events").json()["events"]
        self.assertEqual([e["id"] for e in listed], [ev["id"]])
        self.assertEqual(self.client.get(f"/events/{ev['id']}/image.jpg").status_code, 200)
        fb = self.client.post(f"/events/{ev['id']}/feedback", json={"label": "false_alarm"})
        self.assertEqual(fb.json()["label"], "false_alarm")
        bad = self.client.post(f"/events/{ev['id']}/feedback", json={"label": "nope"})
        self.assertEqual(bad.status_code, 422)
        after = self.client.get(f"/events?after={ev['id']}").json()["events"]
        self.assertEqual(after, [])

        # deleting the camera removes it
        self.assertEqual(self.client.delete(f"/cameras/{cam['id']}").status_code, 200)
        self.assertEqual(self.client.get("/cameras").json()["cameras"], [])


if __name__ == "__main__":
    unittest.main()
