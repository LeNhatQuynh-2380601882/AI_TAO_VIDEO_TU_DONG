# TikTokAutoStudio — AI Agent Operating Instructions (`AGENTS.md`)

> Read this file first when opening this repository in **Orca, Antigravity, Claude Code, Codex, or Cursor**. It contains the complete project context, permanent creative rules, production SOP, and automation workflow so the owner never has to re-explain anything on a new computer.

## 1. What This Project Is

**TikTokAutoStudio** is an end-to-end local **TikTok Affiliate Product Video Factory + Golden-Hour Auto-Scheduler**:
1. Takes product photos + a TikTok Shop affiliate cart link (via chat or dropped into `inbox/<product_folder>/`).
2. Writes a policy-compliant Vietnamese script and generates consistent 9:16 editorial scenes.
3. Renders broadcast-grade **1080x1920, 30fps, H.264, AAC 48kHz, -14 LUFS** TikTok videos (`final.mp4` + `cover.png`) with Vietnamese `edge-tts` voiceover (auto-fallback `gTTS`), Safe Zone ASS subtitles, and FFmpeg beat-drop motion.
4. Enforces **Policy Guard** + **Technical QC** hard gates, auto-schedules into golden hours (`11:30` / `19:30` `Asia/Ho_Chi_Minh`), and uploads due videos straight to **TikTok Inbox/Drafts** via the TikTok Open API (with automatic OAuth `refresh_token` rotation and `ready_to_post.txt` manual fallback).

**End-to-End Autonomy Goal:** Find high-converting trending TikTok Shop affiliate products (Vietnam men's fashion / seasonal bestsellers), produce scroll-stopping product-attached videos with 100% product accuracy, auto-schedule into golden hours, and push straight to TikTok Inbox/Drafts.

## 2. Key Knowledge & Reference Files

- **Step-by-step Video Production SOP:** [skills/tiktok-product-video/SKILL.md](skills/tiktok-product-video/SKILL.md)
- **Permanent Creative & Visual Standards:** [docs/tiktok_creative_rules.md](docs/tiktok_creative_rules.md)
- **Scheduled Orca Automations Blueprint:** [docs/AUTOMATIONS.md](docs/AUTOMATIONS.md) & [docs/automations_blueprint.json](docs/automations_blueprint.json)
- **Studio Configuration (voice, golden hours, safe zone):** [config.json](config.json)
- **User Quick Start & CLI Reference:** [README.md](README.md)

## 3. Permanent Owner Creative Standards (Apply Automatically Every Time)

Never wait to be reminded — apply all rules below to **every** video:

### A. 3-Second-Only Voiceover Rule -> Pure Music Beat-Drop
- **ONLY Scene 1 has spoken voiceover (0.0s – 3.0s):**
  - Default voice: **`vi-VN-NamMinhNeural`**, `voice_rate: "+24%"`, `voice_pitch: "+3Hz"` (confident, high-energy Vietnamese male reviewer tone, conversational *"anh em / mấy ông"* energy).
  - Starts immediately at **`0.02s`** paired with a **`0.0s` attention SFX** (whoosh/pop) and fast `0.45s` visual punch-in.
  - Strictly **10–14 punchy Vietnamese words**, finishing cleanly within **`<= 3.0s`** (`<= 3.2s` hard max).
  - **ZERO greetings or filler:** Never start with *"Xin chào"*, *"Hello mọi người"*, *"Chào các bạn"*, *"Hôm nay mình sẽ..."*, or long intros.
- **Scenes 2..N (~3.0s to end): PURE MUSIC BEAT-DROP, NO VOICEOVER:**
  - Set `narration: ""` and fast cuts (`duration_sec: 2.2–2.8s`) showcasing colorways/angles/details.
  - Display sleek minimalist variant `label` pills inside the Safe Zone and a bottom-left yellow-cart CTA pointer (`cta_arrow: true`) on the final scene.
- **Fallback TTS (`gTTS`):** Only if `edge-tts` fails after retries; applies `atempo=1.28`, silence trimming, and vocal presence EQ automatically.

### B. Rotate 5 Hook Formulas & 3 Visual Styles
Rotate across consecutive products so the channel stays fresh and never looks repetitive:
- **5 Hook Formulas:**
  1. Curiosity / Pain-point question (*"Đừng mua quần đi chơi Tết nếu chưa xem 5 màu wash này!"*)
  2. Result-first / Before-After (lead with the best outfit/result at 0–3s)
  3. Contrarian / Unexpected statement (*"Mua cả tủ đồ Tết không bằng chọn đúng 1 mẫu áo này!"*)
  4. Specific number (*"3 màu sơ mi mặc Tết cực cuốn — màu số 2 nhìn là mê!"*)
  5. Direct visual action hook (mid-action / close-up product cut)
- **3 Visual Style Presets (`style` in `job.json`):**
  1. `red_split_beatdrop` — Top 60% dual-pose streetwear lookbook + white divider + Bottom 40% Crimson Red (`#A80B1A`) with left vertical white bar & bold viral hook.
  2. `standard` (music-showcase mode) — Full-screen 9:16 editorial hook with sleek upper Hook banner + 3s voiceover -> instant pure music beat-drop with variant pills.
  3. `gradient_hero_beatdrop` — Full-screen 9:16 hero lookbook fading into a bold Royal Blue (`#0A47B8`) or Vibrant Burnt Orange (`#DF4F00`) lower gradient panel with ALL-CAPS viral hook copy cleanly above TikTok's yellow cart -> instant beat-drop into full-screen colorway cuts.

### C. Men's Fashion Styling & Visual Magnetism
- **Natural candid posture:** Relaxed streetwear movement (leaning, adjusting collar/jacket, walking mid-stride, hand in pocket, natural weight shift, slight head tilt) — NEVER stiff standing-at-attention poses.
- **Athletic lean physique:** Lean, muscular Vietnamese male model; tastefully show **toned 6-pack abs** where it fits the outfit (e.g., open unbuttoned overshirt, unzipped streetwear jacket) — 100% TikTok Shop policy-safe editorial fashion, never explicit/NSFW.
- **Subtle blackwork tattoos:** Minimalist/blackwork tattoos on visible forearm, inner arm, wrist, or collarbone for streetwear authenticity and scroll-stopping edge.
- **100% Product Accuracy:** Always use the owner's uploaded product photos as visual reference; match exact cut, wash/color, buttons/zippers, fabric drape, and stitching.
- **Safe Zone Framing:** Keep the product in the center-to-upper-center 65% so TikTok's bottom-left yellow cart and right-side buttons never block it.

### D. Mandatory Quality Gates & Immediate Auto-Schedule
Every video MUST pass BOTH hard gates before scheduling:
1. **Policy Guard (`PASS`):** `.\.venv\Scripts\python.exe cli.py check-policy jobs\<job_id>\job.json` — zero medical/absolute claims, zero rival platforms (Shopee/Lazada/Zalo/Facebook), zero phone numbers/external URLs, valid TikTok Shop `cart_url`.
2. **Technical QC (`PASS`):** `.\.venv\Scripts\python.exe cli.py build jobs\<job_id>\job.json` — verifies `1080x1920`, `30fps`, `H.264`, `AAC 48kHz`, `-14 LUFS`, Safe Zone compliance, cover image.
3. **Auto-Schedule Immediately (No Manual Pause):** As soon as Policy Guard + QC both `PASS`, immediately run `.\.venv\Scripts\python.exe cli.py schedule jobs\<job_id>\job.json` (or pass `--auto-schedule` to `build`) to book the next open golden-hour slot (`11:30` / `19:30` GMT+7) in `queue.json` for TikTok Open API **`inbox`** mode delivery.

## 4. Portable CLI Commands (Run From Repository Root)

```powershell
# Policy audit
.\.venv\Scripts\python.exe cli.py check-policy jobs\<job_id>\job.json

# Render + QC (+ optional immediate golden-hour auto-schedule)
.\.venv\Scripts\python.exe cli.py build jobs\<job_id>\job.json --auto-schedule

# Manual schedule / inspect queue / publish due jobs
.\.venv\Scripts\python.exe cli.py schedule jobs\<job_id>\job.json
.\.venv\Scripts\python.exe cli.py queue --json
.\.venv\Scripts\python.exe cli.py publish-due --json

# TikTok OAuth setup & token refresh
.\.venv\Scripts\python.exe cli.py tiktok-auth-url
.\.venv\Scripts\python.exe cli.py tiktok-exchange-code --code "<CODE>"
.\.venv\Scripts\python.exe cli.py tiktok-refresh-token

# Test suite
.\.venv\Scripts\python.exe -m pytest -v
```

## 5. Security, Portability & Workspace Hygiene Rules

- **NEVER** read, print, log, store in memory, or commit `.env`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_ACCESS_TOKEN`, or `TIKTOK_REFRESH_TOKEN`.
- **NEVER** hardcode machine-specific paths (like `D:\TikTokAutoStudio`) in code, skills, or docs — always resolve paths relative to the repository root.
- **NEVER** delete or overwrite local runtime state (`queue.json`, `jobs/`, `inbox/`, `.env`) unless the owner explicitly asks.
- When processing `inbox\<product_folder>\`, move completed folders to `inbox\_done\<product_folder>\` after scheduling.
- On Windows, if `git push`/`git pull` fails with `schannel` `SEC_E_UNTRUSTED_ROOT`, use `git -c http.sslBackend=openssl ...` or `git config http.sslBackend openssl`.
