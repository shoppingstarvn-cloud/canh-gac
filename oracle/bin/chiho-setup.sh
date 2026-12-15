#!/bin/bash
# TRẠM CHI HỘ payOS (thay trạm Fly) — việc nền trên máy chạy trạm. Dịch vụ smai-chiho-setup gọi lại 5 phút/lần tới khi xong.
#  1. Gắn IP CÔNG KHAI DÀNH RIÊNG (reserved, tên "smai-chiho") vào 1 IP nội bộ PHỤ của máy này
#     → payOS thấy đúng 1 IP cố định; đổi máy (vd sang A1) thì chạy lại là IP tự đi theo, không phải khai lại ở payOS.
#  2. Tạo biến môi trường cho trạm từ app Tải Sản Phẩm Số trên CHÍNH máy này (không ai nhìn thấy, không in bí mật):
#       RELAY_SECRET = PAYOUT_RELAY_SECRET (giống trạm Fly → app chỉ cần đổi PAYOUT_RELAY_URL)
#       PAYOS_PAYOUT_* = khóa Kênh chi payOS đã lưu trong CSDL Tải Sản Phẩm Số (bảng finance_settings, khóa payout_cfg)
# Dùng DANH TÍNH MÁY (instance principal) — cần chính sách: Allow dynamic-group smai-may to manage public-ips in tenancy
# Trang trạng thái công khai: /srv/status/chiho.txt (chỉ IP công khai + tiến độ, KHÔNG OCID, KHÔNG bí mật).
set -uo pipefail
export OCI_CLI_AUTH=instance_principal PATH=/opt/oci/bin:$PATH SUPPRESS_LABEL_WARNING=True
OUT=/srv/status/chiho.txt
EG=/etc/smai/chiho-egress.json
ENVF=/srv/env/chiho.json
NAME=smai-chiho
say() { echo "$(date '+%F %T') $*" | tee -a /var/log/smai-chiho.log >/dev/null; echo "$(date '+%F %T') $*" > "$OUT"; }
H='Authorization: Bearer Oracle'; MD=http://169.254.169.254/opc/v2
TEN=$(curl -fsS -H "$H" $MD/instance/compartmentId) || { say "chưa đọc được thông tin máy"; exit 1; }
VNICS=$(curl -fsS -H "$H" $MD/vnics/) || { say "chưa đọc được card mạng"; exit 1; }
VNIC=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])[0]["vnicId"])' "$VNICS")
CIDR=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])[0]["subnetCidrBlock"])' "$VNICS")
IFACE=$(ip route show default | awk '{print $5; exit}')

# ---------- 1. IP nội bộ phụ trên card mạng chính ----------
PRIV_ID=$(oci network private-ip list --vnic-id "$VNIC" --all --query "data[?\"display-name\"=='$NAME'].id | [0]" --raw-output 2>/dev/null)
if [ -z "$PRIV_ID" ] || [ "$PRIV_ID" = "null" ]; then
  PRIV_ID=$(oci network vnic assign-private-ip --vnic-id "$VNIC" --display-name "$NAME" --query 'data.id' --raw-output 2>&1) \
    || { say "chưa tạo được IP nội bộ phụ: $(echo "$PRIV_ID" | grep -o '"code": "[^"]*"' | head -1)"; exit 1; }
fi
PRIV_IP=$(oci network private-ip get --private-ip-id "$PRIV_ID" --query 'data."ip-address"' --raw-output)

# ---------- 2. IP công khai dành riêng ----------
LIM=$(oci limits resource-availability get -c "$TEN" --service-name vcn --limit-name reserved-public-ip-count \
      --query 'join(`/`, [to_string(data.used), to_string(data.available)])' --raw-output 2>/dev/null || echo "?")
PUBJ=$(oci network public-ip list -c "$TEN" --scope REGION --lifetime RESERVED --all 2>&1) \
  || { say "chờ quyền: thêm dòng 'Allow dynamic-group smai-may to manage public-ips in tenancy' ($(echo "$PUBJ" | grep -o '"code": "[^"]*"' | head -1); hạn mức IP dành riêng đã dùng/còn: $LIM)"; exit 1; }
PUB=$(python3 -c '
import json, sys
t = sys.stdin.read(); d = json.loads(t[t.find("{"):]) if "{" in t else {}
m = [x for x in d.get("data", []) if x.get("display-name") == sys.argv[1]]
print(" ".join(str(m[0].get(k) or "-") for k in ("id", "ip-address", "private-ip-id")) if m else "")' "$NAME" <<<"$PUBJ")
read -r PUB_ID PUB_IP PUB_PRIV <<<"${PUB:-}"
if [ -z "${PUB_ID:-}" ] || [ "$PUB_ID" = "null" ]; then
  R=$(oci network public-ip create -c "$TEN" --lifetime RESERVED --display-name "$NAME" --private-ip-id "$PRIV_ID" \
      --query 'data."ip-address"' --raw-output 2>&1) \
    || { say "chưa tạo được IP dành riêng ($(echo "$R" | grep -o '"code": "[^"]*"\|NotAuthorized[A-Za-z]*\|LimitExceeded' | head -1); hạn mức đã dùng/còn: $LIM)"; exit 1; }
  PUB_IP=$R
elif [ "${PUB_PRIV:-}" != "$PRIV_ID" ]; then
  R=$(oci network public-ip update --public-ip-id "$PUB_ID" --private-ip-id "$PRIV_ID" --query 'data."ip-address"' --raw-output 2>&1) \
    || { say "chưa chuyển được IP dành riêng sang máy này ($(echo "$R" | grep -o '"code": "[^"]*"' | head -1))"; exit 1; }
fi
[[ "$PUB_IP" =~ ^[0-9.]+$ ]] || { say "IP dành riêng chưa rõ: $PUB_IP"; exit 1; }
python3 - "$EG" "$PRIV_IP" "${CIDR#*/}" "$IFACE" "$PUB_IP" <<'PY'
import json, os, sys
p, ip, pfx, dev, pub = sys.argv[1:]
d = {'private_ip': ip, 'prefix': int(pfx), 'iface': dev, 'public_ip': pub}
old = json.load(open(p)) if os.path.exists(p) else None
if old != d:
    json.dump(d, open(p + '.tmp', 'w')); os.replace(p + '.tmp', p)
PY

# ---------- 3. Biến môi trường của trạm (lấy từ Tải Sản Phẩm Số trên máy này) ----------
C=$(docker ps --filter label=smai.app=tsps --format '{{.Names}}' | head -1)
[ -n "$C" ] || { say "IP dành riêng: $PUB_IP — chờ app Tải Sản Phẩm Số chạy để lấy khóa"; exit 1; }
TMP=$(mktemp /run/smai-chiho-XXXX.json); chmod 600 "$TMP"
docker exec -w /app "$C" node -e '
const { pgGet } = require("./database/db");
pgGet("SELECT value FROM finance_settings WHERE key = ?", ["payout_cfg"]).then(r => {
  let v = {}; try { v = r && r.value ? JSON.parse(r.value) : {}; } catch {}
  const e = process.env;
  process.stdout.write("\n@@SMAI@@" + JSON.stringify({
    RELAY_SECRET: e.PAYOUT_RELAY_SECRET || "",
    PAYOS_PAYOUT_CLIENT_ID: v.client_id || e.PAYOS_PAYOUT_CLIENT_ID || "",
    PAYOS_PAYOUT_API_KEY: v.api_key || e.PAYOS_PAYOUT_API_KEY || "",
    PAYOS_PAYOUT_CHECKSUM_KEY: v.checksum_key || e.PAYOS_PAYOUT_CHECKSUM_KEY || "" }) + "\n");
  process.exit(0);
}).catch(() => { process.stdout.write("\n@@SMAI@@{}\n"); process.exit(0); });
' 2>/dev/null > "$TMP"
MISS=$(python3 - "$TMP" "$ENVF" <<'PY'
import json, os, sys
src, dst = sys.argv[1:]
line = [l for l in open(src, encoding='utf-8', errors='replace') if l.startswith('@@SMAI@@')]
d = json.loads(line[-1][8:]) if line else {}
need = ['RELAY_SECRET', 'PAYOS_PAYOUT_CLIENT_ID', 'PAYOS_PAYOUT_API_KEY', 'PAYOS_PAYOUT_CHECKSUM_KEY']
miss = [k for k in need if not d.get(k)]
if not miss:
    d = {k: d[k] for k in need}
    old = json.load(open(dst)) if os.path.exists(dst) else None
    if old != d:
        fd = os.open(dst + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
        with os.fdopen(fd, 'w') as f: json.dump(d, f)
        os.chown(dst + '.tmp', 0, 1000); os.replace(dst + '.tmp', dst)
print(' '.join(miss))
PY
)
rm -f "$TMP"
if [ -n "$MISS" ]; then say "IP dành riêng: $PUB_IP (hạn mức đã dùng/còn: $LIM) — thiếu khóa: $MISS"; exit 1; fi
say "XONG — IP dành riêng của trạm chi hộ: $PUB_IP (hạn mức đã dùng/còn: $LIM). Đủ 4 khóa."
exit 0
