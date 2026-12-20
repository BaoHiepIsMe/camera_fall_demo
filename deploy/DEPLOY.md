# Deploy SafeNet lên 1 VPS (API + máy chủ camera)

Một VPS chạy tất cả: API NestJS, gateway camera Dahua, MediaMTX, AI té ngã và Caddy (HTTPS).
Database và Auth vẫn ở Supabase. Một script cài xong mọi thứ:
`camera_fall_demo/deploy/vps-setup.sh`.

## Vì sao không dùng Render cho camera?

Render chỉ nhận HTTP qua proxy của nó. Camera Dahua gọi vào **cổng TCP 7000** bằng giao thức riêng.
Gateway, MediaMTX và AI phải **chạy liên tục**, và AI cần CPU/RAM. Vì vậy đưa luôn API lên VPS và deploy một lần.

## Sơ đồ

```text
App ──HTTPS──▶ Caddy ──▶ API :3000 ──▶ Supabase (DB, Auth, Storage)
App ──HTTPS──▶ Caddy ──▶ MediaMTX HLS :8888 ──(hỏi quyền xem)──▶ API
Camera Dahua ──TCP 7000──▶ gateway ──RTSP :8554──▶ MediaMTX ──▶ AI ──(té ngã + ảnh)──▶ API
```

| Dịch vụ systemd | Cổng | Mở ra Internet |
| --- | --- | --- |
| `caddy` | 80, 443 | Có |
| `safenet-gateway` | 7000/tcp | Có |
| `safenet-api` | 3000 | Không, đi qua Caddy |
| `safenet-mediamtx` | 8554, 8888 | Không |
| `safenet-ai` | 8010 | Không |

Không cần mua tên miền. Script dùng sslip.io. Ví dụ VPS có IP `203.0.113.10`:

- API: `https://api.203-0-113-10.sslip.io/api/v1`
- Luồng camera: `https://203-0-113-10.sslip.io`

## 1. Thuê VPS

- Hệ điều hành Ubuntu 22.04 hoặc 24.04, x64.
- Cấu hình: 4 vCPU / 6 GB RAM. Với 1 camera, 2 vCPU / 4 GB là đủ.
- Có IP công khai riêng (IPv4), không NAT.
- Nếu nhà cung cấp có tường lửa riêng trên web: mở 22, 80, 443, 7000/tcp.

## 2. Chuẩn bị trên máy Windows

1. **Dahua NetSDK bản Linux:** tải `General_NetSDK_Eng_Linux64_IS_...` từ trang Dahua (như lần tải bản Windows) rồi giải nén.
2. Chép code lên VPS. Thay `203.0.113.10` bằng IP thật:

```powershell
tar -czf $env:TEMP\safenet-be.tgz --exclude=node_modules --exclude=dist -C E:\Project_Flutter\safe_net backend
tar -czf $env:TEMP\safenet-cam.tgz --exclude=__pycache__ -C E:\Project_Flutter camera_fall_demo/server camera_fall_demo/deploy camera_fall_demo/fall_detection
scp $env:TEMP\safenet-be.tgz $env:TEMP\safenet-cam.tgz root@203.0.113.10:/tmp/
ssh root@203.0.113.10 "mkdir -p /opt/safenet/camera_fall_demo/netsdk/Bin && tar -xzf /tmp/safenet-be.tgz -C /opt/safenet && tar -xzf /tmp/safenet-cam.tgz -C /opt/safenet && rm /tmp/safenet-*.tgz"
scp <thư_mục_NetSDK_Linux>\Bin\* root@203.0.113.10:/opt/safenet/camera_fall_demo/netsdk/Bin/
```

Gói `backend` có kèm file `.env` đang dùng (DATABASE_URL, SUPABASE_*, FIREBASE_*...).
Xoá file nén trong `%TEMP%` sau khi chép xong, vì nó chứa `.env`.

Không cần tự tạo `CAMERA_SERVICE_TOKEN`, `CAMERA_VIEW_TOKEN_SECRET`, `CAMERA_CREDENTIAL_KEY`. Script tự sinh bí mật trên VPS khi `.env` chưa có. Nếu `.env` đã có thì giữ nguyên.

## 3. Chạy script trên VPS

```bash
ssh root@203.0.113.10
sudo bash /opt/safenet/camera_fall_demo/deploy/vps-setup.sh 203.0.113.10 --migrate
```

Script làm:

1. Cài ffmpeg, Caddy, Node 22, Python venv. Bật tường lửa, chỉ mở 22, 80, 443 và 7000.
2. Tải MediaMTX v1.22.1 từ GitHub và kiểm tra SHA256.
3. Ghi `backend/.env`:
   - đặt `NODE_ENV=production`, `PORT=3000`, `TRUST_PROXY=loopback`;
   - đặt các biến `CAMERA_*` theo IP;
   - sinh bí mật còn thiếu.
4. Ghi `/etc/safenet/camera.env` (quyền 600). Token dịch vụ trong file này giống bên BE.
5. Cấu hình Caddy. HTTPS tự động. Chặn `/api/v1/internal/*` từ ngoài.
6. Cài torch (CPU) và các thư viện AI. Build BE.
7. `--migrate`: áp migration Prisma còn thiếu lên Supabase. Bỏ cờ này nếu đã áp rồi.
8. Bật 4 dịch vụ, chờ API trả lời `/health`, rồi in ra các địa chỉ.

Chạy lại script nhiều lần vẫn an toàn: nó không đổi bí mật đã có.

**Lưu ý migration:** `--migrate` ghi vào database Supabase thật trong `.env`. Có 2 migration mới:

- `20261218130000_fall_snapshots`: bucket ảnh té ngã;
- `20261219090000_camera_gateway_login`: tài khoản camera đã mã hoá.

## 4. Build lại app

Sửa `E:\Project_Flutter\safe_net\.env`:

```text
API_BASE_URL=https://api.203-0-113-10.sslip.io/api/v1
```

Realtime (Socket.IO) tự lấy theo địa chỉ này. Sau đó build và cài lại app:

```powershell
flutter build apk --release
```

## 5. Thêm camera trong app

1. Cho điện thoại vào cùng Wi-Fi với camera. Chọn **Thêm camera**, quét, rồi chọn camera.
2. Nhập tài khoản (`admin` mặc định) và mật khẩu camera, rồi chọn người được theo dõi.
3. App tự làm 4 việc:
   1. kiểm tra đăng nhập;
   2. tạo camera trên SafeNet;
   3. gửi tài khoản camera (API mã hoá rồi mới lưu);
   4. trỏ camera về `IP_VPS:7000`.
4. Camera chuyển **Trực tuyến**. Bật **Phát hiện té ngã**. Trong vòng 30 giây, AI bắt đầu theo dõi.

Camera đã thêm trước bản này chưa có tài khoản trên API. Chọn camera, bấm **Kết nối lại**, rồi nhập lại mật khẩu. Đổi mật khẩu camera cũng làm như vậy.

## 6. Kiểm tra

```bash
systemctl status safenet-api safenet-mediamtx safenet-gateway safenet-ai caddy
journalctl -u safenet-api -u safenet-gateway -u safenet-ai -u safenet-mediamtx -f
curl https://api.203-0-113-10.sslip.io/api/v1/health
```

- Gateway in `Camera <id> đang phát lên <id>`.
- AI in `Chạy AI cho camera <id>`.
- Xem trực tiếp trong app chạy được.
- Ngã thử trước camera. App phải nhận thông báo “Cảnh báo Camera AI”, và ảnh hiện trong khung đen của màn chi tiết.

| Lỗi | Cách sửa |
| --- | --- |
| Script báo `Thiếu ...` | Chép đủ file theo bước 2. |
| `API không lên` | `journalctl -u safenet-api -n 50`, thường do `.env` thiếu biến Supabase/DB. |
| `Bỏ qua camera lạ` | Camera dùng DeviceID cũ. Bấm **Kết nối lại** trong app. |
| `chưa có tài khoản` | Bấm **Kết nối lại**. |
| `từ chối đăng nhập (sai mật khẩu)` | Bấm **Kết nối lại**, nhập đúng mật khẩu. Gateway chờ 10 phút mới thử lại cùng mật khẩu, để camera không khoá tài khoản. |
| `Không thấy Dahua NetSDK` | Thiếu file `.so` trong `netsdk/Bin`. |
| App báo không kết nối được API | `API_BASE_URL` sai, hoặc chưa build lại app. |
| Caddy không cấp HTTPS | Cổng 80/443 bị chặn ở tường lửa của nhà cung cấp VPS. |

## 7. Cập nhật code sau này

```bash
# Chép code BE mới lên /opt/safenet/backend (giữ .env), rồi:
sudo bash /opt/safenet/camera_fall_demo/deploy/vps-setup.sh 203.0.113.10
```

## Bảo mật

- **Bí mật** chỉ nằm trong `backend/.env` và `/etc/safenet/camera.env`, đều quyền 600. Không đưa vào commit hay chat.
- **Mật khẩu camera:** API chỉ lưu dạng mã hoá AES-256-GCM, gắn với id camera. Gateway giữ trong RAM. Không ghi vào log.
- **Route `/internal/*`** chỉ gọi được từ trong VPS.
- **Cổng mở ra ngoài:** 22, 80, 443, 7000.
- **Ảnh té ngã** nằm trong bucket riêng tư `fall-snapshots`. App chỉ nhận link ký, hết hạn sau 10 phút.
- **`TRUST_PROXY=loopback`:** giới hạn request được tính theo từng người dùng, không gộp chung theo IP của Caddy.
