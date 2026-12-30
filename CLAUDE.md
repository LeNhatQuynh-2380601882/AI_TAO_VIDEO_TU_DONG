# TikTokAutoStudio — Claude / AI Agent Instructions (`CLAUDE.md`)

> This file mirrors [AGENTS.md](AGENTS.md) so Claude Code, Cursor, Orca, Antigravity, and Codex automatically load full project context, creative standards, SOPs, and automation blueprints immediately upon cloning on any computer.

## Project Overview

**TikTokAutoStudio** is a self-contained local **TikTok Affiliate Product Video Factory + Golden-Hour Auto-Scheduler** for Windows:
- Turns product photos + TikTok Shop cart links (from chat or `inbox/<product_folder>/`) into policy-compliant **1080x1920, 30fps, -14 LUFS** TikTok videos (`final.mp4` + `cover.png`).
- Uses Vietnamese `edge-tts` neural voiceover (`vi-VN-NamMinhNeural`) with automatic `gTTS` fallback, Safe Zone ASS subtitles, and dynamic FFmpeg beat-drop rendering.
- Auto-schedules PASSed jobs into golden hours (`11:30` / `19:30` `Asia/Ho_Chi_Minh`) and pushes due videos to **TikTok Inbox/Drafts** via the TikTok Open API (with automatic OAuth token refresh and `ready_to_post.txt` fallback).

**Autonomy Mission:** Find high-converting trending Vietnam TikTok Shop affiliate products, produce product-attached videos with 100% visual accuracy, auto-schedule into golden hours, and push straight to TikTok Inbox/Drafts.

## Essential Reference Docs

- **Production SOP:** [skills/tiktok-product-video/SKILL.md](skills/tiktok-product-video/SKILL.md)
- **Permanent Creative Rules:** [docs/tiktok_creative_rules.md](docs/tiktok_creative_rules.md)
- **Orca Automations Blueprint:** [docs/AUTOMATIONS.md](docs/AUTOMATIONS.md) & [docs/automations_blueprint.json](docs/automations_blueprint.json)
- **Studio Config:** [config.json](config.json)
- **Setup & CLI Guide:** [README.md](README.md)

## Permanent Creative Standards (Mandatory on Every Video)

1. **3-Second-Only Voiceover -> Pure Music Beat-Drop:**
   - **Scene 1 ONLY (0.0s–3.0s):** Fast Vietnamese male reviewer voice **`vi-VN-NamMinhNeural`**, `rate="+24%"`, `pitch="+3Hz"`, conversational *"anh em / mấy ông"* energy, `0.02s` speech lead-in + `0.0s` attention SFX, **10–14 words (`<= 3.0s`)**, ZERO greetings or filler (*"Xin chào"*, *"Hello mọi người"*, *"Hôm nay mình sẽ..."*).
   - **Scenes 2..N (~3.0s–end):** Pure music beat-drop with **NO voiceover** (`narration: ""`), fast cuts (`2.2–2.8s`), clean Safe Zone variant `label` pills, and a bottom-left yellow-cart CTA arrow (`cta_arrow: true`) on the final scene.
2. **Rotate 5 Hook Formulas & 3 Visual Styles:**
   - 5 Hooks: (1) Curiosity/pain-point question, (2) Result-first / Before-After, (3) Contrarian statement, (4) Specific number, (5) Direct visual action.
   - 3 Styles: `red_split_beatdrop` (60/40 crimson panel `#A80B1A`), `standard` (full-screen 9:16 music-showcase with upper hook banner), `gradient_hero_beatdrop` (Royal Blue `#0A47B8` or Burnt Orange `#DF4F00` lower gradient viral poster).
3. **Men's Fashion Model & Visual Standards:**
   - Natural candid streetwear posture (never stiff standing-at-attention).
   - Athletic lean Vietnamese male physique — tasteful toned 6-pack abs via open unbuttoned overshirt / unzipped jacket (100% TikTok-safe editorial fashion, never explicit).
   - Subtle minimalist/blackwork tattoos on visible forearm, arm, or collarbone.
   - **100% product accuracy** matching the owner's uploaded reference photos; product centered in upper-middle 65% Safe Zone.
4. **Hard Gates + Immediate Auto-Schedule:**
   - Must pass **Policy Guard (`PASS`)** AND **Technical QC (`PASS`)** (`1080x1920`, `30fps`, Safe Zone clear).
   - Upon passing both gates, **auto-schedule immediately** into the next open golden-hour slot (`11:30` / `19:30` GMT+7) for TikTok Open API `inbox` delivery (no manual pause).

## Quick Commands (From Repo Root)

```powershell
# Policy check, build + QC + auto-schedule, queue, publish-due
.\.venv\Scripts\python.exe cli.py check-policy jobs\<job_id>\job.json
.\.venv\Scripts\python.exe cli.py build jobs\<job_id>\job.json --auto-schedule
.\.venv\Scripts\python.exe cli.py schedule jobs\<job_id>\job.json
.\.venv\Scripts\python.exe cli.py queue --json
.\.venv\Scripts\python.exe cli.py publish-due --json

# Tests
.\.venv\Scripts\python.exe -m pytest -v
```

## Non-Negotiable Rules

- **Secrets:** NEVER print, log, store in memory, or commit `.env`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_ACCESS_TOKEN`, or `TIKTOK_REFRESH_TOKEN`.
- **Portability:** Keep all paths relative to repo root (`Path(__file__).resolve().parent`); never hardcode drive letters or machine paths.
- **Data Safety:** Never delete local runtime files (`.env`, `.venv`, `queue.json`, `jobs/`, `inbox/`). Move processed `inbox/<folder>` items to `inbox/_done/<folder>`.
- **Windows Git SSL:** If `git push`/`pull` fails with `schannel` `SEC_E_UNTRUSTED_ROOT`, use `git -c http.sslBackend=openssl ...`.
