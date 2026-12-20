"""Gateway PoC: camera Dahua tự đăng ký (Auto Register) -> MediaMTX.

Camera gọi ra cổng lắng nghe (mặc định 7000). Gateway đăng nhập ngược qua kết
nối đó, mở luồng phụ, nhận dữ liệu DAV thô từ NetSDK rồi đẩy vào ffmpeg
(`-f dhav -c copy`, không mã hoá lại) để phát lên MediaMTX:

    rtsp://127.0.0.1:8554/<path>      cho AI té ngã
    http://127.0.0.1:8888/<path>      xem bằng trình duyệt (HLS)

Mất kết nối thì chờ camera đăng ký lại. Ctrl+C để dừng: gateway khôi phục cấu
hình RegisterServer ban đầu của camera.

Chạy:  python server/dahua_gateway.py --camera 192.168.1.120 --path cam1
"""

from __future__ import annotations

import argparse
import ctypes
import getpass
import logging
import queue
import subprocess
import sys
import threading
import time
from ctypes import POINTER, WINFUNCTYPE, byref, c_int, c_int64, c_ubyte, c_ulong, c_void_p, sizeof
from pathlib import Path

import requests

from dahua_autoreg_poc import (
    DH_DVR_DISCONNECT,
    DH_DVR_SERIAL_RETURN,
    DH_RTYPE_REALPLAY_0,
    DH_RTYPE_REALPLAY_1,
    EM_LOGIN_SPEC_CAP_SERVER_CONN,
    NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY,
    NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY,
    CameraCgi,
    fDisConnect,
    fServiceCallBack,
    load_sdk,
    local_ip_towards,
    sdk_error,
)

log = logging.getLogger("dahua_gateway")

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = next((ROOT / "tools").glob("ffmpeg_x/*/bin/ffmpeg.exe"), None)

REALDATA_FLAG_RAW_DATA = 0x01
fRealDataCallBackEx2 = WINFUNCTYPE(None, c_int64, c_ulong, POINTER(c_ubyte), c_ulong, c_int64, c_int64)


class StreamPipe:
    """Hàng đợi + luồng ghi: callback SDK không bao giờ bị chặn bởi ffmpeg."""

    def __init__(self, rtsp_url: str) -> None:
        self._q: queue.Queue[bytes | None] = queue.Queue(maxsize=600)
        self._proc = subprocess.Popen(
            [
                str(FFMPEG), "-hide_banner", "-loglevel", "warning",
                "-fflags", "+genpts", "-f", "dhav", "-i", "pipe:0",
                "-an", "-c:v", "copy",
                "-f", "rtsp", "-rtsp_transport", "tcp", rtsp_url,
            ],
            stdin=subprocess.PIPE,
        )
        self.bytes_in = 0
        self.dropped = 0
        self.last_data = time.monotonic()
        self._writer = threading.Thread(target=self._run, daemon=True)
        self._writer.start()

    def alive(self) -> bool:
        return self._proc.poll() is None

    def push(self, data: bytes) -> None:
        self.bytes_in += len(data)
        self.last_data = time.monotonic()
        try:
            self._q.put_nowait(data)
        except queue.Full:
            self.dropped += 1

    def _run(self) -> None:
        assert self._proc.stdin is not None
        while (chunk := self._q.get()) is not None:
            try:
                self._proc.stdin.write(chunk)
            except (BrokenPipeError, OSError):
                log.error("ffmpeg đã thoát (mã %s)", self._proc.poll())
                return

    def close(self) -> None:
        # Không dùng put() chặn: nếu ffmpeg đã chết, hàng đợi đầy và sẽ treo mãi.
        while True:
            try:
                self._q.put_nowait(None)
                break
            except queue.Full:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    pass
        self._writer.join(timeout=3)
        if self._proc.stdin:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()


class Gateway:
    def __init__(self, args: argparse.Namespace, password: str) -> None:
        self.args = args
        self._password = password
        self.sdk = load_sdk()
        self.sdk.CLIENT_SetRealDataCallBackEx2.argtypes = [c_int64, fRealDataCallBackEx2, c_int64, c_ulong]
        self.sdk.CLIENT_SetRealDataCallBackEx2.restype = c_int
        self.events: queue.Queue[tuple[str, str, int, str]] = queue.Queue()
        self.login_id = 0
        self.real_handle = 0
        self.pipe: StreamPipe | None = None
        self.peer: tuple[str, int, str] | None = None  # (ip, port, DeviceID) lần đăng ký gần nhất
        self.total_mb = 0.0
        self.rtsp_url = f"rtsp://127.0.0.1:{args.rtsp_port}/{args.path}"
        # Giữ tham chiếu callback để GC không thu hồi khi SDK còn gọi.
        self._cb_disconnect = fDisConnect(self._on_disconnect)
        self._cb_service = fServiceCallBack(self._on_service)
        self._cb_data = fRealDataCallBackEx2(self._on_data)

    # --- callback từ thread của SDK -------------------------------------
    def _on_disconnect(self, login_id, ip, port, user):  # noqa: ANN001
        self.events.put(("lost", ip.decode(errors="replace") if ip else "?", int(port), ""))

    def _on_service(self, handle, ip, port, command, param, param_len, user):  # noqa: ANN001
        ip_s = ip.decode(errors="replace") if ip else "?"
        if command == DH_DVR_SERIAL_RETURN and param:
            serial = ctypes.string_at(param).decode(errors="replace")
            self.events.put(("register", ip_s, int(port), serial))
        elif command == DH_DVR_DISCONNECT:
            self.events.put(("lost", ip_s, int(port), ""))
        else:
            log.info("Sự kiện lắng nghe khác: command=%s từ %s:%s", command, ip_s, port)
        return 0

    def _on_data(self, real_handle, data_type, buf, size, param, user):  # noqa: ANN001
        if data_type == 0 and self.pipe is not None and size:
            self.pipe.push(ctypes.string_at(buf, size))

    # --- vòng đời -------------------------------------------------------
    def start_stream(self, ip: str, port: int, serial: str) -> bool:
        serial_buf = ctypes.create_string_buffer(serial.encode(), 64)
        stin = NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY()
        stin.dwSize = sizeof(stin)
        stin.szIP = ip.encode()
        stin.nPort = port
        stin.szUserName = self.args.user.encode()
        stin.szPassword = self._password.encode()
        stin.emSpecCap = EM_LOGIN_SPEC_CAP_SERVER_CONN
        stin.pCapParam = ctypes.cast(serial_buf, c_void_p)
        stout = NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY()
        stout.dwSize = sizeof(stout)
        self.login_id = self.sdk.CLIENT_LoginWithHighLevelSecurity(byref(stin), byref(stout))
        if not self.login_id:
            log.error("Đăng nhập ngược lỗi: nError=%s, SDK=%s", stout.nError, sdk_error(self.sdk))
            return False
        if not self._open_play():
            self.stop_stream()
            return False
        return True

    def _open_play(self) -> bool:
        """Mở luồng xem + pipe ffmpeg trên phiên đăng nhập hiện tại."""
        self.pipe = StreamPipe(self.rtsp_url)
        for rtype, label in ((DH_RTYPE_REALPLAY_1, "phụ"), (DH_RTYPE_REALPLAY_0, "chính")):
            self.real_handle = self.sdk.CLIENT_RealPlayEx(self.login_id, 0, None, rtype)
            if self.real_handle:
                log.info("Mở luồng %s OK", label)
                break
            log.warning("Mở luồng %s lỗi %s", label, sdk_error(self.sdk))
        if not self.real_handle:
            return False
        self.sdk.CLIENT_SetRealDataCallBackEx2(self.real_handle, self._cb_data, 0, REALDATA_FLAG_RAW_DATA)
        log.info("Đang phát: %s  |  xem: http://127.0.0.1:%s/%s", self.rtsp_url, self.args.hls_port, self.args.path)
        return True

    def _close_play(self) -> None:
        if self.real_handle:
            self.sdk.CLIENT_StopRealPlayEx(self.real_handle)
            self.real_handle = 0
        if self.pipe:
            self.total_mb += self.pipe.bytes_in / 1e6
            self.pipe.close()
            self.pipe = None

    def _watchdog(self) -> None:
        """Tự hồi phục: ffmpeg chết thì mở lại; camera im quá lâu thì mở lại luồng."""
        if not self.pipe or not self.login_id:
            return
        if not self.pipe.alive():
            log.warning("ffmpeg đã thoát, mở lại pipe tới MediaMTX")
            old = self.pipe
            self.total_mb += old.bytes_in / 1e6
            self.pipe = StreamPipe(self.rtsp_url)
            old.close()
            return
        idle = time.monotonic() - self.pipe.last_data
        if idle > self.args.stall_seconds:
            log.warning("Camera không gửi dữ liệu %.0fs, mở lại luồng", idle)
            self._close_play()
            if not self._open_play():
                log.warning("Mở lại luồng lỗi, đăng xuất và chờ camera đăng ký lại")
                self.stop_stream()

    def stop_stream(self) -> None:
        self._close_play()
        if self.login_id:
            self.sdk.CLIENT_Logout(self.login_id)
            self.login_id = 0

    def run(self) -> int:
        args = self.args
        cgi = CameraCgi(args.camera, args.user, self._password)
        try:
            original = cgi.get_register_server()
        except requests.HTTPError as exc:
            log.error("Không đọc được cấu hình camera (sai mật khẩu?): %s", exc)
            return 2
        if original.get("DeviceID") == args.device_id:
            # Lần chạy trước bị ngắt giữa chừng: cấu hình hiện tại là của gateway, không phải gốc.
            log.warning("Camera còn cấu hình của lần chạy trước; khi dừng sẽ tắt Auto Register.")
            original = {"Enable": "false"}

        listen_ip = args.listen_ip or local_ip_towards(args.camera)
        if not self.sdk.CLIENT_Init(self._cb_disconnect, 0):
            log.error("CLIENT_Init lỗi %s", sdk_error(self.sdk))
            return 1
        listen = 0
        changed = False
        try:
            listen = self.sdk.CLIENT_ListenServer(listen_ip.encode(), args.port, 1000, self._cb_service, 0)
            if not listen:
                log.error("Không mở được cổng %s:%s (%s)", listen_ip, args.port, sdk_error(self.sdk))
                return 1
            # Tắt rồi bật lại để camera bỏ kết nối cũ và đăng ký mới ngay.
            cgi.set_register_server({"Enable": "false"})
            time.sleep(1)
            cgi.set_register_server({
                "Enable": "true",
                "Servers[0].Address": listen_ip,
                "Servers[0].Port": str(args.port),
                "DeviceID": args.device_id,
            })
            changed = True
            log.info("Lắng nghe %s:%s, đã bật Auto Register trên camera. Ctrl+C để dừng.", listen_ip, args.port)

            last_report = time.monotonic()
            last_retry = time.monotonic()
            while True:
                try:
                    kind, ip, port, serial = self.events.get(timeout=1)
                except queue.Empty:
                    kind = ""
                if kind == "register":
                    log.info("Camera đăng ký: %s:%s DeviceID=%s", ip, port, serial)
                    self.peer = (ip, port, serial)
                    if not self.login_id:
                        self.start_stream(ip, port, serial)
                elif kind == "lost" and self.login_id:
                    log.warning("Mất kết nối camera, chờ đăng ký lại...")
                    self.stop_stream()
                self._watchdog()
                if not self.login_id and self.peer and time.monotonic() - last_retry >= 10:
                    last_retry = time.monotonic()
                    log.info("Thử đăng nhập lại camera %s:%s", self.peer[0], self.peer[1])
                    self.start_stream(*self.peer)
                if self.pipe and time.monotonic() - last_report >= 10:
                    last_report = time.monotonic()
                    log.info("Đã nhận %.1f MB từ camera, bỏ %s gói",
                             self.total_mb + self.pipe.bytes_in / 1e6, self.pipe.dropped)
        except KeyboardInterrupt:
            log.info("Dừng gateway...")
            return 0
        finally:
            self.stop_stream()
            if changed:
                keys = {"Enable", "Servers[0].Address", "Servers[0].Port", "DeviceID"}
                restore = {k: v for k, v in original.items() if k in keys}
                restore.setdefault("Enable", "false")
                try:
                    cgi.set_register_server(restore)
                    log.info("Đã khôi phục cấu hình RegisterServer ban đầu.")
                except (requests.RequestException, RuntimeError) as exc:
                    log.error("Khôi phục cấu hình lỗi: %s", exc)
            if listen:
                self.sdk.CLIENT_StopListenServer(listen)
            self.sdk.CLIENT_Cleanup()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--camera", default="192.168.1.120")
    p.add_argument("--user", default="admin")
    p.add_argument("--listen-ip", default=None)
    p.add_argument("--port", type=int, default=7000)
    p.add_argument("--device-id", default="safenet-test-01")
    p.add_argument("--path", default="cam1", help="Tên luồng trên MediaMTX")
    p.add_argument("--rtsp-port", type=int, default=8554)
    p.add_argument("--hls-port", type=int, default=8888)
    p.add_argument("--stall-seconds", type=float, default=8.0,
                   help="Camera im quá số giây này thì mở lại luồng")
    args = p.parse_args()
    if FFMPEG is None:
        log.error("Không thấy ffmpeg.exe trong tools/ffmpeg_x")
        return 1
    password = getpass.getpass(f"Mật khẩu camera {args.camera} (user {args.user}): ")
    if not password:
        log.error("Chưa nhập mật khẩu.")
        return 2
    return Gateway(args, password).run()


if __name__ == "__main__":
    sys.exit(main())
