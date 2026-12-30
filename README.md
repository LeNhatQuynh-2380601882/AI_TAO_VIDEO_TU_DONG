# TikTokAutoStudio

**Xưởng sản xuất video sản phẩm TikTok Affiliate 9:16 & tự động lên lịch đăng khung giờ vàng** — đóng gói di động 100%, clone về bất kỳ máy Windows nào và chạy ngay không cần cấu hình lại hay giải thích lại quy tắc cho AI.

---

## Chuyển sang máy tính mới trong 3 bước (Quick Start)

### Bước 1: Clone kho lưu trữ
```powershell
git -c http.sslBackend=openssl clone https://github.com/LeNhatQuynh-2380601882/AI_TAO_VIDEO_TU_DONG.git TikTokAutoStudio
cd TikTokAutoStudio
```
*(Trên Windows, cờ `-c http.sslBackend=openssl` tránh lỗi chứng chỉ `schannel` `SEC_E_UNTRUSTED_ROOT`.)*

### Bước 2: Chạy cài đặt 1 chạm (`setup.bat` hoặc `setup.ps1`)
Nhấp đúp **`setup.bat`** (hoặc chạy `.\setup.ps1` trong PowerShell). Script tự động:
1. Kiểm tra Python 3.10+ và `ffmpeg`/`ffprobe` (nhắc lệnh `winget install Gyan.FFmpeg` nếu thiếu).
2. Tạo `.venv` và cài toàn bộ thư viện trong `requirements.txt`.
3. Khởi tạo các thư mục làm việc (`inbox\`, `inbox\_done\`, `jobs\`, `assets\bgm\`), tạo `queue.json` từ `queue.example.json` và `.env` từ `.env.example` (không bao giờ ghi đè file đã có).
4. Chạy kiểm tra sức khỏe (`cli.py --help`, `precheck_due.py`).
5. In sẵn 2 lệnh `orca automations create` **đã tự điền đường dẫn thư mục máy mới**.

### Bước 3: Nạp `.env` (hoặc đăng nhập OAuth) & mở bằng AI Agent
- **Nạp `.env` an toàn** (xem mục [Di chuyển `.env` an toàn](#di-chuyển-env-an-toàn-giữa-các-máy) bên dưới) hoặc chạy OAuth login:
  ```powershell
  .\.venv\Scripts\python.exe cli.py tiktok-auth-url
  .\.venv\Scripts\python.exe cli.py tiktok-exchange-code --code "<MA_CODE>"
  ```
- **Mở thư mục dự án trong Orca / Antigravity / Claude Code / Codex / Cursor:**
  - AI tự động đọc [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md), [skills/tiktok-product-video/SKILL.md](skills/tiktok-product-video/SKILL.md), [docs/tiktok_creative_rules.md](docs/tiktok_creative_rules.md) và [docs/AUTOMATIONS.md](docs/AUTOMATIONS.md) — nắm trọn 100% tiêu chuẩn sáng tạo và quy trình dựng video ngay lập tức!
- **(Tuỳ chọn) Cài trực tiếp 2 lịch tự động Orca & chép Skill vào Bot:**
  ```powershell
  .\setup.ps1 -InstallOrcaAutomations -BotName "<ten-bot-orca>" -BotHome "$env:USERPROFILE\.orca\bots\<ten-bot-orca>"
  ```

---

## Hệ thống tri thức AI tích hợp sẵn

| Tệp | Vai trò |
| --- | --- |
| [AGENTS.md](AGENTS.md) & [CLAUDE.md](CLAUDE.md) | Hướng dẫn vận hành đầy đủ cho mọi AI Agent (Orca, Antigravity, Claude Code, Codex, Cursor) |
| [skills/tiktok-product-video/SKILL.md](skills/tiktok-product-video/SKILL.md) | Quy trình chuẩn 7 bước từ ảnh sản phẩm + link giỏ hàng -> video 9:16 -> tự động xếp lịch |
| [docs/tiktok_creative_rules.md](docs/tiktok_creative_rules.md) | Tiêu chuẩn sáng tạo vĩnh viễn (luật 3 giây thoại -> beat-drop nhạc, 5 công thức Hook, 3 style, tạo dáng & độ chuẩn sản phẩm) |
| [docs/AUTOMATIONS.md](docs/AUTOMATIONS.md) & [docs/automations_blueprint.json](docs/automations_blueprint.json) | Blueprint 2 Orca Automations di động (`08:00` săn hàng/dựng inbox & `*/15` auto-publish giờ vàng) |
| [config.json](config.json) | Khung giờ vàng (`11:30`, `19:30`), giọng đọc mặc định, chuẩn video & TikTok Safe Zone |

---

## Kiến trúc & tính năng chính

- **Chuẩn âm thanh 3 giây thoại -> Beat-Drop nhạc:**
  - Giọng nam review nhanh, nhấn nhá **`vi-VN-NamMinhNeural`** (`rate="+24%"`, `pitch="+3Hz"`), vào thoại ngay `0.02s` kèm hiệu ứng nhấn `0.0s` SFX, kết thúc gọn trong `<= 3.0s` (Scene 1). Tự động fallback sang `gTTS` (`atempo=1.28` + Vocal Presence EQ) nếu `edge-tts` mất kết nối.
  - Từ Scene 2 trở đi chuyển thẳng sang **nhạc nền beat-drop không lời thoại** với cắt cảnh nhanh, nhãn màu gọn trong Safe Zone và mũi tên trỏ Giỏ hàng vàng ở cảnh cuối.
- **Xoay vòng 3 phong cách hình ảnh (`style` trong `job.json`):**
  - `red_split_beatdrop`: Khung chia 60/40 nền đỏ Tết `#A80B1A` + vạch trắng dọc + Hook chữ lớn.
  - `standard`: Toàn màn hình 9:16 editorial + Hook banner phía trên + nhịp nhạc beat-drop.
  - `gradient_hero_beatdrop`: Poster viral gradient Xanh Royal (`#0A47B8`) hoặc Cam Cháy (`#DF4F00`) ngay trên vùng Giỏ hàng vàng.
- **Hai cổng kiểm duyệt bắt buộc (Hard Gates):**
  - **Policy Guard (`policy_report.json`):** Chặn từ cấm TikTok Shop (y tế, cam kết tuyệt đối, nền tảng đối thủ, SĐT, link ngoài), hỗ trợ `--strict` cho mỹ phẩm/thực phẩm/sức khỏe.
  - **Technical QC (`qc_report.json`):** Kiểm tra `1080x1920`, `30fps`, `H.264 (yuv420p)`, `AAC 48kHz`, `-14 LUFS`, ảnh bìa `cover.png`, và TikTok Safe Zone.
- **Tự động lên lịch & đẩy vào TikTok Inbox/Drafts:**
  - Xếp hàng vào khung giờ vàng kế tiếp (`11:30` / `19:30` `Asia/Ho_Chi_Minh`, tối thiểu trước 10 phút, chống trùng lịch) chỉ khi Policy + QC đều `PASS`.
  - Tải thẳng lên TikTok Content Posting API (`inbox` mode, upload chunked) với **tự động làm mới `access_token`** qua `refresh_token` khi hết hạn; tự fallback tạo `ready_to_post.txt` nếu chưa gắn token.

---

## Cấu trúc `job.json`

Đặt mỗi chiến dịch video trong một thư mục con dưới `jobs\<job_id>\` gồm `job.json` và thư mục ảnh `scenes\`:

```json
{
  "job_id": "20261224_aokhoac_kaki_tet",
  "product_name": "Áo Khoác Kaki Form Hộp 4 Màu Tết",
  "category": "fashion",
  "strict_mode": false,
  "style": "gradient_hero_beatdrop",
  "hook_banner": "4 MÀU ÁO KHOÁC ĐI CHƠI TẾT CỰC BẢNH",
  "cta_text": "BẤM GIỎ HÀNG GÓC TRÁI",
  "caption": "Áo khoác kaki form hộp đứng dáng cực cuốn cho anh em diện Tết — đủ 4 phối màu dễ mặc. Ghim sẵn ở giỏ hàng góc trái nha!",
  "hashtags": [
    "#aokhoacnam",
    "#phoidotet",
    "#thoitrangnam",
    "#tiktokshop"
  ],
  "cart_url": "https://shop.tiktok.com/view/product/1729485739201",
  "voice": "vi-VN-NamMinhNeural",
  "voice_rate": "+24%",
  "voice_pitch": "+3Hz",
  "scenes": [
    {
      "id": "scene_01",
      "image": "scenes/scene_01.png",
      "narration": "Đừng mua áo đi chơi Tết nếu anh em chưa xem 4 màu này!",
      "cta_arrow": false
    },
    {
      "id": "scene_02",
      "image": "scenes/scene_02.png",
      "narration": "",
      "duration_sec": 2.4,
      "label": "TRẮNG KEM",
      "cta_arrow": false
    },
    {
      "id": "scene_05",
      "image": "scenes/scene_05.png",
      "narration": "",
      "duration_sec": 2.5,
      "label": "ĐEN PHỐI NÂU",
      "cta_arrow": true,
      "cta_text": "BẤM GIỎ HÀNG GÓC TRÁI"
    }
  ]
}
```

---

## Tham khảo lệnh CLI (chạy từ thư mục gốc dự án)

```powershell
# 1. Kiểm tra chính sách TikTok Shop -> policy_report.json
.\.venv\Scripts\python.exe cli.py check-policy jobs\<job_id>\job.json

# 2. Dựng video 1080x1920 30fps -14 LUFS + cover.png + Technical QC
.\.venv\Scripts\python.exe cli.py build jobs\<job_id>\job.json

# 2b. Dựng video và tự động xếp lịch ngay nếu Policy + QC đều PASS
.\.venv\Scripts\python.exe cli.py build jobs\<job_id>\job.json --auto-schedule

# 3. Xếp lịch thủ công một job đã PASS vào khung giờ vàng kế tiếp
.\.venv\Scripts\python.exe cli.py schedule jobs\<job_id>\job.json

# 4. Xem hàng đợi lịch đăng (hỗ trợ --json và --due-only)
.\.venv\Scripts\python.exe cli.py queue --json
.\.venv\Scripts\python.exe cli.py queue --due-only --json

# 5. Xử lý các job đến giờ đăng (TikTok Inbox API hoặc ready_to_post.txt)
.\.venv\Scripts\python.exe cli.py publish-due --json

# 6. Thiết lập & làm mới TikTok OAuth token (tự ghi đè an toàn vào .env)
.\.venv\Scripts\python.exe cli.py tiktok-auth-url
.\.venv\Scripts\python.exe cli.py tiktok-exchange-code --code "<MA_CODE>"
.\.venv\Scripts\python.exe cli.py tiktok-refresh-token

# 7. Chạy smoke-test đầu-cuối (TTS thật + FFmpeg render thật + QC thật)
.\.venv\Scripts\python.exe cli.py smoke-test --extract-frames

# 8. Chạy toàn bộ bộ kiểm thử tự động (pytest)
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Thư mục nhạc nền (`assets\bgm\`) & Inbox nạp hàng loạt (`inbox\`)

- **Nhạc nền (`assets\bgm\`):** Đặt file nhạc không bản quyền (`.mp3`, `.wav`, `.m4a`, `.ogg`) vào `assets\bgm\` (hoặc chỉ định `bgm_path` trong `job.json`). Nếu trống, hệ thống tự tổng hợp lớp nhạc nền chuẩn.
- **Nạp hàng loạt (`inbox\`):** Tạo mỗi sản phẩm 1 thư mục con trong `inbox\` (ví dụ `inbox\01_quan_tay\`) chứa ảnh gốc + file `link.txt`. Sau khi dựng & lên lịch xong, chuyển thư mục sang `inbox\_done\`.

---

## Di chuyển `.env` an toàn giữa các máy

> **QUY TẮC BẢO MẬT:** File `.env` đã bị chặn trong `.gitignore`. **KHÔNG BAO GIỜ** commit `.env`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_ACCESS_TOKEN`, hay `TIKTOK_REFRESH_TOKEN` lên GitHub.

Khi chuyển sang máy mới, chọn 1 trong 2 cách an toàn:
1. **Cách 1 (Nhanh nhất):** Sao chép trực tiếp file `.env` từ máy cũ sang thư mục dự án trên máy mới qua **USB, trình quản lý mật khẩu (Bitwarden/1Password), hoặc kênh mã hóa riêng tư** — sau đó chạy `.\.venv\Scripts\python.exe cli.py tiktok-refresh-token` để làm mới phiên nếu cần.
2. **Cách 2 (Cấp token mới trên máy mới):**
   1. Điền `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_REDIRECT_URI` (lấy từ [TikTok for Developers](https://developers.tiktok.com/)) vào `.env`.
   2. Chạy `.\.venv\Scripts\python.exe cli.py tiktok-auth-url`, mở link trên trình duyệt và chấp thuận quyền `video.upload,video.publish`.
   3. Lấy tham số `code` từ URL callback, chạy `.\.venv\Scripts\python.exe cli.py tiktok-exchange-code --code "<MA_CODE>"`.
   4. Dán `access_token` và `refresh_token` vào `.env` (`TIKTOK_PUBLISH_MODE=inbox`).

*(Ảnh biểu tượng ứng dụng 1024x1024 sẵn dùng cho TikTok Developer Portal: [app_icon_1024.png](app_icon_1024.png).)*
