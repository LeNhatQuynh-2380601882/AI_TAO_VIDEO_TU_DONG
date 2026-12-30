# Hộp thư nạp sản phẩm hàng loạt (TikTokAutoStudio)

Mỗi lần muốn AI / bot dựng nhiều video 1 lượt cho cả tuần, tạo mỗi sản phẩm 1 thư mục con bên trong `inbox\`, ví dụ:
- `inbox\01_quan_tay_ong_suong\`
  - Thả ảnh sản phẩm gốc (`.jpg` / `.png`)
  - Tạo file `link.txt` chứa link giỏ hàng TikTok Shop (và ghi chú thêm giá/màu nếu muốn)

Sau khi dựng video + xếp lịch xong, thư mục đã xử lý sẽ được chuyển vào `inbox\_done\`.

Hoặc đơn giản hơn: gửi thẳng ảnh + link giỏ hàng của 3–5 sản phẩm ngay trong Chat AI (Orca / Antigravity / Claude Code / Cursor), AI sẽ tự đọc `AGENTS.md` + `skills/tiktok-product-video/SKILL.md` để dựng lần lượt từng video (xoay vòng phong cách + Hook 3 giây đầu chỉ nói 3s rồi ghép nhạc beat-drop) và xếp lịch khung giờ vàng 11:30 & 19:30.
