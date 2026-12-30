# Orca Automations Blueprint (Portable)

Tài liệu này mô tả đầy đủ 2 lịch chạy tự động (Orca Automations) cho **TikTokAutoStudio** để khôi phục ngay trong 1 lệnh trên bất kỳ máy tính mới nào mà không cần gõ lại prompt hay luật dựng video.

Bản cấu hình dạng JSON cho script/AI: [docs/automations_blueprint.json](automations_blueprint.json).

---

## Cài tự động bằng `setup.ps1` (Khuyên dùng)

Sau khi clone repo về bất kỳ thư mục nào (ví dụ `C:\Work\TikTokAutoStudio`), chạy:

```powershell
# Tạo sẵn lệnh copy-paste với đường dẫn máy hiện tại tự động điền
.\setup.ps1

# Hoặc cài trực tiếp cả 2 automation vào Orca Bot của bạn + copy Skill & Rules vào bot home
.\setup.ps1 -InstallOrcaAutomations -BotName "<ten-bot-orca>" -BotHome "$env:USERPROFILE\.orca\bots\<ten-bot-orca>"
```

---

## Chi tiết 2 Automations

### 1. `Săn hàng Tết & tự dựng video inbox (08:00)`
- **Lịch chạy (`--trigger`):** `FREQ=DAILY;BYHOUR=8;BYMINUTE=0`
- **Múi giờ (`--timezone`):** `Asia/Ho_Chi_Minh`
- **Precheck:** Không cần (chạy mỗi sáng 08:00).
- **Nhiệm vụ:**
  1. Quét `<REPO_ROOT>\inbox\` tìm thư mục con chứa ảnh sản phẩm + `link.txt` chưa dựng dưới `<REPO_ROOT>\jobs\`.
  2. Dựng tối đa **2 sản phẩm/lượt** theo đúng chuẩn [skills/tiktok-product-video/SKILL.md](../skills/tiktok-product-video/SKILL.md) và [docs/tiktok_creative_rules.md](tiktok_creative_rules.md) (xoay vòng 3 phong cách + 5 công thức Hook, giọng nam nhanh `vi-VN-NamMinhNeural` chỉ 3 giây đầu -> nhạc beat-drop khúc sau, Policy Guard PASS + Technical QC PASS -> tự động xếp lịch `11:30` / `19:30`, sau đó chuyển thư mục đã xử lý sang `<REPO_ROOT>\inbox\_done\`).
  3. Tìm kiếm nhanh **3 sản phẩm thời trang nam Tết bán chạy trên TikTok Shop Việt Nam** (150k–450k VNĐ, hoa hồng cao) kèm từ khóa tìm trong TikTok Affiliate và gợi ý Hook 3 giây cho từng món.

**Lệnh tạo thủ công (thay `<REPO_ROOT>` và `<BOT_NAME>`):**
```powershell
orca automations create `
  --name "Săn hàng Tết & tự dựng video inbox (08:00)" `
  --bot "<BOT_NAME>" `
  --trigger "FREQ=DAILY;BYHOUR=8;BYMINUTE=0" `
  --timezone "Asia/Ho_Chi_Minh" `
  --runs-in new `
  --results-to chat `
  --prompt "Daily 08:00 Tet TikTok Affiliate Sprint for TikTokAutoStudio (<REPO_ROOT>). Step 1: Check <REPO_ROOT>\inbox\ for any subfolder containing product images and a link.txt that has not yet been built under <REPO_ROOT>\jobs\. If found, process up to 2 pending product folders right now using <REPO_ROOT>\skills\tiktok-product-video\SKILL.md and <REPO_ROOT>\docs\tiktok_creative_rules.md (rotate visual style across red_split_beatdrop / standard / gradient_hero_beatdrop, 3-second fast vi-VN-NamMinhNeural voice hook only then pure music beat-drop, natural candid athletic 6-pack and subtle blackwork tattoo styling, Policy Guard PASS, Technical QC PASS, auto-schedule into 11:30 or 19:30 slot, and move processed inbox subfolder to <REPO_ROOT>\inbox\_done\). Step 2: Run a quick web search for trending Vietnam TikTok Shop Tet mens fashion bestsellers today (price 150k-450k VND, high commission potential) and give the owner 3 crisp product picks with exact TikTok Affiliate search keywords and a 3-second Hook angle for each. Reply concisely in Vietnamese."
```

---

### 2. `TikTok auto-publish (golden hours)`
- **Lịch chạy (`--trigger`):** `*/15 * * * *` (kiểm tra mỗi 15 phút)
- **Múi giờ (`--timezone`):** `Asia/Ho_Chi_Minh`
- **Precheck (`--precheck`):** `<REPO_ROOT>\.venv\Scripts\python.exe <REPO_ROOT>\precheck_due.py`
  - Chỉ đánh thức AI khi có ít nhất 1 job trong `queue.json` tới giờ đăng (`exit 0`); nếu chưa có job đến hạn, `precheck_due.py` trả `exit 1` để Orca bỏ qua lượt chạy không tốn token.
- **Nhiệm vụ:**
  1. Chạy `<REPO_ROOT>\.venv\Scripts\python.exe <REPO_ROOT>\cli.py publish-due --json`.
  2. Tự động tải video vào **TikTok Inbox/Drafts** qua TikTok Open API (tự động làm mới `access_token` bằng `refresh_token` nếu hết hạn), hoặc fallback tạo `ready_to_post.txt` nếu chưa cấu hình `.env`.
  3. Báo cáo ngắn gọn bằng tiếng Việt kèm link giỏ hàng, caption & hashtags để chủ kênh gắn sản phẩm và bấm đăng.

**Lệnh tạo thủ công (thay `<REPO_ROOT>` và `<BOT_NAME>`):**
```powershell
orca automations create `
  --name "TikTok auto-publish (golden hours)" `
  --bot "<BOT_NAME>" `
  --trigger "*/15 * * * *" `
  --timezone "Asia/Ho_Chi_Minh" `
  --runs-in new `
  --results-to chat `
  --precheck "<REPO_ROOT>\.venv\Scripts\python.exe <REPO_ROOT>\precheck_due.py" `
  --precheck-timeout 60 `
  --prompt "TikTok auto-publish run for TikTokAutoStudio (<REPO_ROOT>). A precheck already confirmed at least one queued job is due. 1) Run: <REPO_ROOT>\.venv\Scripts\python.exe <REPO_ROOT>\cli.py publish-due --json . 2) For each job, report to the owner in Vietnamese, concisely. If it was uploaded to the TikTok Inbox/Drafts via the API: say the video is in the TikTok app inbox/drafts; the owner opens it, adds the TikTok Shop product (give the cart link from the job) and posts; give the caption and hashtags to paste. If it is ready_for_manual_upload (no TikTok token yet): give clickable file:/// links to final.mp4 and cover.png, the caption and hashtags, the cart link, and the path to ready_to_post.txt; remind once that adding TikTok API keys to <REPO_ROOT>\.env (see README.md) pushes future videos straight to the TikTok inbox. If publishing failed: give the error in one line and the fix; do not retry in a loop. 3) Never print or store any token from .env. Do not change code in <REPO_ROOT>; if code is broken, say so and stop."
```

> **Lưu ý nếu dùng chế độ Project Automation (không qua `--bot`):** Thay `--bot "<BOT_NAME>" --runs-in new --results-to chat` bằng `--provider antigravity --repo "path:<REPO_ROOT>"` (hoặc `--provider claude` / `codex`).
