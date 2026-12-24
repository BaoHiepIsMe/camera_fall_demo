#!/usr/bin/env bash
# Cài SafeNet (API + máy chủ camera) lên 1 VPS Ubuntu 22.04/24.04 x64.
#
# Trước khi chạy, chép lên VPS:
#   /opt/safenet/backend                      mã BE (kèm file .env đang dùng: DATABASE_URL, SUPABASE_*, FIREBASE_*...)
#   /opt/safenet/camera_fall_demo             thư mục camera_fall_demo (có deploy/ và server/)
#   /opt/safenet/camera_fall_demo/netsdk/Bin  các file .so của Dahua NetSDK bản Linux64
#
# Chạy:   sudo bash /opt/safenet/camera_fall_demo/deploy/vps-setup.sh <IP_CÔNG_KHAI> [--migrate]
#   --migrate  áp migration Prisma còn thiếu lên database (Supabase) trong backend/.env
#
# Chạy lại an toàn: không ghi đè bí mật đã có, chỉ cập nhật cấu hình.

set -euo pipefail

BASE=/opt/safenet
BE=$BASE/backend
CAM=$BASE/camera_fall_demo
DEPLOY=$CAM/deploy
MEDIAMTX_VERSION=v1.22.1
CAMERA_ENV=/etc/safenet/camera.env

say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31mLỖI: %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "Chạy bằng sudo."
IP=${1:-}
[[ $IP =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "Cách dùng: sudo bash vps-setup.sh <IP_CÔNG_KHAI> [--migrate]"
MIGRATE=false
[[ ${2:-} == "--migrate" ]] && MIGRATE=true

DASHED=${IP//./-}
MEDIA_HOST="$DASHED.sslip.io"
API_HOST="api.$DASHED.sslip.io"

[[ -f $BE/package.json ]] || die "Thiếu mã BE ở $BE"
[[ -f $BE/.env ]] || die "Thiếu $BE/.env (chép .env của BE lên)"
[[ -f $CAM/server/safenet_gateway.py ]] || die "Thiếu $CAM (chép thư mục camera_fall_demo lên)"
[[ -f $CAM/netsdk/Bin/libdhnetsdk.so ]] || die "Thiếu Dahua NetSDK Linux: $CAM/netsdk/Bin/libdhnetsdk.so"

# --- Gói hệ thống ------------------------------------------------------------
say "Cài gói hệ thống"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
# libgl1, libglib2.0-0: OpenCV (ultralytics) cần, Ubuntu server không có sẵn.
apt-get install -y python3-venv ffmpeg curl ca-certificates gnupg ufw openssl tar libgl1 libglib2.0-0
if ! apt-cache show caddy >/dev/null 2>&1; then
  # Kho chính thức của Caddy (caddyserver.com/docs/install)
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -y
fi
apt-get install -y caddy
if ! command -v node >/dev/null || [[ $(node -p 'process.versions.node.split(".")[0]') -lt 22 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y nodejs
fi

id safenet >/dev/null 2>&1 || useradd --system --home-dir $BASE --shell /usr/sbin/nologin safenet

say "Tường lửa: chỉ mở 22, 80, 443, 7000"
ufw allow 22/tcp >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 7000/tcp >/dev/null
ufw --force enable >/dev/null

# --- MediaMTX ------------------------------------------------------------------
if [[ ! -x $BASE/mediamtx/mediamtx ]]; then
  say "Tải MediaMTX $MEDIAMTX_VERSION (GitHub bluenviron/mediamtx, kiểm tra SHA256)"
  tmp=$(mktemp -d)
  url=https://github.com/bluenviron/mediamtx/releases/download/$MEDIAMTX_VERSION
  file=mediamtx_${MEDIAMTX_VERSION}_linux_amd64.tar.gz
  curl -fsSL -o "$tmp/$file" "$url/$file"
  curl -fsSL -o "$tmp/checksums.sha256" "$url/checksums.sha256"
  (cd "$tmp" && sha256sum --check --ignore-missing checksums.sha256) || die "Sai checksum MediaMTX"
  mkdir -p $BASE/mediamtx
  tar -xzf "$tmp/$file" -C $BASE/mediamtx mediamtx
  rm -rf "$tmp"
fi

# --- Bí mật và biến môi trường -----------------------------------------------
# get/set trong file .env mà không in giá trị ra màn hình.
env_get() { grep -E "^$2=" "$1" 2>/dev/null | tail -n1 | cut -d= -f2- || true; }
env_set() {  # luôn ghi đè
  local file=$1 key=$2 value=$3
  sed -i "/^$key=/d" "$file"
  printf '%s=%s\n' "$key" "$value" >> "$file"
}
env_default() {  # chỉ ghi khi chưa có giá trị
  [[ -n $(env_get "$1" "$2") ]] || env_set "$1" "$2" "$3"
}

say "Cấu hình BE ($BE/.env)"
# .env chép từ Windows có CRLF: bỏ \r để giá trị (token) không dính ký tự thừa.
sed -i 's/\r$//' $BE/.env
env_default $BE/.env CAMERA_SERVICE_TOKEN "$(openssl rand -hex 32)"
env_default $BE/.env CAMERA_VIEW_TOKEN_SECRET "$(openssl rand -hex 32)"
env_default $BE/.env CAMERA_CREDENTIAL_KEY "$(openssl rand -base64 32)"
env_default $BE/.env CORS_ORIGINS "https://$API_HOST"
env_set $BE/.env NODE_ENV production
env_set $BE/.env PORT 3000
env_set $BE/.env TRUST_PROXY loopback
env_set $BE/.env CAMERA_GATEWAY_HOST "$IP"
env_set $BE/.env CAMERA_GATEWAY_REGISTER_PORT 7000
env_set $BE/.env CAMERA_MEDIA_BASE_URL "https://$MEDIA_HOST"
chmod 600 $BE/.env

say "Cấu hình máy chủ camera ($CAMERA_ENV)"
mkdir -p /etc/safenet
touch $CAMERA_ENV
chmod 600 $CAMERA_ENV
env_set $CAMERA_ENV SAFENET_API_URL "http://127.0.0.1:3000/api/v1"
env_set $CAMERA_ENV CAMERA_SERVICE_TOKEN "$(env_get $BE/.env CAMERA_SERVICE_TOKEN)"
env_set $CAMERA_ENV GATEWAY_LISTEN_IP 0.0.0.0
env_set $CAMERA_ENV GATEWAY_REGISTER_PORT 7000
env_set $CAMERA_ENV MEDIA_RTSP_BASE rtsp://127.0.0.1:8554
env_set $CAMERA_ENV DAHUA_NETSDK_LIB $CAM/netsdk/Bin/libdhnetsdk.so
env_set $CAMERA_ENV LD_LIBRARY_PATH $CAM/netsdk/Bin
env_set $CAMERA_ENV FFMPEG_BIN /usr/bin/ffmpeg
env_set $CAMERA_ENV SAFENET_MEDIA_RTSP rtsp://127.0.0.1:8554

sed -i "s#^authHTTPAddress:.*#authHTTPAddress: http://127.0.0.1:3000/api/v1/internal/media/auth#" $DEPLOY/mediamtx.yml

say "Caddy (HTTPS tự động): https://$API_HOST và https://$MEDIA_HOST"
cat > /etc/caddy/Caddyfile <<EOF
$API_HOST {
	# Route nội bộ chỉ cho dịch vụ trên máy này (gọi thẳng 127.0.0.1:3000).
	@internal path /api/v1/internal/*
	respond @internal 404
	reverse_proxy 127.0.0.1:3000
}

$MEDIA_HOST {
	reverse_proxy 127.0.0.1:8888
}
EOF

# --- Python (gateway + AI) ---------------------------------------------------
chown -R safenet:safenet $BASE
# Tệp đóng gói từ Windows mang quyền 666/777: bỏ quyền ghi của người dùng khác.
chmod -R go-w $BE $CAM
if [[ ! -x $BASE/venv/bin/python ]]; then
  say "Tạo môi trường Python"
  sudo -u safenet python3 -m venv $BASE/venv
fi
say "Cài thư viện Python (torch CPU, ultralytics...) - lần đầu mất vài phút"
sudo -u safenet $BASE/venv/bin/pip install --quiet --upgrade pip
sudo -u safenet $BASE/venv/bin/pip install --quiet --index-url https://download.pytorch.org/whl/cpu torch
sudo -u safenet $BASE/venv/bin/pip install --quiet -r $CAM/server/requirements.txt

# --- BE --------------------------------------------------------------------
say "Build BE"
# npm 10 (kèm Node 22) báo thiếu gói với package-lock.json tạo bằng npm 11, nên cố định npm 11.
sudo -u safenet bash -c "cd $BE && npx -y npm@11.6.1 ci --no-audit --no-fund && npm run build"
if $MIGRATE; then
  say "Áp migration Prisma lên database trong backend/.env"
  sudo -u safenet bash -c "cd $BE && npx prisma migrate status || true; npx prisma migrate deploy"
else
  echo "Bỏ qua migration. Kiểm tra: cd $BE && sudo -u safenet npx prisma migrate status"
fi

# --- Dịch vụ -----------------------------------------------------------------
say "Bật dịch vụ"
cp $DEPLOY/systemd/safenet-*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable safenet-api safenet-mediamtx safenet-gateway safenet-ai >/dev/null
systemctl restart safenet-api
for _ in $(seq 1 30); do
  curl -fs http://127.0.0.1:3000/api/v1/health >/dev/null && break
  sleep 2
done
curl -fs http://127.0.0.1:3000/api/v1/health >/dev/null || die "API không lên: journalctl -u safenet-api -n 50"
systemctl restart safenet-mediamtx safenet-gateway safenet-ai
systemctl reload caddy || systemctl restart caddy

say "Xong"
cat <<EOF
API:          https://$API_HOST/api/v1
Xem camera:   https://$MEDIA_HOST
Camera gọi:   $IP:7000

App Flutter: sửa .env -> API_BASE_URL=https://$API_HOST/api/v1 rồi build lại.
Log:         journalctl -u safenet-api -u safenet-gateway -u safenet-ai -u safenet-mediamtx -f
Kiểm tra:    curl https://$API_HOST/api/v1/health
EOF
