#!/bin/bash
# SMAI — dựng máy Oracle lần đầu (cloud-init gọi 1 lần). Dùng: bootstrap.sh <vm1|vm2>
# Không chứa bí mật. Khóa riêng (chuyển kín, triển khai) được TẠO NGAY TRÊN MÁY và không bao giờ rời máy.
set -euxo pipefail
VM="${1:?thieu ten may (vm1|vm2)}"
export DEBIAN_FRONTEND=noninteractive
mkdir -p /etc/smai /srv/infra /srv/keys /srv/src /srv/env /srv/state /srv/logs /srv/status /srv/caddy /root/.ssh
chmod 700 /srv/keys /srv/logs /root/.ssh
echo "$VM" > /etc/smai/vm
timedatectl set-timezone Asia/Ho_Chi_Minh || true

# 1) Bộ nhớ đệm 4 GB (dựng Next.js tốn RAM) — chỉ dùng khi thật cần
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
echo 'vm.swappiness=10' > /etc/sysctl.d/90-smai.conf && sysctl -p /etc/sysctl.d/90-smai.conf || true

# 2) Tường lửa trong máy (ảnh Ubuntu của Oracle chặn hết trừ cổng 22):
#    mở cổng 80 cho TRANG TRẠNG THÁI công khai; bỏ luật REJECT ở FORWARD để Docker ra mạng được.
iptables -C INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 80 -j ACCEPT
iptables -D FORWARD -j REJECT --reject-with icmp-host-prohibited 2>/dev/null || true
(command -v netfilter-persistent >/dev/null && netfilter-persistent save) || true

# 3) Gói cần thiết
apt-get update -y
apt-get install -y ca-certificates curl git openssh-client python3 python3-cryptography jq

# 4) Docker (bộ cài chính thức) + xoay vòng nhật ký
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'J'
{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" } }
J
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
systemctl restart docker

# 5) cloudflared (đường hầm Cloudflare — không cần mở cổng vào cho app)
ARCH=$(dpkg --print-architecture)
if ! command -v cloudflared >/dev/null; then
  curl -fsSL -o /tmp/cloudflared.deb "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}.deb"
  dpkg -i /tmp/cloudflared.deb
fi

# 6) Khóa máy chủ của GitHub — lấy qua HTTPS có kiểm chứng (không tin mù lần đầu)
curl -fsSL https://api.github.com/meta | python3 -c "import json,sys; print('\n'.join('github.com '+k for k in json.load(sys.stdin)['ssh_keys']))" > /root/.ssh/known_hosts_github
chmod 600 /root/.ssh/known_hosts_github

# 7) Hạ tầng (repo công khai, không bí mật)
if [ ! -d /srv/infra/.git ]; then
  rm -rf /srv/infra && git clone --depth 20 https://github.com/shoppingstarvn-cloud/canh-gac.git /srv/infra
fi

# 8) Ảnh nền
docker pull caddy:2 || true
docker pull caddy:2-alpine || true
docker pull node:22-slim || true

# 9) Người quản gia chạy mỗi phút
cp /srv/infra/oracle/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now smai-agent.timer
python3 /srv/infra/oracle/bin/agent.py || true

IP=$(curl -fsS https://ifconfig.me || echo '?')
echo "=============================================================="
echo " SMAI BOOTSTRAP XONG (${VM}) — trang trạng thái: http://${IP}/"
echo "=============================================================="
