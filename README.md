# Canh gác 24/7 — hệ sinh thái ShopMartAI

Mỗi 5 phút, GitHub Actions kiểm tra các website và database trong `muc-tieu.json`.
- Hỏng 3 lần liên tiếp → mở phiếu (Issue) nhãn `su-co`, GitHub gửi email báo.
- Hồi phục → tự đóng phiếu.
- Trạng thái mới nhất: `trang-thai.json`.

Sửa danh sách: chỉnh `muc-tieu.json` (tên, url, mã trạng thái chấp nhận, chữ phải có).

**Neon Free ngủ khi rảnh (100 giờ máy/tháng)** → mục 5 phút/lần chỉ gọi đường KHÔNG chạm CSDL
(`/health`, `/api/health`). Đường CÓ chạm CSDL (vd `/api/public/menus`) đặt `"moi_phut": 60`
để chỉ kiểm 1 giờ/lần, kèm `"chua"` để bắt cả lỗi "trả 200 nhưng rỗng dữ liệu" (kiểu sự cố 402).
Kiểm hỏng thì lượt sau (5 phút) kiểm lại ngay cho tới khi lành.
Kho này không chứa mật khẩu hay khóa nào.
