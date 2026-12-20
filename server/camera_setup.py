"""Camera setup helpers: brand presets, LAN discovery and an RTSP login probe.

Pure standard library, so it can be unit-tested without a camera.

Everything here is a best-effort guess made from network banners. A "brand" is
a hint used to prefill the RTSP path; it is never proof of the device model.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import ipaddress
import re
import socket
import urllib.parse
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Brand presets
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Brand:
    id: str
    name: str
    username: str
    port: int
    paths: Tuple[str, ...]  # tried in order until one is not "404"
    password_hint: str
    verified: bool  # True only if the path was seen working on a real device


BRANDS: Dict[str, Brand] = {
    b.id: b
    for b in (
        Brand(
            "dahua",
            "Dahua / IMOU",
            "admin",
            554,
            ("/cam/realmonitor?channel=1&subtype=1",),
            "IMOU: mã an toàn (Safety Code) dán dưới thân camera. Dahua: mật khẩu "
            "bạn đặt lúc kích hoạt. Cần bật RTSP/ONVIF trong app hoặc web camera.",
            False,
        ),
        Brand(
            "hikvision",
            "Hikvision",
            "admin",
            554,
            ("/Streaming/Channels/102", "/Streaming/Channels/101"),
            "Mật khẩu bạn đặt lúc kích hoạt camera.",
            False,
        ),
        Brand(
            "ezviz",
            "EZVIZ",
            "admin",
            554,
            ("/H.264/ch1/sub/av_stream", "/H.264/ch1/main/av_stream"),
            "Mã xác minh (Verification Code) 6 ký tự dán dưới thân camera. Có thể "
            "phải bật RTSP cục bộ trong app EZVIZ.",
            False,
        ),
        Brand(
            "tapo",
            "TP-Link Tapo",
            "",
            554,
            ("/stream2", "/stream1"),
            "Tạo \"Tài khoản camera\" trong app Tapo (Cài đặt nâng cao), rồi nhập "
            "tài khoản và mật khẩu đó.",
            False,
        ),
        Brand(
            "other",
            "Hãng khác",
            "admin",
            554,
            ("/", "/stream1", "/live", "/h264"),
            "Xem tờ hướng dẫn camera để biết tài khoản, mật khẩu và đường dẫn RTSP.",
            False,
        ),
    )
}


def build_rtsp_url(
    host: str, port: int, path: str, username: str, password: str
) -> str:
    """rtsp URL with percent-encoded credentials."""
    auth = ""
    if username or password:
        auth = (
            urllib.parse.quote(username, safe="")
            + ":"
            + urllib.parse.quote(password, safe="")
            + "@"
        )
    if not path.startswith("/"):
        path = "/" + path
    return f"rtsp://{auth}{host}:{port}{path}"


_CRED_RE = re.compile(r"(rtsp://[^:/@\s]*:)[^@\s]*@")


def mask_source(source: object) -> str:
    """Hide the password of an rtsp URL for logs and public endpoints."""
    return _CRED_RE.sub(r"\1***@", str(source))


# ---------------------------------------------------------------------------
# RTSP probe (DESCRIBE with Digest/Basic auth)
# ---------------------------------------------------------------------------


def _md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _parse_challenge(header: str) -> Dict[str, str]:
    return {k.lower(): v for k, v in re.findall(r'(\w+)="?([^",]*)"?', header)}


def digest_authorization(
    challenge: str, method: str, uri: str, username: str, password: str
) -> str:
    p = _parse_challenge(challenge)
    realm, nonce = p.get("realm", ""), p.get("nonce", "")
    ha1 = _md5(f"{username}:{realm}:{password}")
    ha2 = _md5(f"{method}:{uri}")
    if "auth" in p.get("qop", ""):
        nc, cnonce = "00000001", "0a4f113b"
        resp = _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        extra = f', qop=auth, nc={nc}, cnonce="{cnonce}"'
    else:
        resp = _md5(f"{ha1}:{nonce}:{ha2}")
        extra = ""
    return (
        f'Digest username="{username}", realm="{realm}", nonce="{nonce}", '
        f'uri="{uri}", response="{resp}"{extra}'
    )


def _recv_response(sock: socket.socket) -> str:
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 65536:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data.decode("latin-1")


def _status_and_headers(resp: str) -> Tuple[int, Dict[str, str]]:
    lines = resp.split("\r\n")
    m = re.match(r"RTSP/\d\.\d\s+(\d+)", lines[0]) if lines else None
    status = int(m.group(1)) if m else 0
    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers


def rtsp_describe(
    host: str,
    port: int,
    path: str,
    username: str,
    password: str,
    timeout: float = 4.0,
) -> int:
    """RTSP status of DESCRIBE after authenticating. 0 = no valid reply.

    Sends at most one authenticated attempt per call, so a wrong password costs
    one failed login on the camera (cameras may lock after several).
    """
    uri = f"rtsp://{host}:{port}{path if path.startswith('/') else '/' + path}"
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)

        def request(cseq: int, auth: Optional[str]) -> Tuple[int, Dict[str, str]]:
            lines = [f"DESCRIBE {uri} RTSP/1.0", f"CSeq: {cseq}", "Accept: application/sdp"]
            if auth:
                lines.append(f"Authorization: {auth}")
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            return _status_and_headers(_recv_response(sock))

        status, headers = request(1, None)
        if status != 401:
            return status
        challenge = headers.get("www-authenticate", "")
        if not (username or password):
            return 401
        if challenge.lower().startswith("basic"):
            import base64

            token = base64.b64encode(f"{username}:{password}".encode()).decode()
            auth = f"Basic {token}"
        else:
            auth = digest_authorization(challenge, "DESCRIBE", uri, username, password)
        status, _ = request(2, auth)
        return status


@dataclass
class ProbeResult:
    ok: bool
    code: str  # ok | unreachable | wrong_password | not_found | error
    message: str
    path: str = ""


def probe_camera(
    host: str,
    port: int,
    paths: List[str],
    username: str,
    password: str,
    timeout: float = 4.0,
) -> ProbeResult:
    """Find the first RTSP path that accepts these credentials."""
    last_status = 0
    for path in paths:
        try:
            status = rtsp_describe(host, port, path, username, password, timeout)
        except (socket.timeout, ConnectionError, OSError):
            return ProbeResult(
                False,
                "unreachable",
                "Không kết nối được tới camera. Kiểm tra địa chỉ IP, cổng và "
                "xem camera có cùng mạng với máy chạy server không.",
            )
        last_status = status
        if status == 200:
            return ProbeResult(True, "ok", "Đăng nhập thành công.", path)
        if status == 401:
            return ProbeResult(
                False,
                "wrong_password",
                "Sai tài khoản hoặc mật khẩu (hoặc camera chưa bật RTSP). "
                "Thử lại cẩn thận: nhập sai nhiều lần có thể làm camera khóa tạm.",
            )
        if status in (404, 454):
            continue
    if last_status in (404, 454):
        return ProbeResult(
            False,
            "not_found",
            "Camera phản hồi nhưng không có đường dẫn luồng này. Thử chọn hãng "
            "khác hoặc nhập đường dẫn thủ công ở phần nâng cao.",
        )
    return ProbeResult(
        False, "error", f"Camera trả về phản hồi không mong đợi (mã {last_status})."
    )


# ---------------------------------------------------------------------------
# LAN discovery
# ---------------------------------------------------------------------------


@dataclass
class DiscoveredCamera:
    ip: str
    brand_id: str  # key of BRANDS, or "unknown"
    brand_name: str
    ports: List[int]
    evidence: str


def guess_brand(realm: str, ports: List[int]) -> Tuple[str, str]:
    """(brand_id, evidence) from an RTSP auth realm and the open ports."""
    low = realm.lower()
    if realm.startswith("Login to "):
        return "dahua", "RTSP realm kiểu \"Login to …\" (Dahua/IMOU)"
    if "tp-link" in low or "tapo" in low:
        return "tapo", "RTSP realm của TP-Link"
    if "hikvision" in low or "ip camera(" in low or low.startswith("ds-"):
        return "hikvision", "RTSP realm của Hikvision"
    if 37777 in ports:
        return "dahua", "Cổng 37777 (cổng riêng của Dahua) đang mở"
    return "unknown", "Không nhận ra hãng"


def _rtsp_realm(ip: str, timeout: float = 1.5) -> str:
    try:
        with socket.create_connection((ip, 554), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"OPTIONS rtsp://{ip}:554/ RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode())
            resp = _recv_response(s)
        _, headers = _status_and_headers(resp)
        m = re.search(r'realm="([^"]*)"', headers.get("www-authenticate", ""))
        return m.group(1) if m else ""
    except OSError:
        return ""


def _port_open(ip: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def local_ipv4_addresses() -> List[str]:
    addrs = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent
            addrs.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(
        a for a in addrs if ipaddress.ip_address(a).is_private and not a.startswith("127.")
    )


def scan_lan(
    own_ips: Optional[List[str]] = None, port_timeout: float = 0.5
) -> List[DiscoveredCamera]:
    """Scan the /24 networks of this machine for devices with RTSP/Dahua ports."""
    own = own_ips if own_ips is not None else local_ipv4_addresses()
    targets: List[str] = []
    for a in own:
        net = ipaddress.ip_network(f"{a}/24", strict=False)
        targets += [str(h) for h in net.hosts() if str(h) != a]

    def check(ip: str) -> Optional[DiscoveredCamera]:
        ports = [p for p in (554, 37777) if _port_open(ip, p, port_timeout)]
        if not ports:
            return None
        realm = _rtsp_realm(ip) if 554 in ports else ""
        brand_id, evidence = guess_brand(realm, ports)
        name = BRANDS[brand_id].name if brand_id in BRANDS else "Không rõ hãng"
        return DiscoveredCamera(ip, brand_id, name, ports, evidence)

    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as pool:
        found = [r for r in pool.map(check, targets) if r]
    found.sort(key=lambda c: tuple(int(x) for x in c.ip.split(".")))
    return found
