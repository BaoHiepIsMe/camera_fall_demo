# Hướng dẫn deploy SafeNet lên 1 VPS (API + máy chủ camera)

Tài liệu này đi từng bước, từ lúc thuê VPS đến lúc ngã thử trước camera và nhận cảnh báo trên điện thoại.
Làm đúng thứ tự. Mỗi bước có phần **Kiểm tra**: đạt thì mới sang bước sau.

Thời gian dự kiến: khoảng 1 giờ. Riêng script cài đặt chạy 10–20 phút.

---

## 0. Tổng quan

### Chạy những gì trên VPS

Một VPS chạy 5 dịch vụ. Database, đăng nhập và lưu ảnh vẫn ở Supabase như hiện nay.

| Dịch vụ | Việc làm | Cổng | Mở ra Internet |
| --- | --- | --- | --- |
| `caddy` | HTTPS cho API và luồng xem camera | 80, 443 | Có |
| `safenet-api` | API NestJS (thư mục `backend`) | 3000 | Không, đi qua Caddy |
| `safenet-gateway` | Nhận kết nối từ camera Dahua | 7000/tcp | Có |
| `safenet-mediamtx` | Máy chủ video (RTSP cho AI, HLS cho app) | 8554, 8888 | Không |
| `safenet-ai` | AI phát hiện té ngã | 8010 | Không |

```text
App ──HTTPS──▶ Caddy ──▶ API :3000 ──▶ Supabase (DB, Auth, Storage)
App ──HTTPS──▶ Caddy ──▶ MediaMTX HLS :8888 ──(hỏi quyền xem)──▶ API
Camera Dahua ──TCP 7000──▶ gateway ──RTSP :8554──▶ MediaMTX ──▶ AI ──(té ngã + ảnh)──▶ API ──▶ thông báo về app
```

### Vì sao không deploy camera cùng BE trên Render?

- Render chỉ nhận HTTP qua proxy của nó. Camera Dahua gọi vào **cổng TCP 7000** bằng giao thức riêng, Render không mở cổng này.
- Gateway, MediaMTX và AI phải **chạy liên tục**. AI cần CPU và RAM thật.
- Vì vậy đưa luôn API lên VPS. Chỉ deploy một lần, một chỗ.

### Không cần mua tên miền

Script dùng dịch vụ miễn phí **sslip.io**: tên `api.14-225-10-20.sslip.io` tự trỏ về IP `14.225.10.20`.
Caddy tự xin chứng chỉ HTTPS (Let's Encrypt) cho tên đó.

Trong tài liệu này, `14.225.10.20` là **IP ví dụ**. Mọi chỗ bạn thay bằng IP thật của VPS.

---

## 1. Chuẩn bị (kiểm tra đủ trước khi bắt đầu)

- [ ] **VPS** Ubuntu 22.04 hoặc 24.04, bản x64 (không phải ARM), có **IPv4 công khai** riêng.
  - Cấu hình tối thiểu cho 1 camera bật AI: 4 vCPU / 6 GB RAM. Nên dùng 8 vCPU / 8 GB.
  - 2 vCPU / 4 GB chỉ đủ khi xem trực tiếp, không chạy AI: AI chỉ đạt khoảng 5 khung/giây, trong khi mô hình cần 15.
  - Ổ đĩa từ 25 GB.
- [ ] **Dahua NetSDK bản Linux 64-bit** (xem bước 3).
- [ ] **File `backend\.env`** đang chạy được ở máy bạn (có `DATABASE_URL`, `SUPABASE_*`, `FIREBASE_*`).
- [ ] **Flutter** build được app như bình thường, và có điện thoại Android cắm cáp (bật USB debugging).
- [ ] **Camera Dahua** đã cắm điện, vào Wi-Fi nhà, và bạn biết **mật khẩu đăng nhập camera**.
- [ ] **Windows có sẵn `ssh`, `scp`, `tar`.** Mở PowerShell gõ `ssh -V`; thấy `OpenSSH_...` là được.

---

## 2. Thuê VPS và đăng nhập lần đầu

### 2.1. Tạo VPS

1. Chọn hệ điều hành **Ubuntu 24.04 x64** (hoặc 22.04).
2. Chọn đăng nhập bằng **mật khẩu root**, hoặc SSH key nếu bạn đã quen.
3. Tạo xong, ghi lại 2 thứ từ trang quản lý (hoặc email bàn giao):
   - **IPv4 công khai**, ví dụ `14.225.10.20`;
   - **mật khẩu root**.

IP phải là IP công khai. Nếu là `10.x.x.x`, `172.16–31.x.x` hay `192.168.x.x` thì đó là IP nội bộ: camera ở nhà không gọi tới được.

### 2.2. Mở cổng ở tường lửa của nhà cung cấp

Một số nhà cung cấp có thêm tường lửa trên trang web (gọi là *Firewall*, *Security Group*). Nếu có, mở:

| Cổng | Giao thức | Dùng cho |
| --- | --- | --- |
| 22 | TCP | SSH |
| 80 | TCP | Caddy xin chứng chỉ HTTPS |
| 443 | TCP | App gọi API và xem camera |
| 7000 | TCP | Camera kết nối vào |

Trên VPS, script tự bật tường lửa `ufw` với đúng 4 cổng này.

### 2.3. Đặt biến IP trong PowerShell

Mở **PowerShell** trên Windows. Gõ 2 dòng sau và thay bằng IP thật. Các lệnh phía dưới đều dùng biến `$IP` này.
Nếu đóng cửa sổ PowerShell, phải gõ lại 2 dòng này.

```powershell
$IP = "14.225.10.20"
$DASH = $IP -replace '\.', '-'
```

### 2.4. SSH thử

```powershell
ssh root@$IP
```

- Lần đầu sẽ hỏi `Are you sure you want to continue connecting (yes/no)?`: gõ `yes`.
- Nhập mật khẩu root. Khi gõ, màn hình không hiện ký tự: đó là bình thường.

**Kiểm tra:** dấu nhắc đổi thành dạng `root@ten-vps:~#`. Gõ thêm:

```bash
curl -4 ifconfig.me ; echo
uname -m
lsb_release -ds
```

- Dòng 1 phải **đúng IP** bạn đã đặt ở `$IP`.
- Dòng 2 phải là `x86_64`.
- Dòng 3 phải là `Ubuntu 22.04...` hoặc `Ubuntu 24.04...`.

Gõ `exit` để quay về Windows.

> **SSH không dùng cổng 22?** Script chỉ mở cổng 22 trong `ufw`. Nếu nhà cung cấp cho SSH ở cổng khác, bạn sẽ bị khoá ngoài sau khi chạy script. Báo lại để sửa script trước.

---

## 3. Lấy Dahua NetSDK bản Linux

Gateway dùng thư viện của Dahua để nói chuyện với camera. Bản Windows bạn đã tải trước đây **không chạy được trên Linux**.

1. Vào trang tải SDK của Dahua (chỗ bạn đã tải bản Windows).
2. Tải gói có tên dạng `General_NetSDK_Eng_Linux64_IS_V3.xxx...`. Chú ý: **Linux64**, không phải Linux32 hay ARM.
3. Giải nén ra một thư mục trên Windows, ví dụ `E:\Downloads\NetSDK_Linux64`.

**Kiểm tra:** trong thư mục giải nén có thư mục `Bin` (hoặc `lib`), bên trong có `libdhnetsdk.so` cùng vài file `.so` khác (như `libdhconfigsdk.so`, `libavnetsdk.so`).
Trong lệnh ở bước 4, dùng đúng đường dẫn tới thư mục chứa `libdhnetsdk.so`.

---

## 4. Đóng gói và chép code lên VPS

Làm trong PowerShell trên Windows, ở cửa sổ đã có biến `$IP`.

### 4.1. Đóng gói

```powershell
tar -czf "$env:TEMP\safenet-be.tgz" --exclude=node_modules --exclude=dist --exclude=.git -C E:\Project_Flutter\safe_net backend
```

```powershell
tar -czf "$env:TEMP\safenet-cam.tgz" --exclude=__pycache__ --exclude=.venv --exclude=server.log -C E:\Project_Flutter camera_fall_demo/server camera_fall_demo/deploy camera_fall_demo/fall_detection
```

- Gói BE khoảng 2 MB và **có kèm `backend\.env`** (chứa bí mật). Gói camera khoảng 14 MB.
- `node_modules` và thư viện Python không chép lên. Script sẽ tự cài bản Linux trên VPS.

### 4.2. Chép lên và giải nén

```powershell
scp "$env:TEMP\safenet-be.tgz" "$env:TEMP\safenet-cam.tgz" "root@${IP}:/tmp/"
```

```powershell
ssh root@$IP "mkdir -p /opt/safenet/camera_fall_demo/netsdk && tar -xzf /tmp/safenet-be.tgz -C /opt/safenet && tar -xzf /tmp/safenet-cam.tgz -C /opt/safenet && rm /tmp/safenet-*.tgz"
```

### 4.3. Chép NetSDK Linux

Thay đường dẫn bằng thư mục chứa `libdhnetsdk.so` ở bước 3:

```powershell
scp -r "E:\Downloads\NetSDK_Linux64\Bin" "root@${IP}:/opt/safenet/camera_fall_demo/netsdk/"
```

### 4.4. Xoá gói nén trên Windows

Gói BE chứa `.env`, nên xoá ngay:

```powershell
Remove-Item "$env:TEMP\safenet-be.tgz", "$env:TEMP\safenet-cam.tgz"
```

**Kiểm tra:**

```powershell
ssh root@$IP "ls /opt/safenet/backend/.env /opt/safenet/backend/package.json /opt/safenet/camera_fall_demo/server/safenet_gateway.py /opt/safenet/camera_fall_demo/deploy/vps-setup.sh /opt/safenet/camera_fall_demo/netsdk/Bin/libdhnetsdk.so"
```

Phải in ra đủ 5 đường dẫn, không có dòng `No such file or directory`.

---

## 5. (Chỉ VPS ≤ 4 GB RAM) Tạo swap

Lúc cài torch và build BE, máy 4 GB có thể hết RAM. Tạo 2 GB swap cho chắc. Chạy **một lần**:

```powershell
ssh root@$IP "test -f /swapfile || (fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab); free -h"
```

**Kiểm tra:** dòng `Swap:` có tổng khoảng `2.0Gi`.

---

## 6. Chạy script cài đặt

```powershell
ssh root@$IP
```

Trên VPS (thay IP thật):

```bash
sudo bash /opt/safenet/camera_fall_demo/deploy/vps-setup.sh 14.225.10.20 --migrate
```

Nếu mất SSH giữa chừng: đăng nhập lại và **chạy lại đúng lệnh trên**. Script chạy lại an toàn.

### Script làm gì (theo thứ tự các dòng `==>` màu xanh)

1. **Cài gói hệ thống:** ffmpeg, Caddy, Node 22, Python venv, thư viện cho OpenCV.
2. **Tường lửa:** chỉ mở 22, 80, 443, 7000.
3. **Tải MediaMTX v1.22.1** từ GitHub và kiểm tra SHA256.
4. **Cấu hình BE** (`/opt/safenet/backend/.env`):
   - đặt `NODE_ENV=production`, `PORT=3000`, `TRUST_PROXY=loopback`;
   - đặt `CAMERA_GATEWAY_HOST` = IP, cổng 7000, `CAMERA_MEDIA_BASE_URL`;
   - **tự sinh** `CAMERA_SERVICE_TOKEN`, `CAMERA_VIEW_TOKEN_SECRET`, `CAMERA_CREDENTIAL_KEY` nếu chưa có. Đã có thì giữ nguyên.
5. **Cấu hình máy chủ camera:** ghi `/etc/safenet/camera.env` (quyền 600). Token trong file này giống token bên BE.
6. **Caddy:** HTTPS tự động cho 2 tên miền sslip.io. Chặn `/api/v1/internal/*` từ ngoài.
7. **Cài thư viện Python** (torch CPU, ultralytics...). Bước lâu nhất, 5–15 phút, màn hình có thể đứng yên. Cứ chờ.
8. **Build BE:** `npm ci` và `npm run build`.
9. **`--migrate`:** áp các migration Prisma còn thiếu lên **database Supabase thật** trong `.env`. Có 2 migration mới:
   - `20261218130000_fall_snapshots`: bucket ảnh té ngã;
   - `20261219090000_camera_gateway_login`: lưu tài khoản camera đã mã hoá.

   Migration chỉ thêm, không xoá dữ liệu. Lần chạy sau, nếu đã áp rồi thì bỏ `--migrate`.
10. **Bật 4 dịch vụ,** chờ API trả lời `/health`, rồi in địa chỉ.

### Kết quả mong đợi

Cuối cùng in ra (với IP của bạn):

```text
==> Xong
API:          https://api.14-225-10-20.sslip.io/api/v1
Xem camera:   https://14-225-10-20.sslip.io
Camera gọi:   14.225.10.20:7000
```

Nếu script dừng với dòng đỏ `LỖI: ...`, xem bảng **Xử lý sự cố** ở bước 11.

---

## 7. Kiểm tra máy chủ

Vẫn ở trong SSH trên VPS:

```bash
systemctl is-active caddy safenet-api safenet-mediamtx safenet-gateway safenet-ai
```

**Kiểm tra:** in 5 dòng `active`. Dòng nào là `failed` hay `activating` thì xem log của dịch vụ đó:

```bash
journalctl -u safenet-gateway -n 50 --no-pager
```

Đổi `safenet-gateway` thành tên dịch vụ bị lỗi.

Kiểm tra HTTPS từ **Windows**:

```powershell
curl.exe "https://api.$DASH.sslip.io/api/v1/health"
```

**Kiểm tra:** có JSON trả về, ví dụ `{"success":true,...}`. Nếu báo lỗi chứng chỉ, chờ 1–2 phút để Caddy xin xong chứng chỉ rồi thử lại.

Xem log gateway:

```bash
journalctl -u safenet-gateway -n 20 --no-pager
```

**Kiểm tra:** có dòng `Gateway lắng nghe 0.0.0.0:7000` và `Danh sách camera: N camera (M có tài khoản)`.

---

## 8. Build lại app trỏ về VPS

1. Mở `E:\Project_Flutter\safe_net\.env`, sửa đúng 1 dòng (thay IP dạng gạch ngang):

   ```text
   API_BASE_URL=https://api.14-225-10-20.sslip.io/api/v1
   ```

   Realtime (Socket.IO) tự lấy theo địa chỉ này, không cần sửa thêm.

2. Build và cài lên điện thoại đang cắm cáp:

   ```powershell
   cd E:\Project_Flutter\safe_net
   ```

   ```powershell
   flutter build apk --release
   ```

   ```powershell
   flutter install --release
   ```

   File APK nằm ở `build\app\outputs\flutter-apk\app-release.apk`, có thể gửi cho máy khác cài.

**Kiểm tra:** mở app, đăng nhập bằng tài khoản đang dùng. Dữ liệu gia đình hiện như cũ vì vẫn dùng Supabase cũ.

> Nếu Render vẫn chạy bản cũ cùng database, nên **tạm dừng (Suspend) service trên Render** trong ngày demo để chỉ còn một server chạy lịch nhắc, cuộc gọi...

---

## 9. Thêm camera trong app

1. Điện thoại vào **cùng Wi-Fi với camera**. Chỉ cần lúc thêm camera; sau đó điện thoại ở đâu cũng xem được.
2. Vào **Camera** → **Thêm camera** → bấm quét. Chọn camera trong danh sách.
3. Nhập **tài khoản** (mặc định `admin`, sửa được) và **mật khẩu camera**.
4. Chọn người được camera theo dõi (tối đa 5 người).
5. App tự làm 4 việc:
   1. kiểm tra đăng nhập camera ngay trong mạng nhà;
   2. tạo camera trên SafeNet;
   3. gửi tài khoản camera lên API (API mã hoá rồi mới lưu);
   4. cài camera tự kết nối về `IP_VPS:7000`.
6. Trong khoảng 30 giây, camera chuyển **Trực tuyến**.

**Kiểm tra trên VPS:**

```bash
journalctl -u safenet-gateway -f
```

Phải thấy `Camera <id> đang phát lên <id>`. Bấm `Ctrl+C` để thoát xem log.
Trong app, mở camera → **Xem trực tiếp** phải có hình.

**Camera đã thêm trước bản này** chưa có tài khoản lưu trên API (log báo `chưa có tài khoản`). Chọn camera đó, bấm **Kết nối lại**, rồi nhập lại mật khẩu. Đổi mật khẩu camera cũng làm như vậy.

---

## 10. Bật AI và ngã thử

1. Trong app, mở camera → bật **Phát hiện té ngã**.
2. Trong vòng 30 giây, log AI có `Chạy AI cho camera <id>`:

   ```bash
   journalctl -u safenet-ai -f
   ```

3. Đứng cách camera 2–4 m, cả người lọt khung hình, rồi ngã thử (nằm hẳn xuống sàn vài giây; có đệm cho an toàn).
4. **Kiểm tra:**
   - log AI có dòng `Suspected fall event ...`;
   - điện thoại nhận thông báo **“Cảnh báo Camera AI”**;
   - mở thông báo: ảnh lúc ngã hiện trong khung đen của màn chi tiết.

---

## 11. Xử lý sự cố

Xem log tất cả dịch vụ cùng lúc:

```bash
journalctl -u safenet-api -u safenet-gateway -u safenet-ai -u safenet-mediamtx -u caddy -f
```

| Hiện tượng / log | Nguyên nhân | Cách sửa |
| --- | --- | --- |
| `LỖI: Thiếu ...` khi chạy script | Chưa chép đủ file | Làm lại bước 4, chạy lại lệnh **Kiểm tra** ở 4.4. |
| `LỖI: Chạy bằng sudo.` | Không phải root | Thêm `sudo` trước lệnh. |
| `LỖI: Sai checksum MediaMTX` | Tải lỗi giữa chừng | Chạy lại script. |
| `LỖI: API không lên` | `.env` thiếu hoặc sai biến | `journalctl -u safenet-api -n 50 --no-pager`, tìm dòng báo biến nào sai. |
| Lỗi Prisma `P1001` khi `--migrate` | VPS không kết nối được database | Kiểm tra `DATABASE_URL`, và Supabase có giới hạn IP hay không. |
| pip bị `Killed` | Hết RAM | Làm bước 5 (swap), rồi chạy lại script. |
| AI lỗi `libGL.so.1` | Thiếu thư viện OpenCV | `apt-get install -y libgl1 libglib2.0-0`, rồi `systemctl restart safenet-ai`. |
| `curl` HTTPS lỗi chứng chỉ | Caddy chưa xin được chứng chỉ | Kiểm tra 80/443 đã mở ở bước 2.2. Xem `journalctl -u caddy -n 50`. Nếu báo `rateLimited` thì chờ rồi thử lại. |
| `Không thấy Dahua NetSDK` | Thiếu file `.so` | Làm lại bước 4.3. Cần cả thư mục, không chỉ một file. |
| `Không mở được cổng 0.0.0.0:7000` | Có chương trình khác giữ cổng | `ss -ltnp | grep 7000` để xem. |
| Camera không bao giờ **Trực tuyến**, log gateway không có gì | Camera không tới được VPS | Kiểm tra cổng 7000 ở bước 2.2. Camera phải có Internet. Bấm **Kết nối lại** trong app. |
| `Bỏ qua camera lạ` | Camera dùng DeviceID cũ | Bấm **Kết nối lại** trong app. |
| `chưa có tài khoản` | Camera thêm trước bản này | Bấm **Kết nối lại**, nhập mật khẩu. |
| `từ chối đăng nhập (sai mật khẩu)` | Mật khẩu đã đổi hoặc nhập sai | Bấm **Kết nối lại**, nhập đúng. Gateway chờ 10 phút mới thử lại cùng mật khẩu, để camera không khoá tài khoản. |
| Xem trực tiếp quay mãi | Luồng chưa lên | Xem log gateway có `đang phát lên` chưa. |
| Không có cảnh báo khi ngã | AI chưa chạy cho camera | Bật **Phát hiện té ngã**, chờ 30 giây, xem log `Chạy AI cho camera`. |
| App báo không kết nối được | `API_BASE_URL` sai hoặc chưa build lại | Sửa bước 8, build và cài lại. |

Khởi động lại một dịch vụ:

```bash
sudo systemctl restart safenet-gateway
```

---

## 12. Cập nhật code sau này

Lần cập nhật **không chép `.env` từ Windows lên**. `.env` trên VPS đang giữ các bí mật script đã sinh.
Ghi đè nó thì mọi tài khoản camera đã lưu sẽ không giải mã được, và phải nhập lại mật khẩu cho từng camera.

Trong PowerShell (đã đặt `$IP`):

```powershell
tar -czf "$env:TEMP\safenet-be.tgz" --exclude=node_modules --exclude=dist --exclude=.git --exclude=.env -C E:\Project_Flutter\safe_net backend
```

```powershell
tar -czf "$env:TEMP\safenet-cam.tgz" --exclude=__pycache__ --exclude=.venv --exclude=server.log -C E:\Project_Flutter camera_fall_demo/server camera_fall_demo/deploy camera_fall_demo/fall_detection
```

```powershell
scp "$env:TEMP\safenet-be.tgz" "$env:TEMP\safenet-cam.tgz" "root@${IP}:/tmp/"
```

```powershell
ssh root@$IP "tar -xzf /tmp/safenet-be.tgz -C /opt/safenet && tar -xzf /tmp/safenet-cam.tgz -C /opt/safenet && rm /tmp/safenet-*.tgz && sudo bash /opt/safenet/camera_fall_demo/deploy/vps-setup.sh $IP"
```

Thêm ` --migrate` vào cuối lệnh cuối nếu bản mới có migration mới.

---

## 13. Sau buổi demo

- **Muốn dùng lại sau này:** chép `.env` trên VPS về một chỗ riêng tư (không commit, không gửi qua chat):

  ```powershell
  scp "root@${IP}:/opt/safenet/backend/.env" "$HOME\safenet-vps.env"
  ```

  `CAMERA_CREDENTIAL_KEY` chỉ có trên VPS. Mất nó thì phải nhập lại mật khẩu mọi camera.
- **Xoá VPS** trên trang nhà cung cấp để dừng tính tiền.
- Sửa `API_BASE_URL` trong `.env` của app về server cũ, rồi build lại. Nhớ bật lại service Render nếu đã tạm dừng.

---

## Bảo mật

- **Bí mật** chỉ nằm trong `/opt/safenet/backend/.env` và `/etc/safenet/camera.env`, đều quyền 600. Không commit, không gửi qua chat.
- **Mật khẩu camera:** API chỉ lưu dạng mã hoá AES-256-GCM, gắn với id camera. Không bao giờ trả về app, không ghi vào log. Gateway giữ trong RAM.
- **Route `/internal/*`:** Caddy chặn từ Internet. Chỉ dịch vụ trên chính VPS gọi được.
- **Cổng mở ra ngoài:** chỉ 22, 80, 443, 7000. MediaMTX, AI và API chỉ nghe `127.0.0.1`.
- **Xem camera:** app cần token xem ngắn hạn do API cấp. MediaMTX hỏi API trước mỗi lần xem.
- **Ảnh té ngã:** lưu trong bucket riêng tư `fall-snapshots`. App chỉ nhận link ký, hết hạn sau 10 phút. Ảnh không nằm trong thông báo đẩy.
- **`TRUST_PROXY=loopback`:** giới hạn số request tính theo IP thật của người dùng, không gộp chung theo IP của Caddy.
