"""FFmpeg + Pillow 9:16 TikTok video renderer, overlays, audio mixing, cover, and QC.

Produces 1080x1920 30fps H.264 (yuv420p) + AAC 48kHz MP4 normalized to -14 LUFS:
- Smooth per-scene motion (alternating zoom/pan on high-res cover-cropped canvas) + fast xfade.
- 5-second Hook banner overlay in upper-middle TikTok Safe Zone (y ~ 285px).
- Bottom-left CTA yellow-cart pointer badge during CTA scene (cta_arrow: true), strictly
  between subtitles (y <= 1310) and TikTok bottom UI (y >= 1440) for zero collision.
- Optional BGM from assets/bgm/ or clean synthesized warm ambient bed + subtle hook whoosh.
- 1080x1920 cover.png thumbnail.
- Automated Technical QC (ffprobe + volumedetect + policy_report check) -> qc_report.json.
"""

from __future__ import annotations

import json
import math
import random
import re
import struct
import subprocess
import unicodedata
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from src.config import (
    find_vietnamese_font,
    load_config,
    read_json,
    resolve_project_path,
    write_json_atomic,
)
from src.policy_guard import check_job_file
from src.tts_subtitles import synthesize_job_narration

BGM_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def _run_subprocess(
    cmd: list[str],
    error_context: str,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"{error_context} failed (exit {proc.returncode}):\n{proc.stderr.strip()}"
        )
    return proc


def _load_font(size: int, bold: bool = True, config: dict[str, Any] | None = None) -> ImageFont.FreeTypeFont:
    font_path = find_vietnamese_font(bold=bold, config=config)
    return ImageFont.truetype(str(font_path), size=size)


def _wrap_text_to_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 2,
) -> list[str]:
    words = unicodedata.normalize("NFC", text).strip().split()
    if not words:
        return []
    lines: list[str] = []
    current: list[str] = []
    for word in words:
        cand = " ".join(current + [word])
        bbox = draw.textbbox((0, 0), cand, font=font)
        w = bbox[2] - bbox[0]
        if current and w > max_width:
            lines.append(" ".join(current))
            current = [word]
            if len(lines) == max_lines - 1:
                continue
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return lines[:max_lines]


def _fit_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    max_lines: int,
    max_font_size: int,
    min_font_size: int,
    bold: bool = True,
    config: dict[str, Any] | None = None,
) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    clean = unicodedata.normalize("NFC", text).strip()
    for size in range(max_font_size, min_font_size - 1, -2):
        font = _load_font(size, bold=bold, config=config)
        # Check whether full text wraps into <= max_lines without dropping words
        words = clean.split()
        lines: list[str] = []
        current: list[str] = []
        overflowed = False
        for word in words:
            cand = " ".join(current + [word])
            bbox = draw.textbbox((0, 0), cand, font=font)
            if current and (bbox[2] - bbox[0]) > max_width:
                lines.append(" ".join(current))
                current = [word]
                if len(lines) >= max_lines:
                    overflowed = True
                    break
            else:
                current.append(word)
        if not overflowed and current:
            lines.append(" ".join(current))
            # Verify each line fits max_width
            if all((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) <= max_width for ln in lines):
                return font, lines

    font = _load_font(min_font_size, bold=bold, config=config)
    return font, _wrap_text_to_width(draw, clean, font, max_width, max_lines=max_lines)


def create_hook_banner_overlay(
    hook_text: str,
    output_png: str | Path,
    config: dict[str, Any] | None = None,
) -> Path:
    """Create a 1080x1920 transparent PNG with a crisp Hook Banner in upper-middle Safe Zone."""
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])
    safe = cfg["safe_zone"]

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    clean = unicodedata.normalize("NFC", hook_text or "").strip()
    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not clean:
        canvas.save(out_path, "PNG")
        return out_path

    draw = ImageDraw.Draw(canvas)
    # Usable horizontal Safe Zone: left >= 65, right >= 185 => x in [70, 890] (width 820)
    safe_left = max(68, int(safe.get("left", 60)) + 8)
    safe_right = width - max(188, int(safe.get("right", 180)) + 8)
    box_max_w = safe_right - safe_left  # ~824px
    inner_pad_x = 34
    inner_pad_y = 24
    text_max_w = box_max_w - inner_pad_x * 2 - 14  # account for accent bar

    font, lines = _fit_text_lines(
        draw=draw,
        text=clean,
        max_width=text_max_w,
        max_lines=2,
        max_font_size=46,
        min_font_size=30,
        bold=True,
        config=cfg,
    )

    line_heights = []
    line_widths = []
    for ln in lines:
        bbox = draw.textbbox((0, 0), ln, font=font)
        line_widths.append(bbox[2] - bbox[0])
        line_heights.append(bbox[3] - bbox[1])

    line_gap = 12
    total_text_h = sum(line_heights) + line_gap * max(0, len(lines) - 1)
    max_line_w = max(line_widths) if line_widths else 300

    card_w = min(box_max_w, max(440, max_line_w + inner_pad_x * 2 + 18))
    card_h = total_text_h + inner_pad_y * 2 + 10
    card_x0 = safe_left + (box_max_w - card_w) // 2
    card_y0 = max(285, int(safe.get("top", 260)) + 25)
    card_x1 = card_x0 + card_w
    card_y1 = card_y0 + card_h

    # Soft drop shadow
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        [card_x0 + 4, card_y0 + 10, card_x1 + 4, card_y1 + 10],
        radius=26,
        fill=(0, 0, 0, 150),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=12))
    canvas = Image.alpha_composite(canvas, shadow)
    draw = ImageDraw.Draw(canvas)

    # Dark sleek card with vibrant TikTok gold border
    draw.rounded_rectangle(
        [card_x0, card_y0, card_x1, card_y1],
        radius=24,
        fill=(14, 18, 28, 232),
        outline=(255, 212, 59, 255),
        width=4,
    )

    # Vibrant coral-red vertical accent bar on left inside card
    draw.rounded_rectangle(
        [card_x0 + 14, card_y0 + 16, card_x0 + 26, card_y1 - 16],
        radius=6,
        fill=(254, 44, 85, 255),
    )

    # Render bold Vietnamese text centered horizontally in card (shifted slightly right of accent bar)
    text_area_x0 = card_x0 + 34
    text_area_w = (card_x1 - 18) - text_area_x0
    y_cursor = card_y0 + (card_h - total_text_h) // 2 - 4
    for idx, ln in enumerate(lines):
        bbox = draw.textbbox((0, 0), ln, font=font)
        lw = bbox[2] - bbox[0]
        lh = bbox[3] - bbox[1]
        tx = text_area_x0 + (text_area_w - lw) // 2
        # Subtle shadow + bright white/gold text
        text_color = (255, 232, 102, 255) if idx == 0 and len(lines) > 1 else (255, 255, 255, 255)
        draw.text((tx + 2, y_cursor + 2), ln, font=font, fill=(0, 0, 0, 210))
        draw.text((tx, y_cursor), ln, font=font, fill=text_color)
        y_cursor += lh + line_gap

    canvas.save(out_path, "PNG")
    return out_path


def create_cta_cart_overlay(
    cta_text: str,
    output_png: str | Path,
    config: dict[str, Any] | None = None,
) -> Path:
    """Create 1080x1920 transparent PNG with bottom-left CTA yellow-cart pointer badge.

    Placed strictly inside Safe Zone (x >= 68, y in [1330, 1432]) so it sits cleanly
    below subtitles (y <= 1310) and directly above TikTok's bottom-left yellow cart (y >= 1440).
    """
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])
    safe = cfg["safe_zone"]

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    label = unicodedata.normalize("NFC", cta_text or "BẤM GIỎ HÀNG GÓC TRÁI").strip()
    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    draw = ImageDraw.Draw(canvas)
    safe_left = max(68, int(safe.get("left", 60)) + 8)
    safe_bottom_y = height - int(safe.get("bottom", 480))  # 1440
    # Leave room for pointer arrow tip ending cleanly at safe_bottom_y - 8 (1432)
    arrow_h = 22
    pill_h = 78
    pill_y1 = safe_bottom_y - arrow_h - 10  # 1408
    pill_y0 = pill_y1 - pill_h  # 1330

    icon_box_w = 56
    max_pill_w = min(640, width - safe_left - max(190, int(safe.get("right", 180)) + 10))
    max_text_w = max_pill_w - icon_box_w - 48

    font, lines = _fit_text_lines(
        draw=draw,
        text=label,
        max_width=max_text_w,
        max_lines=1,
        max_font_size=34,
        min_font_size=24,
        bold=True,
        config=cfg,
    )
    rendered_text = lines[0] if lines else label
    tbbox = draw.textbbox((0, 0), rendered_text, font=font)
    tw = tbbox[2] - tbbox[0]
    th = tbbox[3] - tbbox[1]

    pill_w = min(max_pill_w, max(320, icon_box_w + tw + 52))
    pill_x0 = safe_left
    pill_x1 = pill_x0 + pill_w

    # Drop shadow
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        [pill_x0 + 4, pill_y0 + 6, pill_x1 + 4, pill_y1 + 6],
        radius=22,
        fill=(0, 0, 0, 150),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=8))
    canvas = Image.alpha_composite(canvas, shadow)
    draw = ImageDraw.Draw(canvas)

    # Vibrant TikTok yellow-gold pill badge
    yellow_fill = (255, 206, 38, 250)
    dark_stroke = (20, 20, 26, 255)
    draw.rounded_rectangle(
        [pill_x0, pill_y0, pill_x1, pill_y1],
        radius=20,
        fill=yellow_fill,
        outline=dark_stroke,
        width=4,
    )

    # Vector shopping basket icon (zero emoji font dependency)
    ix = pill_x0 + 22
    iy = pill_y0 + 20
    # Bag body
    draw.rounded_rectangle(
        [ix, iy + 12, ix + 34, iy + 40],
        radius=6,
        fill=(254, 44, 85, 255),
        outline=dark_stroke,
        width=3,
    )
    # Bag handle arc
    draw.arc(
        [ix + 7, iy + 1, ix + 27, iy + 23],
        start=180,
        end=360,
        fill=dark_stroke,
        width=4,
    )
    # Inner white highlight dot on bag
    draw.ellipse([ix + 13, iy + 22, ix + 21, iy + 30], fill=(255, 255, 255, 240))

    # Crisp dark bold Vietnamese label
    tx = pill_x0 + icon_box_w + 14
    ty = pill_y0 + (pill_h - th) // 2 - tbbox[1]
    draw.text((tx, ty), rendered_text, font=font, fill=(16, 16, 22, 255))

    # Down-left pointer triangle pointing directly toward TikTok yellow cart below
    tip_x = pill_x0 + 54
    tip_y = pill_y1 + arrow_h
    triangle = [
        (pill_x0 + 34, pill_y1 - 2),
        (pill_x0 + 82, pill_y1 - 2),
        (tip_x, tip_y),
    ]
    draw.polygon(triangle, fill=yellow_fill)
    draw.line([triangle[0], triangle[2], triangle[1]], fill=dark_stroke, width=4)

    canvas.save(out_path, "PNG")
    return out_path


def create_cover_thumbnail(
    scene1_image_path: str | Path,
    hook_text: str,
    product_name: str,
    output_png: str | Path,
    config: dict[str, Any] | None = None,
) -> Path:
    """Create a 1080x1920 cover.png thumbnail with Safe Zone Hook title & product badge."""
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])

    with Image.open(scene1_image_path) as raw:
        base = ImageOps.fit(raw.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS).convert("RGBA")

    # Subtle top & bottom gradient scrim for clean contrast
    scrim = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(scrim)
    for y in range(0, 560):
        alpha = int(145 * (1.0 - y / 560.0))
        sdraw.line([(0, y), (width, y)], fill=(8, 12, 22, alpha))
    for y in range(1180, height):
        alpha = int(165 * ((y - 1180) / (height - 1180)))
        sdraw.line([(0, y), (width, y)], fill=(8, 12, 22, alpha))
    base = Image.alpha_composite(base, scrim)

    # Reuse Hook Banner styling in upper Safe Zone
    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_hook = out_path.parent / "_tmp_cover_hook.png"
    create_hook_banner_overlay(hook_text, tmp_hook, config=cfg)
    with Image.open(tmp_hook) as hook_img:
        base = Image.alpha_composite(base, hook_img.convert("RGBA"))
    try:
        tmp_hook.unlink()
    except OSError:
        pass

    # Optional product title pill inside lower Safe Zone (y ~ 1250..1360)
    clean_prod = unicodedata.normalize("NFC", product_name or "").strip()
    if clean_prod:
        draw = ImageDraw.Draw(base)
        font, lines = _fit_text_lines(
            draw=draw,
            text=clean_prod,
            max_width=760,
            max_lines=1,
            max_font_size=38,
            min_font_size=26,
            bold=True,
            config=cfg,
        )
        txt = lines[0] if lines else clean_prod
        bbox = draw.textbbox((0, 0), txt, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pill_w = min(800, tw + 64)
        pill_h = th + 34
        x0 = 70 + (820 - pill_w) // 2
        y0 = 1270
        draw.rounded_rectangle(
            [x0, y0, x0 + pill_w, y0 + pill_h],
            radius=20,
            fill=(255, 206, 38, 240),
            outline=(18, 18, 24, 255),
            width=4,
        )
        draw.text(
            (x0 + (pill_w - tw) // 2, y0 + (pill_h - th) // 2 - bbox[1]),
            txt,
            font=font,
            fill=(16, 16, 22, 255),
        )

    base.convert("RGB").save(out_path, "PNG")
    return out_path


def _prepare_scene_canvas(src_image: Path, dst_png: Path, canvas_w: int = 1620, canvas_h: int = 2880) -> Path:
    """Normalize any input image to crisp high-res 9:16 PNG for smooth sub-pixel motion."""
    with Image.open(src_image) as img:
        fitted = ImageOps.fit(img.convert("RGB"), (canvas_w, canvas_h), method=Image.Resampling.LANCZOS)
        dst_png.parent.mkdir(parents=True, exist_ok=True)
        fitted.save(dst_png, "PNG")
    return dst_png


def _render_motion_scene_clip(
    canvas_png: Path,
    output_mp4: Path,
    duration: float,
    motion_index: int,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
) -> Path:
    """Render a single smooth-motion scene clip using high-res zoompan."""
    frames = max(1, int(round(duration * fps)))
    n_denom = max(1, frames - 1)
    profile = motion_index % 4

    if profile == 0:
        # Gentle smooth zoom-in
        z_expr = f"1.0+0.09*(on/{n_denom})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif profile == 1:
        # Smooth pan left-to-right
        z_expr = "1.10"
        x_expr = f"(iw-iw/zoom)*(on/{n_denom})"
        y_expr = "ih/2-(ih/zoom/2)"
    elif profile == 2:
        # Gentle smooth zoom-out
        z_expr = f"1.09-0.09*(on/{n_denom})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        # Smooth pan right-to-left
        z_expr = "1.10"
        x_expr = f"(iw-iw/zoom)*(1-(on/{n_denom}))"
        y_expr = "ih/2-(ih/zoom/2)"

    vf = (
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':"
        f"d={frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p,setsar=1"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(canvas_png),
        "-vf",
        vf,
        "-t",
        f"{frames / fps:.4f}",
        "-r",
        str(fps),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "17",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(output_mp4),
    ]
    _run_subprocess(cmd, f"render scene motion clip {output_mp4.name}")
    return output_mp4


def _generate_ambient_bgm_wav(output_wav: Path, duration: float, sample_rate: int = 48000) -> Path:
    """Synthesize a clean, subtle, pleasant warm ambient background pad (no harsh tones)."""
    n_samples = max(1, int(round(duration * sample_rate)))
    output_wav.parent.mkdir(parents=True, exist_ok=True)

    # Gentle warm Cmaj9 -> Am9 -> Fmaj7 -> G6 chord progression (soft sine/triangle harmonics)
    chords = [
        (261.63, 329.63, 392.00, 493.88),  # Cmaj7
        (220.00, 261.63, 329.63, 392.00),  # Am7
        (174.61, 220.00, 261.63, 329.63),  # Fmaj7
        (196.00, 246.94, 293.66, 392.00),  # G6
    ]
    chord_len = 4.0
    fade_in = min(0.8, duration * 0.15)
    fade_out = min(1.2, duration * 0.2)

    buf = bytearray()
    two_pi = 2.0 * math.pi
    base_amp = 0.16  # Clean headroom; will be further ducked in mix

    for i in range(n_samples):
        t = i / sample_rate
        # Envelope
        env = 1.0
        if t < fade_in:
            env = t / max(0.001, fade_in)
        elif t > duration - fade_out:
            env = max(0.0, (duration - t) / max(0.001, fade_out))

        # Smooth chord crossfade
        c_pos = (t / chord_len) % len(chords)
        c_idx = int(c_pos)
        c_frac = c_pos - c_idx
        next_idx = (c_idx + 1) % len(chords)
        # Crossfade during last 0.6s of each 4s bar
        xfade = max(0.0, (c_frac - 0.85) / 0.15) if c_frac > 0.85 else 0.0

        # Subtle breathing LFO
        lfo = 0.85 + 0.15 * math.sin(two_pi * 0.25 * t)

        val_l = 0.0
        val_r = 0.0
        for f_idx, (f1, f2) in enumerate(zip(chords[c_idx], chords[next_idx])):
            w1 = math.sin(two_pi * f1 * t) * 0.75 + math.sin(two_pi * (f1 * 0.5) * t) * 0.25
            w2 = math.sin(two_pi * f2 * t) * 0.75 + math.sin(two_pi * (f2 * 0.5) * t) * 0.25
            s = w1 * (1.0 - xfade) + w2 * xfade
            # Subtle stereo width
            pan = 0.35 + 0.1 * f_idx
            val_l += s * (1.0 - pan * 0.3)
            val_r += s * (0.7 + pan * 0.3)

        scale = (base_amp * env * lfo) / 4.0
        il = max(-32767, min(32767, int(val_l * scale * 32767)))
        ir = max(-32767, min(32767, int(val_r * scale * 32767)))
        buf.extend(struct.pack("<hh", il, ir))

    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))
    return output_wav


def _generate_hook_whoosh_wav(output_wav: Path, duration: float = 0.38, sample_rate: int = 48000) -> Path:
    """Synthesize a clean, subtle soft-filtered hook whoosh SFX for the opening moment."""
    n_samples = max(1, int(round(duration * sample_rate)))
    rng = random.Random(42)
    lp = 0.0
    buf = bytearray()
    for i in range(n_samples):
        u = i / max(1, n_samples - 1)
        # Smooth bell envelope
        env = math.sin(math.pi * u) ** 1.6
        # Rising-then-falling filter cutoff for soft air whoosh
        alpha = 0.03 + 0.18 * math.sin(math.pi * u)
        noise = rng.uniform(-1.0, 1.0)
        lp = lp + alpha * (noise - lp)
        # Add subtle warm low pitch rise
        tone = 0.22 * math.sin(2.0 * math.pi * (140.0 + 260.0 * u) * (i / sample_rate))
        sample = (lp * 0.85 + tone) * env * 0.32
        val = max(-32767, min(32767, int(sample * 32767)))
        buf.extend(struct.pack("<hh", val, val))

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))
    return output_wav


def _find_bgm_file(job: dict[str, Any], job_dir: Path, config: dict[str, Any]) -> Path | None:
    if job.get("bgm_path"):
        cand = Path(job["bgm_path"])
        if not cand.is_absolute():
            cand = job_dir / cand
        if cand.exists() and cand.is_file():
            return cand

    bgm_dir = resolve_project_path(config.get("paths", {}).get("bgm_dir", "assets/bgm"))
    if bgm_dir.exists() and bgm_dir.is_dir():
        tracks = sorted(
            p for p in bgm_dir.iterdir()
            if p.is_file() and p.suffix.lower() in BGM_EXTENSIONS
        )
        if tracks:
            return tracks[0]
    return None


def _mix_and_normalize_audio(
    narration_wav: Path,
    bgm_source: Path | None,
    work_dir: Path,
    total_duration: float,
    config: dict[str, Any],
) -> Path:
    """Mix narration + BGM (or ambient bed) + hook whoosh and 2-pass loudnorm to -14 LUFS."""
    video_cfg = config["video"]
    sample_rate = int(video_cfg.get("audio_sample_rate", 48000))
    bgm_db = float(video_cfg.get("bgm_volume_db", -22.0))
    sfx_db = float(video_cfg.get("sfx_volume_db", -14.0))
    target_i = float(video_cfg.get("target_lufs", -14.0))
    target_lra = float(video_cfg.get("target_lra", 11.0))
    target_tp = float(video_cfg.get("target_tp", -1.5))

    if bgm_source is None:
        bgm_path = _generate_ambient_bgm_wav(work_dir / "ambient_bgm.wav", total_duration, sample_rate)
        bgm_input_args = ["-i", str(bgm_path)]
    else:
        bgm_input_args = ["-stream_loop", "-1", "-i", str(bgm_source)]

    whoosh_path = _generate_hook_whoosh_wav(work_dir / "hook_whoosh.wav", 0.38, sample_rate)
    mixed_raw = work_dir / "audio_mixed_raw.wav"

    fade_out_start = max(0.0, total_duration - 1.0)
    filter_complex = (
        f"[0:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo[narr];"
        f"[1:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.3f}:d=1.0,"
        f"volume={bgm_db:.1f}dB[bgm];"
        f"[2:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"adelay=40|40,volume={sfx_db:.1f}dB[sfx];"
        f"[narr][bgm][sfx]amix=inputs=3:duration=first:dropout_transition=2:normalize=0,"
        f"alimiter=limit=0.95[mix]"
    )

    cmd_mix = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(narration_wav),
        *bgm_input_args,
        "-i",
        str(whoosh_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[mix]",
        "-t",
        f"{total_duration:.3f}",
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        "2",
        str(mixed_raw),
    ]
    _run_subprocess(cmd_mix, "mix narration, BGM, and hook whoosh")

    # Pass 1: Measure loudness
    pass1_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-i",
        str(mixed_raw),
        "-af",
        f"loudnorm=I={target_i}:LRA={target_lra}:TP={target_tp}:print_format=json",
        "-f",
        "null",
        "-",
    ]
    proc1 = subprocess.run(
        pass1_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc1.returncode != 0:
        raise RuntimeError(f"loudnorm pass 1 failed: {proc1.stderr.strip()}")

    # Parse JSON block printed by loudnorm in stderr
    measured = None
    json_matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", proc1.stderr, re.DOTALL)
    if json_matches:
        try:
            measured = json.loads(json_matches[-1])
        except json.JSONDecodeError:
            measured = None

    normalized_wav = work_dir / "audio_master.wav"
    if measured and all(
        k in measured and str(measured[k]) not in ("-inf", "inf", "nan")
        for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    ):
        ln_filter = (
            f"loudnorm=I={target_i}:LRA={target_lra}:TP={target_tp}:"
            f"measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:"
            f"measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}:"
            f"offset={measured['target_offset']}:linear=true"
        )
    else:
        ln_filter = f"loudnorm=I={target_i}:LRA={target_lra}:TP={target_tp}"

    pass2_cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(mixed_raw),
        "-af",
        f"{ln_filter},aresample={sample_rate}",
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        "2",
        str(normalized_wav),
    ]
    _run_subprocess(pass2_cmd, "loudnorm pass 2 to -14 LUFS")
    return normalized_wav


def run_technical_qc(
    job_dir: str | Path,
    video_path: str | Path | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run automated technical QC via ffprobe + ffmpeg volumedetect and write qc_report.json."""
    cfg = config or load_config()
    video_cfg = cfg["video"]
    jdir = Path(job_dir)
    mp4 = Path(video_path) if video_path else (jdir / "final.mp4")
    cover_path = jdir / "cover.png"
    policy_path = jdir / "policy_report.json"

    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}
    checks: dict[str, bool] = {}

    # 1. Check policy_report.json PASS
    policy_pass = False
    if policy_path.exists():
        try:
            pol = read_json(policy_path)
            policy_pass = pol.get("status") == "PASS"
        except Exception as exc:
            errors.append(f"Failed reading policy_report.json: {exc}")
    else:
        errors.append("policy_report.json not found.")
    checks["policy_pass"] = policy_pass
    if not policy_pass:
        errors.append("policy_report.json status is not PASS.")

    # 2. Check final.mp4 exists & probe streams
    if not mp4.exists():
        errors.append(f"Rendered video not found: {mp4}")
        report = {
            "status": "FAIL",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "video_path": str(mp4),
            "checks": checks,
            "metrics": metrics,
            "errors": errors,
            "warnings": warnings,
        }
        write_json_atomic(jdir / "qc_report.json", report)
        return report

    probe_cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(mp4),
    ]
    probe_proc = _run_subprocess(probe_cmd, f"ffprobe QC on {mp4.name}")
    probe_data = json.loads(probe_proc.stdout)

    streams = probe_data.get("streams", [])
    fmt = probe_data.get("format", {})
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = float(fmt.get("duration", 0.0))
    file_size = int(fmt.get("size", mp4.stat().st_size))
    metrics["duration_sec"] = round(duration, 3)
    metrics["file_size_bytes"] = file_size

    expected_w = int(video_cfg.get("width", 1080))
    expected_h = int(video_cfg.get("height", 1920))
    min_dur = float(video_cfg.get("min_duration_sec", 15.0))
    max_dur = float(video_cfg.get("max_duration_sec", 60.0))

    if v_stream:
        w = int(v_stream.get("width", 0))
        h = int(v_stream.get("height", 0))
        vcodec = str(v_stream.get("codec_name", ""))
        pix_fmt = str(v_stream.get("pix_fmt", ""))
        r_frame_rate = str(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "0/1")
        try:
            num, den = r_frame_rate.split("/")
            fps = float(num) / float(den) if float(den) != 0 else 0.0
        except Exception:
            fps = 0.0

        metrics.update(
            {
                "width": w,
                "height": h,
                "video_codec": vcodec,
                "pix_fmt": pix_fmt,
                "fps": round(fps, 3),
            }
        )
        checks["resolution_1080x1920"] = (w == expected_w and h == expected_h)
        checks["fps_approx_30"] = (28.5 <= fps <= 31.5)
        checks["video_codec_h264"] = (vcodec == "h264")
        checks["pix_fmt_yuv420p"] = (pix_fmt == "yuv420p")

        if not checks["resolution_1080x1920"]:
            errors.append(f"Invalid resolution {w}x{h}; expected {expected_w}x{expected_h}.")
        if not checks["fps_approx_30"]:
            errors.append(f"Invalid FPS {fps:.2f}; expected ~30fps.")
        if not checks["video_codec_h264"]:
            errors.append(f"Invalid video codec {vcodec}; expected h264.")
        if not checks["pix_fmt_yuv420p"]:
            errors.append(f"Invalid pixel format {pix_fmt}; expected yuv420p.")
    else:
        checks["resolution_1080x1920"] = False
        checks["fps_approx_30"] = False
        errors.append("No video stream found in final.mp4.")

    checks["duration_15_to_60s"] = (min_dur <= duration <= max_dur)
    if not checks["duration_15_to_60s"]:
        errors.append(f"Duration {duration:.2f}s outside allowed [{min_dur:.0f}s, {max_dur:.0f}s] range.")

    if a_stream:
        acodec = str(a_stream.get("codec_name", ""))
        sr = int(a_stream.get("sample_rate", 0))
        metrics["audio_codec"] = acodec
        metrics["audio_sample_rate"] = sr
        checks["audio_codec_aac"] = (acodec == "aac")
        checks["audio_sample_rate_48k"] = (sr == 48000)
        if not checks["audio_codec_aac"]:
            errors.append(f"Invalid audio codec {acodec}; expected aac.")
        if not checks["audio_sample_rate_48k"]:
            errors.append(f"Invalid audio sample rate {sr}; expected 48000.")
    else:
        checks["audio_codec_aac"] = False
        checks["audio_sample_rate_48k"] = False
        errors.append("No audio stream found in final.mp4.")

    # 3. Audio non-silence check via volumedetect
    vd_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-i",
        str(mp4),
        "-af",
        "volumedetect",
        "-f",
        "null",
        "-",
    ]
    vd_proc = subprocess.run(
        vd_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    mean_match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", vd_proc.stderr)
    max_match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", vd_proc.stderr)
    mean_db = float(mean_match.group(1)) if mean_match else -91.0
    max_db = float(max_match.group(1)) if max_match else -91.0
    metrics["mean_volume_db"] = mean_db
    metrics["max_volume_db"] = max_db

    checks["audio_non_silent"] = (mean_db > -40.0 and max_db > -20.0)
    if not checks["audio_non_silent"]:
        errors.append(f"Audio appears silent or too quiet (mean={mean_db} dB, max={max_db} dB).")

    # 4. Cover thumbnail check
    cover_ok = False
    if cover_path.exists():
        try:
            with Image.open(cover_path) as cimg:
                cw, ch = cimg.size
                metrics["cover_width"] = cw
                metrics["cover_height"] = ch
                cover_ok = (cw == expected_w and ch == expected_h)
        except Exception as exc:
            warnings.append(f"Could not inspect cover.png: {exc}")
    else:
        warnings.append("cover.png missing.")
    checks["cover_1080x1920"] = cover_ok

    # 5. Record active TTS engine from work/timeline.json if present
    tts_engine: str | None = None
    timeline_path = jdir / "work" / "timeline.json"
    if timeline_path.exists():
        try:
            tl = read_json(timeline_path)
            tts_engine = tl.get("tts_engine")
            if tts_engine:
                metrics["tts_engine"] = tts_engine
        except Exception:
            pass

    status = "PASS" if len(errors) == 0 else "FAIL"
    report = {
        "status": status,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "tts_engine": tts_engine,
        "video_path": str(mp4),
        "cover_path": str(cover_path) if cover_path.exists() else None,
        "checks": checks,
        "metrics": metrics,
        "errors": errors,
        "warnings": warnings,
    }
    write_json_atomic(jdir / "qc_report.json", report)
    return report


def build_tiktok_video(
    job_json_path: str | Path,
    config: dict[str, Any] | None = None,
    strict_policy: bool | None = None,
    skip_policy: bool = False,
) -> dict[str, Any]:
    """Full build pipeline: policy check -> TTS & ASS -> motion scenes -> overlays -> loudnorm -> QC."""
    cfg = config or load_config()
    video_cfg = cfg["video"]
    jpath = Path(job_json_path).resolve()
    jdir = jpath.parent
    job = read_json(jpath)

    # 1. Policy Guard check
    if not skip_policy:
        policy_report = check_job_file(jpath, strict=strict_policy, write_report=True)
        if policy_report["status"] != "PASS":
            return {
                "status": "POLICY_FAIL",
                "job_dir": str(jdir),
                "policy_report": policy_report,
                "qc_report": None,
            }
    else:
        policy_path = jdir / "policy_report.json"
        policy_report = read_json(policy_path) if policy_path.exists() else {"status": "SKIPPED"}

    # Validate scene images exist before spending TTS/render time
    scenes = job.get("scenes") or []
    resolved_images: list[Path] = []
    for idx, scene in enumerate(scenes):
        img_ref = scene.get("image")
        if not img_ref:
            raise ValueError(f"Scene {idx + 1} missing 'image' field.")
        img_path = Path(img_ref)
        if not img_path.is_absolute():
            img_path = jdir / img_path
        if not img_path.exists():
            raise FileNotFoundError(f"Scene {idx + 1} image not found: {img_path}")
        resolved_images.append(img_path)

    work_dir = jdir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 2. Per-scene TTS synthesis + Safe Zone ASS subtitles
    timeline = synthesize_job_narration(job, work_dir=work_dir, config=cfg)
    total_duration = float(timeline["total_duration"])
    narration_wav = Path(timeline["narration_wav"])
    timeline_scenes = timeline["scenes"]

    # 3. Mix audio (Narration + BGM/Ambient + Hook Whoosh) & normalize to -14 LUFS
    bgm_source = _find_bgm_file(job, jdir, cfg)
    master_audio_wav = _mix_and_normalize_audio(
        narration_wav=narration_wav,
        bgm_source=bgm_source,
        work_dir=work_dir,
        total_duration=total_duration,
        config=cfg,
    )

    # 4. Prepare high-res canvases & render per-scene smooth motion clips
    width = int(video_cfg.get("width", 1080))
    height = int(video_cfg.get("height", 1920))
    fps = int(video_cfg.get("fps", 30))
    trans_dur = float(video_cfg.get("transition_duration", 0.25))

    clips_dir = work_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    scene_clips: list[Path] = []
    n_scenes = len(timeline_scenes)

    for idx, (sc_info, img_path) in enumerate(zip(timeline_scenes, resolved_images)):
        canvas_png = clips_dir / f"scene_{idx + 1:02d}_canvas.png"
        _prepare_scene_canvas(img_path, canvas_png, canvas_w=1620, canvas_h=2880)

        # Add transition overlap duration to every clip except the final clip
        clip_dur = float(sc_info["duration"]) + (trans_dur if idx < n_scenes - 1 else 0.0)
        clip_mp4 = clips_dir / f"scene_{idx + 1:02d}_motion.mp4"
        _render_motion_scene_clip(
            canvas_png=canvas_png,
            output_mp4=clip_mp4,
            duration=clip_dur,
            motion_index=idx,
            width=width,
            height=height,
            fps=fps,
        )
        scene_clips.append(clip_mp4)

    # 5. Create Pillow overlays (5s Hook Banner + Bottom-Left CTA Yellow Cart Pointer) & Cover
    hook_text = str(job.get("hook_banner", "")).strip()
    hook_png = work_dir / "hook_overlay.png"
    create_hook_banner_overlay(hook_text, hook_png, config=cfg)

    cta_scenes = [sc for sc in timeline_scenes if sc.get("cta_arrow")]
    cta_text = ""
    for sc in cta_scenes:
        if sc.get("cta_text"):
            cta_text = str(sc["cta_text"]).strip()
            break
    if not cta_text:
        cta_text = str(job.get("cta_text", "BẤM GIỎ HÀNG GÓC TRÁI")).strip()
    cta_png = work_dir / "cta_overlay.png"
    create_cta_cart_overlay(cta_text, cta_png, config=cfg)

    cover_png = jdir / "cover.png"
    create_cover_thumbnail(
        scene1_image_path=resolved_images[0],
        hook_text=hook_text or str(job.get("product_name", "")),
        product_name=str(job.get("product_name", "")),
        output_png=cover_png,
        config=cfg,
    )

    # 6. Composite xfade chain + Hook Banner (0..5s) + CTA Bounce Badge + Safe Zone ASS Subtitles
    final_mp4 = jdir / "final.mp4"
    input_args: list[str] = []
    for clip in scene_clips:
        input_args.extend(["-i", str(clip.resolve())])

    hook_idx = len(scene_clips)
    cta_idx = hook_idx + 1
    audio_idx = cta_idx + 1

    input_args.extend(["-loop", "1", "-t", f"{total_duration:.3f}", "-i", str(hook_png.resolve())])
    input_args.extend(["-loop", "1", "-t", f"{total_duration:.3f}", "-i", str(cta_png.resolve())])
    input_args.extend(["-i", str(master_audio_wav.resolve())])

    filter_parts: list[str] = []
    # Normalize timebase/fps for xfade reliability
    for idx in range(n_scenes):
        filter_parts.append(f"[{idx}:v]fps={fps},format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{idx}]")

    transitions = ("fade", "smoothleft", "smoothright", "fade")
    if n_scenes == 1:
        current_v = "v0"
    else:
        current_v = "v0"
        cumulative = 0.0
        for idx in range(n_scenes - 1):
            cumulative += float(timeline_scenes[idx]["duration"])
            out_label = f"xf{idx}"
            tr_name = transitions[idx % len(transitions)]
            filter_parts.append(
                f"[{current_v}][v{idx + 1}]xfade=transition={tr_name}:"
                f"duration={trans_dur:.3f}:offset={cumulative:.3f}[{out_label}]"
            )
            current_v = out_label

    # Overlay 5-second Hook Banner during Scene 1
    hook_end = min(float(video_cfg.get("hook_duration", 5.0)), float(timeline_scenes[0]["end"]))
    if hook_text and hook_end > 0.2:
        fade_out_st = max(0.2, hook_end - 0.25)
        filter_parts.append(
            f"[{hook_idx}:v]format=rgba,fade=t=in:st=0:d=0.18:alpha=1,"
            f"fade=t=out:st={fade_out_st:.3f}:d=0.25:alpha=1[hook_rgba]"
        )
        filter_parts.append(
            f"[{current_v}][hook_rgba]overlay=0:0:enable='between(t,0,{hook_end:.3f})':shortest=1[vhook]"
        )
        current_v = "vhook"

    # Overlay CTA Yellow-Cart Pointer Badge during CTA scenes (with gentle safe vertical bounce)
    if cta_scenes:
        enable_terms = [f"between(t,{sc['start']:.3f},{sc['end']:.3f})" for sc in cta_scenes]
        cta_enable = "+".join(enable_terms)
        filter_parts.append(f"[{cta_idx}:v]format=rgba[cta_rgba]")
        filter_parts.append(
            f"[{current_v}][cta_rgba]overlay=x=0:y='6*sin(2*PI*t*2.2)':"
            f"enable='{cta_enable}':shortest=1[vcta]"
        )
        current_v = "vcta"

    # Burn UTF-8 ASS subtitles (run with cwd=work_dir so Windows path escaping is 100% clean)
    filter_parts.append(f"[{current_v}]ass=subtitles.ass,format=yuv420p[vout]")

    filter_complex = ";".join(filter_parts)

    crf = str(video_cfg.get("crf", 20))
    preset = str(video_cfg.get("preset", "medium"))
    audio_bitrate = str(video_cfg.get("audio_bitrate", "192k"))
    sample_rate = str(video_cfg.get("audio_sample_rate", 48000))

    cmd_final = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *input_args,
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        f"{audio_idx}:a",
        "-t",
        f"{total_duration:.3f}",
        "-r",
        str(fps),
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        crf,
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-ar",
        sample_rate,
        "-ac",
        "2",
        str(final_mp4.resolve()),
    ]
    _run_subprocess(cmd_final, "composite final TikTok MP4", cwd=work_dir)

    # 7. Automated Technical QC
    qc_report = run_technical_qc(jdir, video_path=final_mp4, config=cfg)

    return {
        "status": "PASS" if qc_report["status"] == "PASS" else "QC_FAIL",
        "job_dir": str(jdir),
        "video_path": str(final_mp4),
        "cover_path": str(cover_png),
        "subtitles_path": str(work_dir / "subtitles.ass"),
        "timeline": timeline,
        "policy_report": policy_report,
        "qc_report": qc_report,
    }
