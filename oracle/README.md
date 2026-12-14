# Hạ tầng Oracle — "Một cửa, hai nhà"

Hai máy **Oracle Cloud Always Free** (Arm A1, 1 OCPU · 6 GB mỗi máy, vùng Singapore) chạy các app của ShopMartAI.
Cloudflare (miễn phí) đứng trước làm cửa: DNS, HTTPS, đường hầm (Cloudflare Tunnel) — máy Oracle **không mở cổng vào cho app**.

| Máy | App |
|---|---|
| vm1 | Marketing API (`api.shopmartai.com`), giao diện Marketing (`shopmartai.com`), BĐS Em Phương, Ngọc Linh |
| vm2 | Tải Sản Phẩm Số (`trithuc.pro.vn`, `tailieu.shopmartai.com`), Truyền cảm hứng toán, web bê tông Cửa Âu |

Hai app thu tiền (Marketing, Tải Sản Phẩm Số) nằm ở **hai máy khác nhau** → một máy hỏng không kéo sập app kia.
Mỗi app có trần RAM riêng (Docker `--memory`) → một app phình không bóp chết app cùng máy.

## Cách chạy (GitOps — máy tự kéo, không ai SSH vào sửa tay)

- `bootstrap.sh <vm>`: chạy 1 lần khi tạo máy (cloud-init). Cài Docker, cloudflared, tạo khóa **ngay trên máy**.
- `bin/agent.py`: "người quản gia", chạy mỗi phút (`smai-agent.timer`):
  1. kéo repo này (`oracle/`) → biết máy mình chạy app nào (`apps.json`);
  2. kéo mã từng app bằng **khóa triển khai chỉ-đọc** (deploy key, mỗi repo 1 khóa, khóa riêng không rời máy);
  3. nhận biến môi trường bằng **chuyển kín** (xem dưới) — chỉ 1 lần;
  4. dựng ảnh Docker → chạy ở ô trống (xanh/lục) → kiểm sức khỏe → Caddy chuyển sang ô mới → tắt ô cũ.
     Ô mới hỏng thì **giữ nguyên bản cũ đang chạy**, 30 phút sau mới thử lại;
  5. đường hầm Cloudflare: đường thử `*.trycloudflare.com` (chưa có tên miền), hoặc đường hầm có tên khi đã đăng nhập Cloudflare;
  6. chạy việc 1 lần trong `jobs/all/` và `jobs/<vm>/` (đầu ra công khai ở trang trạng thái → **không in bí mật**);
  7. ghi trang trạng thái công khai `http://<IP máy>/` (chỉ khóa CÔNG KHAI, trạng thái, mã commit — không nhật ký app).
- Sửa `apps.json` hoặc đẩy commit vào nhánh app đang theo dõi → máy tự triển khai trong ~1–5 phút.

## Chuyển kín biến môi trường (không ai nhìn thấy bí mật)

1. Máy tạo cặp khóa X25519; khóa riêng ở `/srv/keys/sealed.key` (chỉ root), khóa công khai hiện trên trang trạng thái.
2. Ghim khóa công khai vào đường tạm của từng app (`/__sealed-env` hoặc `/api/sealed-env`, tự hết hạn 21/12/2026) và deploy bản Vercel.
3. Máy gọi đường đó, nhận **bản mã hóa** (X25519 + HKDF-SHA256 + AES-256-GCM), tự giải → `/srv/env/<app>.json` (quyền 0640).
4. Xong thì **xóa đường tạm** khỏi mã app.

Bí mật vào app qua tệp gắn chỉ-đọc + `NODE_OPTIONS=--require /run/smai/env-preload.cjs` → không lộ qua `docker inspect`.
Next.js nhận biến lúc dựng qua BuildKit secret (không nằm lại trong lớp ảnh).

## Chuyển tên miền (từng app một)

1. Tên miền đã ở Cloudflare (đổi nameserver tại nhà đăng ký) — bản ghi cũ giữ nguyên, vẫn trỏ Vercel.
2. Tạo tệp `/etc/smai/want-cloudflare-login` (qua job) → trang trạng thái hiện link đăng nhập Cloudflare → anh bấm cho phép 1 lần mỗi máy.
3. Máy tạo đường hầm `smai-<vm>` và trỏ `test_host` (vd `bds-oracle.shopmartai.com`) để thử thật.
4. Thử xong: đặt `"live": true` cho app → máy tự trỏ tên miền thật sang đường hầm (`--overwrite-dns`).
5. **Quay lui**: đặt lại `"live": false` không đủ — sửa bản ghi DNS về Vercel (bật lại dự án Vercel đã tạm dừng).

## Giới hạn thật

- Oracle có thể thu hồi máy Always Free "rảnh" (7 ngày CPU, mạng **và** RAM đều <20%): app giữ RAM >20% nên an toàn, nhưng không phải cam kết.
- Máy 1 OCPU: dựng Next.js mất vài phút (chạy `nice`, có 4 GB swap).
- Cloudflare miễn phí: tải lên tối đa 100 MB/yêu cầu, chờ tối đa 100 giây/yêu cầu.
