#!/bin/bash
# ShopMartAI — khởi tạo máy Oracle (vm2). Dán toàn bộ khối này vào ô "cloud-init script" khi tạo máy.
# Không chứa bí mật. Tải bootstrap.sh theo ĐÚNG commit và kiểm mã băm trước khi chạy.
C=1cd6db381d2c395b286410749c6ae3a17ec43a06
curl -fsSL "https://raw.githubusercontent.com/shoppingstarvn-cloud/canh-gac/$C/oracle/bootstrap.sh" -o /root/smai-bootstrap.sh
echo "b6d798669eabf53b37d7c947c64d559809284c13b2ae8e77d046cb8924ca2424  /root/smai-bootstrap.sh" | sha256sum -c - || exit 1
bash /root/smai-bootstrap.sh vm2 > /var/log/smai-bootstrap.log 2>&1
tail -n 4 /var/log/smai-bootstrap.log > /dev/ttyS0 || true
