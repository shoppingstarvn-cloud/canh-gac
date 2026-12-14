#!/bin/bash
# Việc 1 lần trên vm1: chạy vòng SĂN MÁY A1 Always Free ngay trên máy này (thay Cloud Shell hay bị ngắt khi rảnh).
# Dùng DANH TÍNH MÁY (instance principal, nhóm "smai-may" + chính sách "smai-may-san-a1") — KHÔNG có khóa bí mật nào.
# Tạo được đủ 2 máy (smai-a1-vm1, smai-a1-vm2) thì dịch vụ tự dừng. Nhật ký gọn (không OCID) ở /srv/status/a1-hunt.txt.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -q python3-venv >/dev/null
if [ ! -x /opt/oci/bin/oci ]; then
  python3 -m venv /opt/oci
  /opt/oci/bin/pip install -q --upgrade pip
  /opt/oci/bin/pip install -q oci-cli
fi
TEN=$(curl -fsS -H 'Authorization: Bearer Oracle' http://169.254.169.254/opc/v2/instance/compartmentId)
mkdir -p /srv/state/a1-hunt
cat > /etc/smai/a1-hunt.env <<EOF
OCI_TENANCY=$TEN
OCI_CLI_AUTH=instance_principal
PREFIX=smai-a1-
SLEEP=90
PATH=/opt/oci/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
EOF
cat > /usr/local/bin/smai-a1-hunt <<'EOF'
#!/bin/bash
# Chạy oci-launch.sh (bản mới nhất trong repo hạ tầng), ghi nhật ký riêng + 1 dòng trạng thái công khai không có OCID.
cd /srv/state/a1-hunt
bash /srv/infra/oracle/oci-launch.sh 2>&1 | while IFS= read -r l; do
  echo "$(date '+%F %T') $l" >> /var/log/smai-a1-hunt.log
  case "$l" in *ocid1.*) ;; *) echo "$(date '+%F %T') $l" > /srv/status/a1-hunt.txt ;; esac
done
exit "${PIPESTATUS[0]}"
EOF
chmod 755 /usr/local/bin/smai-a1-hunt
cat > /etc/systemd/system/smai-a1-hunt.service <<'EOF'
[Unit]
Description=ShopMartAI - san may A1 Always Free (tu dung khi tao du 2 may)
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/smai/a1-hunt.env
ExecStart=/usr/local/bin/smai-a1-hunt
Restart=on-failure
RestartSec=300
Nice=10

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
# Kiểm danh tính máy trước khi chạy (chính sách mới có thể cần vài phút để có hiệu lực).
for i in $(seq 1 20); do
  if OCI_CLI_AUTH=instance_principal /opt/oci/bin/oci iam availability-domain list -c "$TEN" --query 'data[0].name' --raw-output >/dev/null 2>&1; then
    echo "danh tính máy OK (lần $i)"; break
  fi
  sleep 30
done
systemctl enable --now smai-a1-hunt.service
sleep 20
systemctl is-active smai-a1-hunt.service || true
cat /srv/status/a1-hunt.txt 2>/dev/null || true
