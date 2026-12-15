#!/bin/bash
# Việc 1 lần trên vm2: cài OCI CLI (dùng danh tính máy) + bật dịch vụ nền dựng trạm chi hộ payOS (bin/chiho-setup.sh).
# Dịch vụ tự thử lại 5 phút/lần tới khi có IP dành riêng + đủ khóa; tiến độ ở /chiho.txt trên trang trạng thái.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -q python3-venv >/dev/null
if [ ! -x /opt/oci/bin/oci ]; then
  python3 -m venv /opt/oci
  /opt/oci/bin/pip install -q --upgrade pip
  /opt/oci/bin/pip install -q oci-cli
fi
systemctl daemon-reload
systemctl enable --now smai-chiho-setup.service
sleep 60
cat /srv/status/chiho.txt 2>/dev/null || true
