import hashlib
import socket
import threading
import unittest

from camera_setup import (
    BRANDS,
    build_rtsp_url,
    guess_brand,
    mask_source,
    probe_camera,
)

REALM = "Login to TESTCAM"
NONCE = "abc123nonce"


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class FakeRtspCamera:
    """Minimal RTSP server with Digest auth, computed independently of the code under test."""

    def __init__(self, user, password, valid_paths):
        self.user, self.password, self.valid_paths = user, password, set(valid_paths)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.attempts = 0  # authenticated attempts seen
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.sock.close()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        conn.settimeout(3)
        try:
            while True:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                text = data.decode()
                first = text.split("\r\n")[0]
                _, uri, _ = first.split(" ")
                path = "/" + uri.split("/", 3)[3] if uri.count("/") >= 3 else "/"
                cseq = [l for l in text.split("\r\n") if l.startswith("CSeq")][0]
                auth = [l for l in text.split("\r\n") if l.startswith("Authorization")]
                if not auth:
                    conn.sendall(
                        (
                            f"RTSP/1.0 401 Unauthorized\r\n{cseq}\r\n"
                            f'WWW-Authenticate: Digest realm="{REALM}", nonce="{NONCE}"\r\n\r\n'
                        ).encode()
                    )
                    continue
                self.attempts += 1
                header = auth[0]
                expected = _md5(
                    f"{_md5(f'{self.user}:{REALM}:{self.password}')}:{NONCE}:"
                    f"{_md5(f'DESCRIBE:{uri}')}"
                )
                if f'response="{expected}"' not in header:
                    status = "401 Unauthorized"
                elif path in self.valid_paths:
                    status = "200 OK"
                else:
                    status = "404 Not Found"
                conn.sendall(f"RTSP/1.0 {status}\r\n{cseq}\r\n\r\n".encode())
        except OSError:
            pass
        finally:
            conn.close()


class UrlTests(unittest.TestCase):
    def test_build_url_encodes_credentials(self):
        url = build_rtsp_url("192.168.1.5", 554, "/a?b=1", "ad min", "p@ss:w/d")
        self.assertEqual(url, "rtsp://ad%20min:p%40ss%3Aw%2Fd@192.168.1.5:554/a?b=1")

    def test_mask_hides_password(self):
        masked = mask_source("rtsp://admin:secret@192.168.1.5:554/x")
        self.assertNotIn("secret", masked)
        self.assertIn("admin", masked)

    def test_mask_leaves_other_sources(self):
        self.assertEqual(mask_source(0), "0")
        self.assertEqual(mask_source("video.mp4"), "video.mp4")

    def test_every_brand_has_path_and_port(self):
        for b in BRANDS.values():
            self.assertTrue(b.paths)
            self.assertGreater(b.port, 0)


class GuessBrandTests(unittest.TestCase):
    def test_dahua_realm(self):
        self.assertEqual(guess_brand("Login to 5542ED5550CC4AA9", [554])[0], "dahua")

    def test_dahua_port(self):
        self.assertEqual(guess_brand("", [37777])[0], "dahua")

    def test_hikvision_realm(self):
        self.assertEqual(guess_brand("IP Camera(C3562)", [554])[0], "hikvision")

    def test_tapo_realm(self):
        self.assertEqual(guess_brand("TP-LINK IPC", [554])[0], "tapo")

    def test_unknown(self):
        self.assertEqual(guess_brand("something", [554])[0], "unknown")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.cam = FakeRtspCamera("admin", "s3cret", ["/good"])
        self.addCleanup(self.cam.close)

    def probe(self, paths, password="s3cret", user="admin"):
        return probe_camera("127.0.0.1", self.cam.port, paths, user, password, timeout=3)

    def test_ok(self):
        r = self.probe(["/good"])
        self.assertTrue(r.ok)
        self.assertEqual(r.path, "/good")

    def test_wrong_password_makes_one_attempt_only(self):
        r = self.probe(["/good", "/other"], password="nope")
        self.assertEqual(r.code, "wrong_password")
        self.assertEqual(self.cam.attempts, 1)

    def test_falls_back_to_next_path(self):
        r = self.probe(["/missing", "/good"])
        self.assertTrue(r.ok)
        self.assertEqual(r.path, "/good")

    def test_not_found(self):
        r = self.probe(["/a", "/b"])
        self.assertEqual(r.code, "not_found")

    def test_unreachable(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()  # nothing listens on this port now
        r = probe_camera("127.0.0.1", port, ["/x"], "a", "b", timeout=1)
        self.assertEqual(r.code, "unreachable")


if __name__ == "__main__":
    unittest.main()
