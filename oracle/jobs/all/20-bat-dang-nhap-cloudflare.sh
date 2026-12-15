#!/bin/bash
# Việc 1 lần: bật bước đăng nhập Cloudflare cho đường hầm có tên.
# Agent thấy tệp này sẽ chạy `cloudflared tunnel login` và hiện link ở /status.json (cloudflare.login_url).
set -euo pipefail
mkdir -p /etc/smai
touch /etc/smai/want-cloudflare-login
echo "đã bật bước đăng nhập Cloudflare — xem login_url trên trang trạng thái"
