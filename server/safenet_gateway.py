"""SafeNet camera gateway: Dahua Auto Register -> MediaMTX, nhiều camera.

Mỗi camera Dahua đã thêm trong app SafeNet tự gọi ra cổng 7000 của máy này
với DeviceID do SafeNet cấp. Gateway:

1. Hỏi API SafeNet danh sách camera được nhận (DeviceID -> cameraId + tài
   khoản đăng nhập camera do app gửi lên). Làm mới mỗi --refresh giây.
2. Camera gọi tới với DeviceID lạ thì bỏ qua.
3. Đăng nhập ngược vào camera bằng tài khoản đó, mở luồng phụ, đẩy dữ liệu
   DAV thô qua ffmpeg (`-c copy`, không mã hoá lại) lên MediaMTX:
       rtsp://127.0.0.1:8554/<cameraId>
4. Báo API camera online/offline (kèm số serial, không bao giờ trả về app).

Bảo mật:
- CAMERA_SERVICE_TOKEN chỉ đọc từ biến môi trường, không bao giờ ghi log.
- Mật khẩu camera chỉ nằm trong RAM; không ghi log, không ghi file.
- Đăng nhập sai thì không thử lại cùng mật khẩu liên tục (camera Dahua khoá
  tài khoản sau vài lần sai): chờ app gửi mật khẩu mới hoặc --wrong-login-retry.

Chạy:
    export SAFENET_API_URL=https://api.example.com/api/v1
    export CAMERA_SERVICE_TOKEN=...
    python server/safenet_gateway.py
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from ctypes import POINTER, Structure, byref, c_char, c_char_p, c_int, c_int32, c_int64, c_ubyte, c_uint16, c_uint32, c_void_p, sizeof
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger("safenet_gateway")

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == "nt"

# --- Dahua NetSDK (dhnetsdk.h) -------------------------------------------
# Kiểu theo header: LLONG/LDWORD 64 bit, LONG/BOOL/int 32 bit, DWORD 32 bit,
# WORD 16 bit. Dùng kiểu cố định độ rộng để chạy đúng cả Windows lẫn Linux.
DH_DVR_DISCONNECT = -1
DH_DVR_SERIAL_RETURN = 1
EM_LOGIN_SPEC_CAP_SERVER_CONN = 2
DH_RTYPE_REALPLAY_0 = 2  # luồng chính
DH_RTYPE_REALPLAY_1 = 3  # luồng phụ
DH_SERIALNO_LEN = 48
REALDATA_FLAG_RAW_DATA = 0x01
# nError của CLIENT_LoginWithHighLevelSecurity
LOGIN_WRONG_PASSWORD = 1
LOGIN_NO_USER = 2
LOGIN_LOCKED = 5

FUNCTYPE = ctypes.WINFUNCTYPE if IS_WINDOWS else ctypes.CFUNCTYPE


class NET_DEVICEINFO_Ex(Structure):
    _fields_ = [
        ("sSerialNumber", c_ubyte * DH_SERIALNO_LEN),
        ("nAlarmInPortNum", c_int),
        ("nAlarmOutPortNum", c_int),
        ("nDiskNum", c_int),
        ("nDVRType", c_int),
        ("nChanNum", c_int),
        ("byLimitLoginTime", c_ubyte),
        ("byLeftLogTimes", c_ubyte),
        ("bReserved", c_ubyte * 2),
        ("nLockLeftTime", c_int),
        ("Reserved", c_char * 4),
        ("nNTlsPort", c_int),
        ("nKeyFrameEncrypt", c_int),
        ("emAlgorithm", c_int),
        ("Reserved2", c_char * 8),
    ]


class NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY(Structure):
    _fields_ = [
        ("dwSize", c_uint32),
        ("szIP", c_char * 64),
        ("nPort", c_int),
        ("szUserName", c_char * 64),
        ("szPassword", c_char * 64),
        ("emSpecCap", c_int),
        ("byReserved", c_ubyte * 4),
        ("pCapParam", c_void_p),
        ("emTLSCap", c_int),
        ("szLocalIP", c_char * 64),
        ("nClientType", c_int),
        ("nSpecEx", c_int),
        ("nVendor", c_int),
    ]


class NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY(Structure):
    _fields_ = [
        ("dwSize", c_uint32),
        ("stuDeviceInfo", NET_DEVICEINFO_Ex),
        ("nError", c_int),
        ("byReserved", c_ubyte * 132),
    ]


fDisConnect = FUNCTYPE(None, c_int64, c_char_p, c_int32, c_int64)
fServiceCallBack = FUNCTYPE(c_int, c_int64, c_char_p, c_uint16, c_int32, c_void_p, c_uint32, c_int64)
fRealDataCallBackEx2 = FUNCTYPE(None, c_int64, c_uint32, POINTER(c_ubyte), c_uint32, c_int64, c_int64)


def default_sdk_path() -> Path:
    if IS_WINDOWS:
        return ROOT / "netsdk" / "Bin" / "dhnetsdk.dll"
    return ROOT / "netsdk" / "Bin" / "libdhnetsdk.so"


def load_sdk(path: Path):  # noqa: ANN201
    if IS_WINDOWS:
        os.add_dll_directory(str(path.parent))
        sdk = ctypes.WinDLL(str(path))
    else:
        # Thư viện phụ (libavnetsdk, libdhconfigsdk...) nằm cùng thư mục: cần
        # LD_LIBRARY_PATH trỏ tới đó (xem hướng dẫn deploy).
        sdk = ctypes.CDLL(str(path), mode=ctypes.RTLD_GLOBAL)
    sdk.CLIENT_Init.argtypes = [fDisConnect, c_int64]
    sdk.CLIENT_Init.restype = c_int
    sdk.CLIENT_Cleanup.restype = None
    sdk.CLIENT_GetLastError.restype = c_uint32
    sdk.CLIENT_ListenServer.argtypes = [c_char_p, c_uint16, c_int, fServiceCallBack, c_int64]
    sdk.CLIENT_ListenServer.restype = c_int64
    sdk.CLIENT_StopListenServer.argtypes = [c_int64]
    sdk.CLIENT_StopListenServer.restype = c_int
    sdk.CLIENT_LoginWithHighLevelSecurity.argtypes = [
        POINTER(NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY),
        POINTER(NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY),
    ]
    sdk.CLIENT_LoginWithHighLevelSecurity.restype = c_int64
    sdk.CLIENT_Logout.argtypes = [c_int64]
    sdk.CLIENT_Logout.restype = c_int
    sdk.CLIENT_RealPlayEx.argtypes = [c_int64, c_int, c_void_p, c_int]
    sdk.CLIENT_RealPlayEx.restype = c_int64
    sdk.CLIENT_StopRealPlayEx.argtypes = [c_int64]
    sdk.CLIENT_StopRealPlayEx.restype = c_int
    sdk.CLIENT_SetRealDataCallBackEx2.argtypes = [c_int64, fRealDataCallBackEx2, c_int64, c_uint32]
    sdk.CLIENT_SetRealDataCallBackEx2.restype = c_int
    return sdk


def sdk_error(sdk) -> str:  # noqa: ANN001
    return f"0x{sdk.CLIENT_GetLastError() & 0x7FFFFFFF:X}"


def find_ffmpeg(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    local = next((ROOT / "tools").glob("ffmpeg_x/*/bin/ffmpeg.exe"), None) if IS_WINDOWS else None
    return str(local) if local else shutil.which("ffmpeg")


# --- API SafeNet -----------------------------------------------------------
@dataclass(frozen=True)
class Registration:
    camera_id: str
    device_id: str
    stream_path: str
    fall_detection: bool
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)

    @property
    def login_fingerprint(self) -> str | None:
        """Đổi khi app gửi tài khoản mới; không lộ mật khẩu."""
        if self.username is None or self.password is None:
            return None
        return hashlib.sha256(f"{self.username}\0{self.password}".encode()).hexdigest()


class SafeNetApi:
    """Gọi các route /internal/* của API SafeNet bằng token dịch vụ."""

    def __init__(self, base_url: str, token: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlparse(base_url)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ValueError("SAFENET_API_URL phải là https (http chỉ cho localhost)")
        if not token:
            raise ValueError("Thiếu biến môi trường CAMERA_SERVICE_TOKEN")
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def _request(self, method: str, path: str, body: dict | None = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self._base}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # noqa: S310 (scheme checked)
            raw = resp.read()
        if not raw:
            return None
        payload = json.loads(raw)
        return payload.get("data") if isinstance(payload, dict) else payload

    def registrations(self) -> dict[str, Registration]:
        rows = self._request("GET", "/internal/cameras/registrations")
        result: dict[str, Registration] = {}
        for row in rows if isinstance(rows, list) else []:
            device_id = row.get("deviceId")
            camera_id = row.get("cameraId")
            if not isinstance(device_id, str) or not isinstance(camera_id, str):
                continue
            login = row.get("login") if isinstance(row.get("login"), dict) else {}
            username = login.get("username")
            password = login.get("password")
            result[device_id] = Registration(
                camera_id=camera_id,
                device_id=device_id,
                stream_path=str(row.get("streamPath") or camera_id),
                fall_detection=bool(row.get("fallDetectionEnabled")),
                username=username if isinstance(username, str) else None,
                password=password if isinstance(password, str) else None,
            )
        return result

    def report(self, device_id: str, status: str, serial: str | None = None) -> bool:
        """Báo online/offline. False khi API không nhận (camera đã gỡ...)."""
        body: dict[str, str] = {"status": status}
        if serial:
            body["serialNumber"] = serial[:64]
        quoted = urllib.parse.quote(device_id, safe="")
        try:
            self._request("POST", f"/internal/cameras/registrations/{quoted}/status", body)
            return True
        except urllib.error.HTTPError as exc:
            log.warning("API không nhận trạng thái %s của %s: HTTP %s", status, device_id, exc.code)
            return False
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.warning("Không gửi được trạng thái %s của %s: %s", status, device_id, exc.__class__.__name__)
            return False


class Registry:
    """Danh sách camera được nhận, làm mới định kỳ trong luồng riêng."""

    def __init__(self, api: SafeNetApi, refresh_seconds: float) -> None:
        self._api = api
        self._refresh = refresh_seconds
        self._lock = threading.Lock()
        self._items: dict[str, Registration] = {}
        self._loaded = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="registry", daemon=True)

    def start(self) -> None:
        self.refresh_now()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def get(self, device_id: str) -> Registration | None:
        with self._lock:
            return self._items.get(device_id)

    def all(self) -> list[Registration]:
        with self._lock:
            return list(self._items.values())

    def request_refresh(self) -> None:
        self._wake.set()

    def refresh_now(self) -> bool:
        try:
            items = self._api.registrations()
        except urllib.error.HTTPError as exc:
            log.error("Đọc danh sách camera lỗi: HTTP %s", exc.code)
            return False
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            log.error("Đọc danh sách camera lỗi: %s", exc.__class__.__name__)
            return False
        with self._lock:
            added = set(items) - set(self._items)
            self._items = items
            first = not self._loaded
            self._loaded = True
        if first or added:
            log.info("Danh sách camera: %d camera (%d có tài khoản)",
                     len(items), sum(1 for r in items.values() if r.login_fingerprint))
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self._refresh)
            self._wake.clear()
            if not self._stop.is_set():
                self.refresh_now()


# --- Luồng video -----------------------------------------------------------
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^:/@\s]*:)[^@\s]*@", re.IGNORECASE)


def redact_urls(text: str) -> str:
    """Che mật khẩu trong mọi URL `scheme://user:pass@host` của một dòng log."""
    return _URL_PASSWORD.sub(r"\1***@", text)


def normalize_rtsp_base(base: str) -> str:
    """Mã hoá lại `user:pass@` trong MEDIA_RTSP_BASE.

    Token base64 có `/` và `+`: để thô thì ffmpeg đọc `/` là hết địa chỉ
    ("Port missing in uri"). Giá trị đã mã hoá sẵn giữ nguyên.
    """
    scheme, sep, rest = base.partition("://")
    if not sep or "@" not in rest:
        return base
    userinfo, _, host = rest.rpartition("@")
    user, colon, password = userinfo.partition(":")
    enc = lambda v: urllib.parse.quote(urllib.parse.unquote(v), safe="")  # noqa: E731
    return f"{scheme}://{enc(user)}{':' + enc(password) if colon else ''}@{host}"


class StreamPipe:
    """Hàng đợi + luồng ghi: callback SDK không bao giờ bị chặn bởi ffmpeg."""

    def __init__(self, ffmpeg: str, rtsp_url: str) -> None:
        self._q: queue.Queue[bytes | None] = queue.Queue(maxsize=600)
        self._proc = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-fflags", "+genpts", "-f", "dhav", "-i", "pipe:0",
                "-an", "-c:v", "copy",
                "-f", "rtsp", "-rtsp_transport", "tcp", rtsp_url,
            ],
            stdin=subprocess.PIPE,
            # ffmpeg in URL đầu ra khi lỗi: đọc qua đây để che mật khẩu.
            stderr=subprocess.PIPE,
        )
        self.bytes_in = 0
        self.dropped = 0
        self.last_data = time.monotonic()
        self._writer = threading.Thread(target=self._run, daemon=True)
        self._writer.start()
        self._errors = threading.Thread(target=self._log_errors, daemon=True)
        self._errors.start()

    def _log_errors(self) -> None:
        assert self._proc.stderr is not None
        for raw in self._proc.stderr:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                log.warning("ffmpeg: %s", redact_urls(line))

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
                return

    def close(self) -> None:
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


@dataclass
class Session:
    """Một camera đã gọi tới gateway."""

    device_id: str
    ip: str
    port: int
    login_id: int = 0
    real_handle: int = 0
    pipe: StreamPipe | None = None
    serial: str | None = None
    next_try: float = 0.0
    # Tài khoản vừa bị camera từ chối: không thử lại cho tới khi app gửi cái mới.
    rejected_login: str | None = None
    reported_online: bool = False


class Gateway:
    def __init__(self, args: argparse.Namespace, sdk, registry: Registry, api: SafeNetApi,  # noqa: ANN001
                 ffmpeg: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.args = args
        self.sdk = sdk
        self.registry = registry
        self.api = api
        self.ffmpeg = ffmpeg
        self.clock = clock
        self.events: queue.Queue[tuple[str, str, int, str, int]] = queue.Queue()
        self.sessions: dict[str, Session] = {}
        self._by_handle: dict[int, Session] = {}
        self._handle_lock = threading.Lock()
        # Giữ tham chiếu callback để GC không thu hồi khi SDK còn gọi.
        self._cb_disconnect = fDisConnect(self._on_disconnect)
        self._cb_service = fServiceCallBack(self._on_service)
        self._cb_data = fRealDataCallBackEx2(self._on_data)

    # --- callback từ thread của SDK -------------------------------------
    def _on_disconnect(self, login_id, ip, port, user):  # noqa: ANN001
        self.events.put(("lost", ip.decode(errors="replace") if ip else "?", int(port), "", int(login_id)))

    def _on_service(self, handle, ip, port, command, param, param_len, user):  # noqa: ANN001
        ip_s = ip.decode(errors="replace") if ip else "?"
        if command == DH_DVR_SERIAL_RETURN and param:
            device_id = ctypes.string_at(param).decode(errors="replace").strip()
            self.events.put(("register", ip_s, int(port), device_id, 0))
        elif command == DH_DVR_DISCONNECT:
            self.events.put(("lost", ip_s, int(port), "", 0))
        return 0

    def _on_data(self, real_handle, data_type, buf, size, param, user):  # noqa: ANN001
        if data_type != 0 or not size:
            return
        with self._handle_lock:
            session = self._by_handle.get(int(real_handle))
        if session is not None and session.pipe is not None:
            session.pipe.push(ctypes.string_at(buf, size))

    # --- vòng đời một camera --------------------------------------------
    def rtsp_url(self, reg: Registration) -> str:
        base = normalize_rtsp_base(self.args.rtsp_base.rstrip("/"))
        return f"{base}/{urllib.parse.quote(reg.stream_path, safe='')}"

    def try_start(self, session: Session) -> None:
        now = self.clock()
        if session.login_id or now < session.next_try:
            return
        reg = self.registry.get(session.device_id)
        if reg is None:
            return
        fingerprint = reg.login_fingerprint
        if fingerprint is None:
            if session.rejected_login != "none":
                log.warning("Camera %s chưa có tài khoản: mở app SafeNet để nhập lại mật khẩu camera", reg.camera_id)
                session.rejected_login = "none"
            session.next_try = now + self.args.retry_seconds
            return
        if fingerprint == session.rejected_login:
            # Cùng mật khẩu đã sai: chỉ thử lại thưa, tránh camera khoá tài khoản.
            session.next_try = now + self.args.wrong_login_retry
            session.rejected_login = None
            return
        self._login(session, reg)
        if not session.login_id:
            return
        if not self._open_play(session, reg):
            self.stop(session, report=False)
            session.next_try = self.clock() + self.args.retry_seconds
            return
        session.rejected_login = None
        session.reported_online = self.api.report(session.device_id, "online", session.serial)
        log.info("Camera %s đang phát lên %s", reg.camera_id, reg.stream_path)

    def _login(self, session: Session, reg: Registration) -> None:
        assert reg.username is not None and reg.password is not None
        device_buf = ctypes.create_string_buffer(session.device_id.encode(), 64)
        stin = NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY()
        stin.dwSize = sizeof(stin)
        stin.szIP = session.ip.encode()
        stin.nPort = session.port
        stin.szUserName = reg.username.encode()[:63]
        stin.szPassword = reg.password.encode()[:63]
        stin.emSpecCap = EM_LOGIN_SPEC_CAP_SERVER_CONN
        stin.pCapParam = ctypes.cast(device_buf, c_void_p)
        stout = NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY()
        stout.dwSize = sizeof(stout)
        login_id = self.sdk.CLIENT_LoginWithHighLevelSecurity(byref(stin), byref(stout))
        # Xoá mật khẩu khỏi bộ đệm C ngay sau khi dùng.
        ctypes.memset(ctypes.addressof(stin) + NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY.szPassword.offset, 0, 64)
        if not login_id:
            if stout.nError in (LOGIN_WRONG_PASSWORD, LOGIN_NO_USER, LOGIN_LOCKED):
                reason = {LOGIN_WRONG_PASSWORD: "sai mật khẩu", LOGIN_NO_USER: "không có tài khoản",
                          LOGIN_LOCKED: "tài khoản đang bị khoá"}[stout.nError]
                log.error("Camera %s từ chối đăng nhập (%s): nhập lại mật khẩu trong app SafeNet",
                          reg.camera_id, reason)
                session.rejected_login = reg.login_fingerprint
                session.next_try = self.clock() + self.args.wrong_login_retry
            else:
                log.error("Đăng nhập camera %s lỗi: nError=%s, SDK=%s", reg.camera_id, stout.nError, sdk_error(self.sdk))
                session.next_try = self.clock() + self.args.retry_seconds
            return
        session.login_id = int(login_id)
        serial = bytes(stout.stuDeviceInfo.sSerialNumber).split(b"\0", 1)[0].decode(errors="replace").strip()
        session.serial = serial or None

    def _open_play(self, session: Session, reg: Registration) -> bool:
        session.pipe = StreamPipe(self.ffmpeg, self.rtsp_url(reg))
        handle = 0
        for rtype in (DH_RTYPE_REALPLAY_1, DH_RTYPE_REALPLAY_0):
            handle = int(self.sdk.CLIENT_RealPlayEx(session.login_id, 0, None, rtype))
            if handle:
                break
        if not handle:
            log.error("Mở luồng camera %s lỗi %s", reg.camera_id, sdk_error(self.sdk))
            return False
        session.real_handle = handle
        with self._handle_lock:
            self._by_handle[handle] = session
        self.sdk.CLIENT_SetRealDataCallBackEx2(handle, self._cb_data, 0, REALDATA_FLAG_RAW_DATA)
        return True

    def _close_play(self, session: Session) -> None:
        if session.real_handle:
            with self._handle_lock:
                self._by_handle.pop(session.real_handle, None)
            self.sdk.CLIENT_StopRealPlayEx(session.real_handle)
            session.real_handle = 0
        if session.pipe:
            session.pipe.close()
            session.pipe = None

    def stop(self, session: Session, report: bool = True) -> None:
        self._close_play(session)
        if session.login_id:
            self.sdk.CLIENT_Logout(session.login_id)
            session.login_id = 0
        if report and session.reported_online:
            self.api.report(session.device_id, "offline")
        session.reported_online = False

    def watchdog(self, session: Session) -> None:
        if not session.login_id:
            return
        reg = self.registry.get(session.device_id)
        if reg is None:
            log.info("Camera %s đã bị gỡ khỏi SafeNet, ngắt kết nối", session.device_id)
            self.stop(session, report=False)
            return
        if session.pipe and not session.pipe.alive():
            log.warning("ffmpeg của camera %s đã thoát, mở lại", reg.camera_id)
            old = session.pipe
            session.pipe = StreamPipe(self.ffmpeg, self.rtsp_url(reg))
            old.close()
            return
        if session.pipe and self.clock() - session.pipe.last_data > self.args.stall_seconds:
            log.warning("Camera %s im lặng quá lâu, mở lại luồng", reg.camera_id)
            self._close_play(session)
            if not self._open_play(session, reg):
                self.stop(session)
                session.next_try = self.clock() + self.args.retry_seconds

    # --- sự kiện --------------------------------------------------------
    def handle(self, kind: str, ip: str, port: int, device_id: str, login_id: int) -> None:
        if kind == "register":
            if self.registry.get(device_id) is None:
                # Camera vừa thêm trong app: làm mới danh sách một lần.
                self.registry.refresh_now()
            if self.registry.get(device_id) is None:
                log.warning("Bỏ qua camera lạ %s:%s", ip, port)
                return
            session = self.sessions.get(device_id)
            if session is None or (session.ip, session.port) != (ip, port):
                if session is not None:
                    self.stop(session, report=False)
                session = Session(device_id=device_id, ip=ip, port=port)
                self.sessions[device_id] = session
            self.try_start(session)
        elif kind == "lost":
            for session in self.sessions.values():
                if (login_id and session.login_id == login_id) or (
                    not login_id and session.ip == ip and session.port == port
                ):
                    log.warning("Mất kết nối camera %s, chờ đăng ký lại", session.device_id)
                    self.stop(session)
                    session.next_try = self.clock() + self.args.retry_seconds

    def run(self) -> int:
        if not self.sdk.CLIENT_Init(self._cb_disconnect, 0):
            log.error("CLIENT_Init lỗi %s", sdk_error(self.sdk))
            return 1
        listen = 0
        try:
            listen = self.sdk.CLIENT_ListenServer(self.args.listen_ip.encode(), self.args.port, 1000, self._cb_service, 0)
            if not listen:
                log.error("Không mở được cổng %s:%s (%s)", self.args.listen_ip, self.args.port, sdk_error(self.sdk))
                return 1
            log.info("Gateway lắng nghe %s:%s. Ctrl+C để dừng.", self.args.listen_ip, self.args.port)
            last_report = self.clock()
            while True:
                try:
                    self.handle(*self.events.get(timeout=1))
                except queue.Empty:
                    pass
                for session in list(self.sessions.values()):
                    self.watchdog(session)
                    self.try_start(session)
                if self.clock() - last_report >= 60:
                    last_report = self.clock()
                    live = [s for s in self.sessions.values() if s.pipe]
                    log.info("%d camera đang phát, %.1f MB, bỏ %d gói", len(live),
                             sum(s.pipe.bytes_in for s in live) / 1e6, sum(s.pipe.dropped for s in live))
        except KeyboardInterrupt:
            log.info("Dừng gateway...")
            return 0
        finally:
            for session in self.sessions.values():
                self.stop(session)
            if listen:
                self.sdk.CLIENT_StopListenServer(listen)
            self.sdk.CLIENT_Cleanup()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default=os.environ.get("SAFENET_API_URL", ""),
                   help="Gốc API SafeNet, vd https://api.example.com/api/v1 (env SAFENET_API_URL)")
    p.add_argument("--listen-ip", default=os.environ.get("GATEWAY_LISTEN_IP", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(os.environ.get("GATEWAY_REGISTER_PORT", "7000")))
    p.add_argument("--rtsp-base", default=os.environ.get("MEDIA_RTSP_BASE", "rtsp://127.0.0.1:8554"),
                   help="MediaMTX nhận luồng (chỉ nghe ở localhost)")
    p.add_argument("--sdk", default=os.environ.get("DAHUA_NETSDK_LIB", str(default_sdk_path())))
    p.add_argument("--ffmpeg", default=os.environ.get("FFMPEG_BIN"))
    p.add_argument("--refresh", type=float, default=15.0, help="Giây giữa hai lần đọc danh sách camera")
    p.add_argument("--retry-seconds", type=float, default=10.0)
    p.add_argument("--wrong-login-retry", type=float, default=600.0,
                   help="Đăng nhập sai thì chờ chừng này giây mới thử lại cùng mật khẩu")
    p.add_argument("--stall-seconds", type=float, default=8.0)
    return p.parse_args(argv)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args()
    try:
        api = SafeNetApi(args.api, os.environ.get("CAMERA_SERVICE_TOKEN", ""))
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    ffmpeg = find_ffmpeg(args.ffmpeg)
    if not ffmpeg:
        log.error("Không thấy ffmpeg (cài ffmpeg hoặc đặt FFMPEG_BIN)")
        return 1
    sdk_path = Path(args.sdk)
    if not sdk_path.exists():
        log.error("Không thấy Dahua NetSDK tại %s (đặt DAHUA_NETSDK_LIB)", sdk_path)
        return 1
    registry = Registry(api, args.refresh)
    registry.start()
    try:
        return Gateway(args, load_sdk(sdk_path), registry, api, ffmpeg).run()
    finally:
        registry.stop()


if __name__ == "__main__":
    sys.exit(main())
