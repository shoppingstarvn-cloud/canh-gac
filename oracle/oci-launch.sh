#!/bin/bash
# Chạy trong Oracle Cloud Shell (đã đăng nhập sẵn, không cần khóa).
# Tạo 2 máy (mặc định Ampere A1 Always Free 1 OCPU · 6 GB · đĩa 80 GB) tên smai-vm1, smai-vm2 trong mạng smai-vcn.
# Cầu nối khi A1 hết chỗ: SHAPE=VM.Standard.E5.Flex MEM=8 bash oci-launch.sh  (trả bằng tín dụng dùng thử $300, không trừ thẻ).
# Săn A1 song song với tên khác: PREFIX=smai-a1- bash oci-launch.sh
# Oracle hay báo "Out of capacity" ở Singapore → tự thử lại mỗi 60 giây cho tới khi được.
# Không tạo trùng: máy đã có (kể cả đang khởi tạo) thì bỏ qua.
set -u
T="${OCI_TENANCY:?thieu OCI_TENANCY - hay chay trong Cloud Shell}"
C="1cd6db381d2c395b286410749c6ae3a17ec43a06"
H="b6d798669eabf53b37d7c947c64d559809284c13b2ae8e77d046cb8924ca2424"
SLEEP="${SLEEP:-60}"
SHAPE="${SHAPE:-VM.Standard.A1.Flex}"   # A1 = Always Free (Arm). E5/E4 = AMD, chạy bằng tín dụng dùng thử (không trừ tiền thẻ).
OCPUS="${OCPUS:-1}"
MEM="${MEM:-6}"
PREFIX="${PREFIX:-smai-}"               # tên máy = PREFIX + vm1/vm2

AD=$(oci iam availability-domain list -c "$T" --query 'data[0].name' --raw-output)
SUB=$(oci network subnet list -c "$T" --all --query "data[?\"display-name\"=='public subnet-smai-vcn'].id | [0]" --raw-output)
IMG=$(oci compute image list -c "$T" --all --operating-system "Canonical Ubuntu" --operating-system-version "24.04" \
      --shape "$SHAPE" --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)
IMGNAME=$(oci compute image get --image-id "$IMG" --query 'data."display-name"' --raw-output)
echo "AD=$AD  SHAPE=$SHAPE ${OCPUS}OCPU/${MEM}GB  ten=${PREFIX}vm*"
echo "Mang con: ${SUB:0:40}..."
echo "Anh he dieu hanh: $IMGNAME"
[ -n "$SUB" ] && [ "$SUB" != "null" ] || { echo "Khong thay mang con 'public subnet-smai-vcn'"; exit 1; }

ton_tai() {  # 0 = đã có máy (chưa bị xóa); 1 = chưa có. Không có máy nào thì Oracle trả rỗng.
  local x
  x=$(oci compute instance list -c "$T" --all --display-name "${PREFIX}$1" \
      --query "length(data[?\"lifecycle-state\"!='TERMINATED' && \"lifecycle-state\"!='TERMINATING'])" --raw-output 2>/dev/null)
  [[ "$x" =~ ^[0-9]+$ ]] && [ "$x" -gt 0 ]
}

for vm in ${VMS:-vm1 vm2}; do
  cat > "ci-$vm.sh" <<EOF
#!/bin/bash
# ShopMartAI - khoi tao may Oracle $vm. Khong chua bi mat.
C=$C
curl -fsSL "https://raw.githubusercontent.com/shoppingstarvn-cloud/canh-gac/\$C/oracle/bootstrap.sh" -o /root/smai-bootstrap.sh
echo "$H  /root/smai-bootstrap.sh" | sha256sum -c - || exit 1
bash /root/smai-bootstrap.sh $vm > /var/log/smai-bootstrap.log 2>&1
tail -n 4 /var/log/smai-bootstrap.log > /dev/ttyS0 || true
EOF
  n=0
  while true; do
    if ton_tai "$vm"; then echo "$(date '+%H:%M:%S') ${PREFIX}$vm DA CO — bo qua"; break; fi
    n=$((n+1))
    out=$(oci compute instance launch -c "$T" --availability-domain "$AD" --display-name "${PREFIX}$vm" \
          --shape "$SHAPE" --shape-config "{\"ocpus\":$OCPUS,\"memoryInGBs\":$MEM}" \
          --image-id "$IMG" --subnet-id "$SUB" --assign-public-ip true --boot-volume-size-in-gbs 80 \
          --user-data-file "ci-$vm.sh" 2>&1)
    if echo "$out" | grep -q '"lifecycle-state"'; then
      echo "$(date '+%H:%M:%S') DA TAO ${PREFIX}$vm ($SHAPE) sau $n lan thu 🎉"
      break
    fi
    ly_do=$(echo "$out" | grep -o 'Out of host capacity\|Out of capacity\|LimitExceeded\|TooManyRequests\|"message": "[^"]*"' | head -1)
    echo "$(date '+%H:%M:%S') ${PREFIX}$vm lan $n: ${ly_do:-loi khac} — thu lai sau ${SLEEP}s"
    sleep "$SLEEP"
  done
done
echo "XONG"
