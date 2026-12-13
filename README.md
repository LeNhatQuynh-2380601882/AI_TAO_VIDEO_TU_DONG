# TikTokAutoStudio

Studio sản xuất video sản phẩm TikTok 9:16 và tự động lên lịch đăng khung giờ vàng chạy hoàn toàn cục bộ trên Windows.

## Kiến trúc hệ thống

- **Hình ảnh & Chuyển động (1A):** 5–6 ảnh cảnh 9:16 (tạo từ Nano Banana ở runtime) + chuyển động mượt (zoom/pan xen kẽ trên canvas độ phân giải cao) + chuyển cảnh `xfade` nhanh (`0.25s`) + Hook banner 5 giây đầu + nhãn chỉ mũi tên Giỏ hàng vàng góc dưới-trái ở cảnh CTA + nhạc nền tinh tế + phụ đề tiếng Việt động nằm trọn trong TikTok Safe Zone.
- **Giọng đọc tiếng Việt (2A):** `edge-tts` Neural voice (mặc định `vi-VN-HoaiMyNeural`, tốc độ `+10%`) làm engine chính, tự động fallback sang `gTTS` (`lang="vi"` + FFmpeg `atempo=1.10`) khi Microsoft Edge TTS gặp lỗi kết nối/1006, ghi nhận `tts_engine` trong `timeline.json` và `qc_report.json`. Tổng hợp riêng từng cảnh để đồng bộ chính xác thời lượng cảnh và phụ đề `.ass`.
- **Đăng tải & Fallback (3A):** Tích hợp TikTok Content Posting API (Inbox/Drafts `/v2/post/publish/inbox/video/init/` upload theo chunk) khi `.env` có `TIKTOK_ACCESS_TOKEN`; tự động fallback tạo gói `ready_to_post.txt` kèm thông báo JSON khi chưa cấu hình OAuth.
- **Tự động lên lịch (4):** Tự động xếp hàng vào các khung giờ vàng (mặc định `11:30` và `19:30` theo múi giờ `Asia/Ho_Chi_Minh`, tối thiểu trước 10 phút, không trùng lịch) chỉ khi cả `policy_report.json` và `qc_report.json` đều đạt `PASS`.

---

## Cài đặt nhanh

```powershell
# Kích hoạt môi trường ảo có sẵn (Python 3.14)
D:\TikTokAutoStudio\.venv\Scripts\Activate.ps1

# Hoặc cài đặt lại thư viện
D:\TikTokAutoStudio\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Yêu cầu hệ thống:
- Python 3.14 (`.venv`)
- `ffmpeg` và `ffprobe` có trong `PATH`
- Font tiếng Việt Windows (`C:\Windows\Fonts\arialbd.ttf` hoặc `segoeuib.ttf`)

---

## Cấu trúc `job.json`

Đặt mỗi chiến dịch video trong một thư mục con dưới `jobs/<job_id>/` gồm `job.json` và thư mục ảnh `scenes/`:

```json
{
  "job_id": "binh_giu_nhiet_01",
  "product_name": "Bình Giữ Nhiệt Inox 316 600ml",
  "category": "home_living",
  "strict_mode": false,
  "hook_banner": "BÌNH GIỮ NHIỆT INOX 316 ĐÁNG MUA NHẤT?",
  "cta_text": "BẤM GIỎ HÀNG GÓC TRÁI",
  "caption": "Bình giữ nhiệt inox 316 dung tích 600ml, nắp bật một chạm chống tràn, gọn nhẹ mang đi làm và đi học.",
  "hashtags": [
    "#binhgiunhiet",
    "#inox316",
    "#dogiadung",
    "#tiktokshop",
    "#reviewdodung"
  ],
  "cart_url": "https://shop.tiktok.com/view/product/1729485739201",
  "voice": "vi-VN-HoaiMyNeural",
  "voice_rate": "+10%",
  "scenes": [
    {
      "id": "scene_01",
      "image": "scenes/scene_01.png",
      "narration": "Nắng nóng mà nước đá tan nhanh quá? Xem ngay bình giữ nhiệt inox 316 siêu gọn này!",
      "cta_arrow": false
    },
    {
      "id": "scene_02",
      "image": "scenes/scene_02.png",
      "narration": "Ruột bình bằng inox 316 dày dặn, giúp giữ lạnh tới mười hai tiếng và giữ ấm suốt cả buổi.",
      "cta_arrow": false
    },
    {
      "id": "scene_05",
      "image": "scenes/scene_05.png",
      "narration": "Bấm vào giỏ hàng góc trái màn hình để chọn màu bạn thích ngay hôm nay nhé!",
      "cta_arrow": true,
      "cta_text": "BẤM GIỎ HÀNG GÓC TRÁI"
    }
  ]
}
```

### Lưu ý về Policy Guard
- Tự động chặn: cam kết y tế/phóng đại (`chữa khỏi`, `trị dứt điểm`, `đặc trị`, `100% hiệu quả`, `cam kết hoàn tiền`, `giảm cân thần tốc`, `trắng da cấp tốc`, `rẻ nhất thị trường`, `hàng fake/rep`...), nhắc nền tảng đối thủ (`Shopee`, `Lazada`, `Tiki`, `Sendo`, `Facebook`, `Zalo`, `Telegram`), số điện thoại, link ngoài TikTok.
- Khi `category` thuộc nhóm nhạy cảm (`cosmetics`, `health`, `food`, `mỹ phẩm`, `sức khỏe`, `thực phẩm`...) hoặc bật `--strict`, Policy Guard tự bật **Strict Mode** kiểm tra chặt thêm các từ khóa như `trị mụn`, `trị nám`, `đốt mỡ`, `giảm X kg`, `kích trắng`...
- Kiểm tra độ dài Hook Scene 1 (mục tiêu `<= 22` từ cho 5 giây đầu), tổng số từ, số hashtag và tính hợp lệ của `cart_url` (`https://...tiktok.com`).

---

## Hướng dẫn sử dụng CLI

Tất cả lệnh chạy qua `.venv\Scripts\python.exe cli.py ...`:

```powershell
# 1. Kiểm tra chính sách TikTok Shop (tạo policy_report.json)
.\.venv\Scripts\python.exe cli.py check-policy jobs\my_product\job.json

# 2. Dựng video hoàn chỉnh 1080x1920 30fps -14 LUFS + cover.png + Technical QC
.\.venv\Scripts\python.exe cli.py build jobs\my_product\job.json

# 2b. Dựng video và tự động xếp lịch ngay nếu Policy + QC đều PASS
.\.venv\Scripts\python.exe cli.py build jobs\my_product\job.json --auto-schedule

# 3. Xếp lịch thủ công một job đã PASS vào khung giờ vàng kế tiếp
.\.venv\Scripts\python.exe cli.py schedule jobs\my_product

# 4. Xem hàng đợi lịch đăng (hỗ trợ --json và --due-only cho tác vụ tự động)
.\.venv\Scripts\python.exe cli.py queue --json
.\.venv\Scripts\python.exe cli.py queue --due-only --json

# 5. Xử lý các job tới giờ đăng (TikTok Inbox API hoặc tạo ready_to_post.txt)
.\.venv\Scripts\python.exe cli.py publish-due --json

# 6. Chạy kiểm thử đầu-cuối (TTS thật + FFmpeg render thật + QC thật)
.\.venv\Scripts\python.exe cli.py smoke-test --extract-frames
```

---

## Cấu hình khung giờ vàng & TikTok Safe Zone (`config.json`)

Chỉnh trực tiếp file [config.json](config.json):
- `timezone`: `"Asia/Ho_Chi_Minh"`
- `golden_hours`: `["11:30", "19:30"]` (có thể thêm/bớt khung giờ `HH:MM`)
- `min_lead_minutes`: `10` (chỉ chọn slot cách hiện tại ít nhất 10 phút)
- `tts.default_voice`: `"vi-VN-HoaiMyNeural"`, `tts.voice_rate`: `"+10%"`
- `video`: `1080x1920`, `30fps`, `libx264` (`yuv420p`), `aac 48kHz`, chuẩn âm lượng `-14.0 LUFS`
- `safe_zone`: `top: 260`, `bottom: 480`, `right: 180`, `left: 60`
  - Hook banner 5s hiển thị tại vùng trên an toàn (`y ~ 285px`)
  - Phụ đề `.ass` hiển thị với `MarginV >= 500` (mặc định `610`), `MarginR >= 185` (`190`), `MarginL >= 65` (`70`)
  - Nhãn chỉ Giỏ hàng vàng ở cảnh CTA nằm gọn phía dưới phụ đề và ngay trên vùng giỏ hàng góc dưới-trái (`y ~ 1330..1432`), không đè phụ đề hay UI TikTok.

---

## Thư mục nhạc nền (`assets/bgm/`)

- Đặt file nhạc nền không bản quyền (`.mp3`, `.wav`, `.m4a`, `.ogg`) vào `D:\TikTokAutoStudio\assets\bgm\`.
- Hệ thống tự động lấy nhạc nền đầu tiên trong thư mục (hoặc dùng trường `bgm_path` trong `job.json`), tự lặp/cắt khớp độ dài video và giảm âm lượng dịu nhẹ dưới giọng đọc (`-22 dB`).
- Nếu thư mục `assets/bgm/` chưa có file nhạc, hệ thống tự tổng hợp một lớp nhạc nền ambient êm dịu kèm hiệu ứng whoosh nhẹ mở đầu.

---

## Thiết lập TikTok Open API (Content Posting API)

1. Tạo ứng dụng tại [TikTok for Developers](https://developers.tiktok.com/), bật sản phẩm **Content Posting API** với các quyền `video.upload` và `video.publish`.
2. Sao chép `.env.example` thành `.env` và điền `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_REDIRECT_URI`:
   ```powershell
   Copy-Item .env.example .env
   ```
3. Tạo đường dẫn cấp quyền OAuth:
   ```powershell
   .\.venv\Scripts\python.exe cli.py tiktok-auth-url
   ```
4. Mở đường dẫn vừa in ra trên trình duyệt, đăng nhập tài khoản TikTok và chấp thuận quyền. Sao chép tham số `code` trên URL callback.
5. Đổi `code` lấy `access_token` và `refresh_token`:
   ```powershell
   .\.venv\Scripts\python.exe cli.py tiktok-exchange-code --code "<MA_CODE>"
   ```
6. Dán `access_token` và `refresh_token` vào `.env` (`TIKTOK_ACCESS_TOKEN=...`, `TIKTOK_REFRESH_TOKEN=...`, `TIKTOK_PUBLISH_MODE=inbox`).
7. Khi chạy `publish-due`, video đến giờ sẽ được đẩy thẳng vào mục **Inbox / Bản nháp (Drafts)** trên ứng dụng TikTok để bạn kiểm tra nhanh và nhấn đăng kèm Giỏ hàng vàng. Nếu chưa cấu hình token, hệ thống tự tạo `ready_to_post.txt` trong thư mục job để đăng thủ công thuận tiện.

---

## Chạy bộ kiểm thử tự động

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
