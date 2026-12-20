"""PoC: camera Dahua tự đăng ký (Auto Register) về máy này qua Dahua NetSDK.

Luồng:
1. Hỏi mật khẩu camera (chỉ giữ trong RAM, không ghi log, không lưu file).
2. Đọc cấu hình DVRIP.RegisterServer hiện tại của camera để khôi phục sau.
3. Mở cổng lắng nghe (mặc định 7000) bằng CLIENT_ListenServer.
4. Bật RegisterServer trên camera, trỏ về IP máy này.
5. Khi camera gọi tới (DH_DVR_SERIAL_RETURN), đăng nhập ngược bằng
   EM_LOGIN_SPEC_CAP_SERVER_CONN, chụp 1 ảnh JPG và ghi 10 giây luồng (.dav).
6. Khôi phục cấu hình RegisterServer ban đầu, dọn SDK.

Chạy:  python server/dahua_autoreg_poc.py --camera 192.168.1.120
"""

from __future__ import annotations

import argparse
import ctypes
import getpass
import logging
import os
import queue
import socket
import sys
import time
from ctypes import (
    POINTER,
    Structure,
    WINFUNCTYPE,
    byref,
    c_char,
    c_char_p,
    c_int,
    c_int64,
    c_long,
    c_ubyte,
    c_uint,
    c_ulong,
    c_ushort,
    c_void_p,
    sizeof,
)
from pathlib import Path

import requests
from requests.auth import HTTPDigestAuth

log = logging.getLogger("autoreg_poc")

ROOT = Path(__file__).resolve().parent.parent
SDK_BIN = ROOT / "netsdk" / "Bin"
OUT_DIR = ROOT / "netsdk_poc_out"

# --- Hằng số từ Include/Common/dhnetsdk.h ---------------------------------
DH_DVR_DISCONNECT = -1
DH_DVR_SERIAL_RETURN = 1
EM_LOGIN_SPEC_CAP_SERVER_CONN = 2
DH_RTYPE_REALPLAY_0 = 2  # luồng chính (DH_RType_Realplay_0)
DH_RTYPE_REALPLAY_1 = 3  # luồng phụ (DH_RType_Realplay_1)
DH_SERIALNO_LEN = 48
MAX_PATH = 260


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
        ("dwSize", c_ulong),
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
        ("dwSize", c_ulong),
        ("stuDeviceInfo", NET_DEVICEINFO_Ex),
        ("nError", c_int),
        ("byReserved", c_ubyte * 132),
    ]


class SNAP_PARAMS(Structure):
    _fields_ = [
        ("Channel", c_uint),
        ("Quality", c_uint),
        ("ImageSize", c_uint),
        ("mode", c_uint),
        ("InterSnap", c_uint),
        ("CmdSerial", c_uint),
        ("Reserved", c_uint * 4),
    ]


class NET_IN_SNAP_PIC_TO_FILE_PARAM(Structure):
    _fields_ = [
        ("dwSize", c_ulong),
        ("stuParam", SNAP_PARAMS),
        ("szFilePath", c_char * MAX_PATH),
    ]


class NET_OUT_SNAP_PIC_TO_FILE_PARAM(Structure):
    _fields_ = [
        ("dwSize", c_ulong),
        ("szPicBuf", POINTER(c_char)),
        ("dwPicBufLen", c_ulong),
        ("dwPicBufRetLen", c_ulong),
    ]


fDisConnect = WINFUNCTYPE(None, c_int64, c_char_p, c_long, c_int64)
fServiceCallBack = WINFUNCTYPE(
    c_int, c_int64, c_char_p, c_ushort, c_long, c_void_p, c_ulong, c_int64
)


def load_sdk() -> ctypes.WinDLL:
    os.add_dll_directory(str(SDK_BIN))
    sdk = ctypes.WinDLL(str(SDK_BIN / "dhnetsdk.dll"))
    sdk.CLIENT_Init.argtypes = [fDisConnect, c_int64]
    sdk.CLIENT_Init.restype = c_int
    sdk.CLIENT_Cleanup.restype = None
    sdk.CLIENT_GetLastError.restype = c_ulong
    sdk.CLIENT_ListenServer.argtypes = [c_char_p, c_ushort, c_int, fServiceCallBack, c_int64]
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
    sdk.CLIENT_SnapPictureToFile.argtypes = [
        c_int64,
        POINTER(NET_IN_SNAP_PIC_TO_FILE_PARAM),
        POINTER(NET_OUT_SNAP_PIC_TO_FILE_PARAM),
        c_int,
    ]
    sdk.CLIENT_SnapPictureToFile.restype = c_int
    sdk.CLIENT_RealPlayEx.argtypes = [c_int64, c_int, c_void_p, c_int]
    sdk.CLIENT_RealPlayEx.restype = c_int64
    sdk.CLIENT_SaveRealData.argtypes = [c_int64, c_char_p]
    sdk.CLIENT_SaveRealData.restype = c_int
    sdk.CLIENT_StopSaveRealData.argtypes = [c_int64]
    sdk.CLIENT_StopSaveRealData.restype = c_int
    sdk.CLIENT_StopRealPlayEx.argtypes = [c_int64]
    sdk.CLIENT_StopRealPlayEx.restype = c_int
    return sdk


def sdk_error(sdk: ctypes.WinDLL) -> str:
    return f"0x{sdk.CLIENT_GetLastError() & 0x7FFFFFFF:X}"


# --- CGI cấu hình camera ---------------------------------------------------
class CameraCgi:
    def __init__(self, host: str, user: str, password: str) -> None:
        self._base = f"http://{host}/cgi-bin/configManager.cgi"
        self._auth = HTTPDigestAuth(user, password)

    def get_register_server(self) -> dict[str, str]:
        res = requests.get(
            f"{self._base}?action=getConfig&name=DVRIP", auth=self._auth, timeout=8
        )
        res.raise_for_status()
        prefix = "table.DVRIP.RegisterServer."
        out: dict[str, str] = {}
        for line in res.text.splitlines():
            if line.startswith(prefix) and "=" in line:
                key, value = line[len(prefix):].split("=", 1)
                out[key.strip()] = value.strip()
        return out

    def set_register_server(self, values: dict[str, str]) -> None:
        # Giữ nguyên [ ] trong URL: firmware Dahua không nhận dạng %5B %5D.
        query = "&".join(f"DVRIP.RegisterServer.{k}={v}" for k, v in values.items())
        res = requests.get(
            f"{self._base}?action=setConfig&{query}", auth=self._auth, timeout=8
        )
        res.raise_for_status()
        if "OK" not in res.text:
            raise RuntimeError(f"setConfig bị từ chối: {res.text.strip()[:120]}")


def local_ip_towards(host: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((host, 80))
        return s.getsockname()[0]


def run(args: argparse.Namespace) -> int:
    password = getpass.getpass(f"Mật khẩu camera {args.camera} (user {args.user}): ")
    if not password:
        log.error("Chưa nhập mật khẩu.")
        return 2

    cgi = CameraCgi(args.camera, args.user, password)
    try:
        original = cgi.get_register_server()
    except requests.HTTPError as exc:
        log.error("Không đọc được cấu hình camera (sai mật khẩu?): %s", exc)
        return 2
    log.info("Cấu hình RegisterServer ban đầu: %s", original)

    listen_ip = args.listen_ip or local_ip_towards(args.camera)
    OUT_DIR.mkdir(exist_ok=True)

    sdk = load_sdk()
    events: queue.Queue[tuple[str, int, str]] = queue.Queue()

    @fDisConnect
    def on_disconnect(login_id, ip, port, user_data):  # noqa: ANN001
        log.warning("Mất kết nối thiết bị %s:%s", ip.decode(errors="replace"), port)

    @fServiceCallBack
    def on_service(handle, ip, port, command, param, param_len, user_data):  # noqa: ANN001
        ip_s = ip.decode(errors="replace") if ip else "?"
        if command == DH_DVR_SERIAL_RETURN and param:
            serial = ctypes.string_at(param).decode(errors="replace")
            log.info("Camera đã gọi tới: %s:%s, DeviceID=%s", ip_s, port, serial)
            events.put((ip_s, int(port), serial))
        elif command == DH_DVR_DISCONNECT:
            log.warning("Kết nối đăng ký từ %s:%s bị đóng", ip_s, port)
        return 0

    if not sdk.CLIENT_Init(on_disconnect, 0):
        log.error("CLIENT_Init lỗi %s", sdk_error(sdk))
        return 1

    listen_handle = 0
    login_id = 0
    changed_camera = False
    try:
        listen_handle = sdk.CLIENT_ListenServer(
            listen_ip.encode(), args.port, 1000, on_service, 0
        )
        if not listen_handle:
            log.error("Không mở được cổng %s:%s (%s)", listen_ip, args.port, sdk_error(sdk))
            return 1
        log.info("Đang lắng nghe %s:%s", listen_ip, args.port)

        cgi.set_register_server(
            {
                "Enable": "true",
                "Servers[0].Address": listen_ip,
                "Servers[0].Port": str(args.port),
                "DeviceID": args.device_id,
            }
        )
        changed_camera = True
        log.info("Đã bật Auto Register trên camera, chờ camera gọi tới (tối đa %ss)...", args.wait)

        try:
            dev_ip, dev_port, serial = events.get(timeout=args.wait)
        except queue.Empty:
            log.error("Hết %ss mà camera chưa gọi tới. Kiểm tra firewall cổng %s.", args.wait, args.port)
            return 1

        serial_buf = ctypes.create_string_buffer(serial.encode(), 64)
        stin = NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY()
        stin.dwSize = sizeof(stin)
        stin.szIP = dev_ip.encode()
        stin.nPort = dev_port
        stin.szUserName = args.user.encode()
        stin.szPassword = password.encode()
        stin.emSpecCap = EM_LOGIN_SPEC_CAP_SERVER_CONN
        stin.pCapParam = ctypes.cast(serial_buf, c_void_p)
        stout = NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY()
        stout.dwSize = sizeof(stout)
        login_id = sdk.CLIENT_LoginWithHighLevelSecurity(byref(stin), byref(stout))
        if not login_id:
            log.error("Đăng nhập ngược thất bại: nError=%s, SDK=%s", stout.nError, sdk_error(sdk))
            return 1
        sn = bytes(stout.stuDeviceInfo.sSerialNumber).split(b"\0", 1)[0].decode(errors="replace")
        log.info("Đăng nhập OK. SN=%s, số kênh=%s", sn, stout.stuDeviceInfo.nChanNum)

        snap_path = OUT_DIR / "snapshot.jpg"
        snap_in = NET_IN_SNAP_PIC_TO_FILE_PARAM()
        snap_in.dwSize = sizeof(snap_in)
        snap_in.stuParam.Channel = 0
        snap_in.stuParam.Quality = 6
        snap_in.stuParam.mode = 0
        snap_in.szFilePath = str(snap_path).encode("mbcs")
        buf = ctypes.create_string_buffer(4 * 1024 * 1024)
        snap_out = NET_OUT_SNAP_PIC_TO_FILE_PARAM()
        snap_out.dwSize = sizeof(snap_out)
        snap_out.szPicBuf = ctypes.cast(buf, POINTER(c_char))
        snap_out.dwPicBufLen = len(buf)
        if sdk.CLIENT_SnapPictureToFile(login_id, byref(snap_in), byref(snap_out), 8000):
            log.info("Đã chụp ảnh: %s (%s bytes)", snap_path, snap_out.dwPicBufRetLen)
        else:
            log.warning("Chụp ảnh lỗi %s", sdk_error(sdk))

        dav_path = OUT_DIR / "stream_10s.dav"
        real = 0
        # Thử luồng phụ trước (nhẹ), không được thì luồng chính.
        for rtype, label in ((DH_RTYPE_REALPLAY_1, "phụ"), (DH_RTYPE_REALPLAY_0, "chính")):
            real = sdk.CLIENT_RealPlayEx(login_id, 0, None, rtype)
            if real:
                log.info("Mở luồng %s OK", label)
                break
            log.warning("Mở luồng %s lỗi %s", label, sdk_error(sdk))
        if real:
            sdk.CLIENT_SaveRealData(real, str(dav_path).encode("mbcs"))
            log.info("Đang ghi 10 giây luồng...")
            time.sleep(10)
            sdk.CLIENT_StopSaveRealData(real)
            sdk.CLIENT_StopRealPlayEx(real)
            size = dav_path.stat().st_size if dav_path.exists() else 0
            log.info("Đã ghi luồng: %s (%s bytes)", dav_path, size)
        return 0
    finally:
        if login_id:
            sdk.CLIENT_Logout(login_id)
        if changed_camera:
            restore = {k: v for k, v in original.items() if k in {"Enable", "Servers[0].Address", "Servers[0].Port", "DeviceID"}}
            restore.setdefault("Enable", "false")
            try:
                cgi.set_register_server(restore)
                log.info("Đã khôi phục cấu hình RegisterServer ban đầu.")
            except (requests.RequestException, RuntimeError) as exc:
                log.error("Khôi phục cấu hình lỗi: %s. Tự tắt bằng Enable=false.", exc)
        if listen_handle:
            sdk.CLIENT_StopListenServer(listen_handle)
        sdk.CLIENT_Cleanup()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--camera", default="192.168.1.120", help="IP camera trong LAN")
    p.add_argument("--user", default="admin")
    p.add_argument("--listen-ip", default=None, help="IP máy này (mặc định tự dò)")
    p.add_argument("--port", type=int, default=7000)
    p.add_argument("--device-id", default="safenet-test-01")
    p.add_argument("--wait", type=int, default=90, help="Số giây chờ camera gọi tới")
    return run(p.parse_args())


if __name__ == "__main__":
    sys.exit(main())
