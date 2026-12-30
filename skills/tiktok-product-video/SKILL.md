---
name: tiktok-product-video
description: >-
  End-to-end SOP for turning a product image and TikTok Shop cart link into a
  policy-compliant 9:16 TikTok product video (3-second fast Vietnamese male
  voiceover hook -> pure music beat-drop showcase, Safe Zone subtitles, and
  dynamic FFmpeg motion) and auto-scheduling it to TikTok Drafts/Inbox via
  TikTokAutoStudio.
---

# TikTok Product Video & Auto-Schedule SOP

Use this workflow whenever the owner sends a **product image** + **TikTok Shop cart link** (or drops a product folder into `<REPO_ROOT>\inbox\`, or asks to produce/schedule a TikTok product video).

## Workspace & Portable Paths
Let `<REPO_ROOT>` be the cloned `TikTokAutoStudio` repository directory (run commands with `<REPO_ROOT>` as working directory):
- Studio project root: `<REPO_ROOT>` (e.g., current working directory `.`)
- Python executable: `.\.venv\Scripts\python.exe`
- CLI entrypoint: `.\cli.py`
- Config (golden hours, voice, safe zone): `.\config.json`
- Creative standards: `.\docs\tiktok_creative_rules.md`
- Jobs & output directory: `.\jobs\<job_id>\`
- Batch inbox directory: `.\inbox\<product_folder>\` (move completed folders to `.\inbox\_done\`)
- Publishing queue: `.\queue.json`
- TikTok API credentials (NEVER log, print, commit, or store in memory): `.\.env`

## 7-Step Execution Procedure

### Step 1: Analyze Product & Cart Link
1. Inspect the uploaded product image(s) carefully: identify product name/type, visual appearance, colors/washes, materials, standout features (USP), target buyer, and top pain point solved.
2. Classify TikTok Shop moderation sensitivity:
   - `standard`: household goods, accessories, fashion, stationery, gadgets.
   - `strict`: cosmetics, skincare, supplements, food/beverage, health/medical-adjacent items (apply extra-conservative claims: describe texture, scent, convenience, and personal experience only; zero efficacy/cure guarantees).
3. Extract `cart_url` (from user message or `link.txt`) and any visible `product_id`.

### Step 2: Write Viral Vietnamese Script (3-Second Voiceover Hook Only -> Pure Music Beat-Drop Rest)
Apply the owner's permanent standards from `docs/tiktok_creative_rules.md` on EVERY video without waiting to be reminded:
- **3-Second-Only Voiceover Rule (0.0s – 3.0s — MANDATORY across ALL styles):**
  - **ONLY Scene 1 has spoken voiceover:** 10–14 punchy Vietnamese words starting at `0.02s` (with `0.0s` attention SFX and fast `0.45s` visual punch-in), finishing strictly within **`<= 3.0–3.2 seconds`**.
  - **Scenes 2..N (from ~3.0s to end): PURE MUSIC (beat-drop / trending track), NO voiceover (`narration: ""`, `duration_sec: 2.2–2.8s`)**, showcasing product angles/variants with sleek minimalist `label` pills inside the Safe Zone and a bottom-left yellow-cart CTA pointer (`cta_arrow: true`) on the final scene.
  - **NEVER** start with greetings or filler (*"Xin chào"*, *"Hello mọi người"*, *"Chào các bạn"*, *"Hôm nay mình sẽ..."*).
  - **Rotate 5 Hook Formulas** across consecutive products:
    1. Pain-point / curiosity question
    2. Result-first / Before-After
    3. Contrarian / unexpected statement
    4. Specific number (*"3 màu..."*, *"5 màu..."*)
    5. Direct visual action hook
- **Rotate 3 Visual Styles** across consecutive products (check recent folders in `jobs/` or `queue.json` to avoid repeating the same style twice in a row):
  1. `red_split_beatdrop` — Top 60% dual-pose streetwear lookbook + white divider + Bottom 40% Crimson Red (`#A80B1A`) hook panel.
  2. `standard` (music-showcase mode) — Full-screen 9:16 editorial hook with upper Hook banner + 3s voiceover -> instant pure music beat-drop.
  3. `gradient_hero_beatdrop` — Full-screen 9:16 hero lookbook fading into bold Royal Blue (`#0A47B8`) or Vibrant Burnt Orange (`#DF4F00`) lower gradient viral poster.

Also write:
- `caption`: Short, engaging Vietnamese TikTok caption (no external platform names, no banned claims).
- `hashtags`: 4–6 relevant niche Vietnamese hashtags.
- `voice`: Default **`vi-VN-NamMinhNeural`** (energetic male reviewer tone, conversational *"anh em / mấy ông"* energy), `voice_rate: "+24%"`, `voice_pitch: "+3Hz"`.

### Step 3: Create Job Spec & Run TikTok Policy Compliance Guard
1. Create a unique `<job_id>` (e.g., `YYYYMMDD_HHMMSS_<slug>`) and write `jobs\<job_id>\job.json` matching the studio schema (see `README.md`).
2. Run from `<REPO_ROOT>`:
   ```powershell
   .\.venv\Scripts\python.exe cli.py check-policy jobs\<job_id>\job.json
   ```
3. **Hard Gate:** If `check-policy` returns `FAIL` or flags any banned/high-risk phrases (medical claims, absolute guarantees like *"100%"*, *"chữa dứt điểm"*, *"rẻ nhất"*, rival platforms like Shopee/Lazada/Zalo/Facebook, phone numbers, external URLs in text), rewrite the flagged lines and re-run until `status == "PASS"`. Never skip this gate.

### Step 4: Generate Consistent 9:16 Scenes via Image Generation
Generate consistent scenes (in parallel batches) using the owner's uploaded product image(s) as visual reference so the exact product shape, wash/color, fabric drape, and cut stay **100% consistent**:
- **Mandatory Model & Visual Standards (from `docs/tiktok_creative_rules.md`):**
  - **Natural, candid posture:** Relaxed streetwear movement (leaning, adjusting jacket/collar, walking mid-stride, hand in pocket, slight head tilt) — NEVER stiff standing-at-attention poses.
  - **Athletic physique & subtle tattoos (for men's fashion/apparel):** Lean muscular Vietnamese male model; include tasteful **open unbuttoned overshirt / unzipped streetwear jacket** shots showing **toned 6-pack abs** cleanly (100% TikTok-safe editorial fashion, never explicit/NSFW) plus **subtle artistic blackwork tattoos** on forearm, arm, wrist, or collarbone to maximize scroll-stopping appeal.
- Aspect ratio: **9:16 vertical** (or 3:4 portrait pairs for `red_split_beatdrop` Scene 1 top split), bright natural/editorial lighting, NO embedded text/watermarks/wall logos.
- Save to `jobs\<job_id>\scenes\...` and update `jobs\<job_id>\job.json`.
- **Safe Zone framing:** Keep the product in the **center-to-upper-center 65%** of the frame so TikTok's bottom-left yellow cart anchor and right-side action buttons never obscure it.

### Step 5: Render Video & Run Automated Technical QC
Run the studio build pipeline from `<REPO_ROOT>`:
```powershell
.\.venv\Scripts\python.exe cli.py build jobs\<job_id>\job.json
```
This automatically:
- Synthesizes Vietnamese voiceover (`edge-tts` primary; automatic `gTTS` fallback with `atempo=1.28` + vocal presence EQ if `edge-tts` fails).
- Generates TikTok Safe Zone ASS subtitles (bold Vietnamese-safe font, clear outline/box, positioned above the yellow cart zone).
- Renders `final.mp4` (`1080x1920`, `30fps`, `H.264`, `AAC 48kHz`, `-14 LUFS`) with smooth dynamic motion, fast beat-drop cuts, Hook overlay, background audio bed, opening SFX, and bottom-left CTA arrow indicator on the final scene.
- Generates `cover.png` and runs technical QC (`qc_report.json`).

If QC fails, inspect `jobs\<job_id>\qc_report.json`, fix the issue, and rebuild before scheduling.

### Step 6: Auto-Schedule Immediately (Owner Preference)
Owner explicitly chose **auto-schedule immediately upon passing Policy Guard + QC** (no manual approval pause):
```powershell
.\.venv\Scripts\python.exe cli.py schedule jobs\<job_id>\job.json
```
(Or pass `--auto-schedule` directly to `cli.py build`.)
This assigns the next open golden-hour slot (default `11:30` or `19:30` `Asia/Ho_Chi_Minh`, avoiding collisions in `queue.json`).
If the product came from `inbox\<product_folder>\`, move that processed folder into `inbox\_done\<product_folder>\`.

### Step 7: Report Completed Package to Owner
Reply concisely in Vietnamese with:
1. Clickable links to `jobs\<job_id>\final.mp4` and `jobs\<job_id>\cover.png`.
2. The **3-second Hook** (voiceover script), style used, and **Caption + Hashtags**.
3. **Policy Guard & QC status** (`PASS` + duration/resolution/audio confirmation).
4. **Scheduled publish slot** (date & time GMT+7) and attached **TikTok Shop cart link**.
5. If TikTok Open API tokens are not yet configured in `.env`, note that the job is queued in `ready_to_post.txt` fallback mode and will push straight to TikTok Drafts/Inbox once `.env` is configured.
