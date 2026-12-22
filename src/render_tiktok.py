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

from array import array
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

OPENING_PUNCH_DURATION_SEC = 0.45
OPENING_PUNCH_ZOOM_DELTA = 0.07
OPENING_SFX_DURATION_SEC = 0.22
OPENING_SFX_VOLUME_DB = -16.0

DEFAULT_RED_SPLIT_OPTIONS: dict[str, Any] = {
    "accent_color": "#A80B1A",
    "split_ratio": 0.60,
    "divider_height_px": 10,
    "hide_subtitles_in_red_split": True,
}

DEFAULT_GRADIENT_HERO_OPTIONS: dict[str, Any] = {
    "gradient_color": "#0B47B8",
    "kicker_text": "",
    "hide_subtitles_in_scene1": True,
}


def resolve_style_options(job: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return normalized (style_name, style_options) for a job dict."""
    style = str(job.get("style") or "standard").strip().lower()
    raw_opts = job.get("style_options") if isinstance(job.get("style_options"), dict) else {}
    opts = {
        "accent_color": str(raw_opts.get("accent_color") or DEFAULT_RED_SPLIT_OPTIONS["accent_color"]).strip(),
        "split_ratio": max(0.35, min(0.75, float(raw_opts.get("split_ratio", DEFAULT_RED_SPLIT_OPTIONS["split_ratio"])))),
        "divider_height_px": max(0, int(raw_opts.get("divider_height_px", DEFAULT_RED_SPLIT_OPTIONS["divider_height_px"]))),
        "hide_subtitles_in_red_split": bool(
            raw_opts.get("hide_subtitles_in_red_split", DEFAULT_RED_SPLIT_OPTIONS["hide_subtitles_in_red_split"])
        ),
        "gradient_color": str(
            raw_opts.get("gradient_color") or DEFAULT_GRADIENT_HERO_OPTIONS["gradient_color"]
        ).strip(),
        "kicker_text": unicodedata.normalize(
            "NFC", str(raw_opts.get("kicker_text") or DEFAULT_GRADIENT_HERO_OPTIONS["kicker_text"])
        ).strip(),
        "hide_subtitles_in_scene1": bool(
            raw_opts.get("hide_subtitles_in_scene1", DEFAULT_GRADIENT_HERO_OPTIONS["hide_subtitles_in_scene1"])
        ),
    }
    return style, opts


def _parse_hex_color(color_str: str, fallback: tuple[int, int, int] = (168, 11, 26)) -> tuple[int, int, int]:
    """Parse '#RRGGBB' or '#RGB' hex color into an (R, G, B) tuple."""
    raw = (color_str or "").strip().lstrip("#")
    if len(raw) == 3 and all(c in "0123456789abcdefABCDEF" for c in raw):
        raw = "".join(c * 2 for c in raw)
    if len(raw) == 6 and all(c in "0123456789abcdefABCDEF" for c in raw):
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    return fallback


def _load_red_split_font(size: int, config: dict[str, Any] | None = None) -> ImageFont.FreeTypeFont:
    """Prefer Windows Segoe UI Bold or Arial Bold for Vietnamese red-split typography."""
    for cand in (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        p = Path(cand)
        if p.exists():
            return ImageFont.truetype(str(p), size=size)
    return _load_font(size, bold=True, config=config)


def _wrap_multiline_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 4,
) -> tuple[list[str], bool]:
    """Wrap text respecting explicit '\\n' line breaks; returns (lines, overflowed)."""
    norm = unicodedata.normalize("NFC", text or "").replace("\r\n", "\n").strip()
    if not norm:
        return [], False

    lines: list[str] = []
    overflowed = False
    for para in norm.split("\n"):
        words = para.strip().split()
        if not words:
            continue
        current: list[str] = []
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
        if overflowed:
            break
        if current:
            lines.append(" ".join(current))
            if len(lines) > max_lines:
                overflowed = True
                break

    if not overflowed:
        for ln in lines:
            bbox = draw.textbbox((0, 0), ln, font=font)
            if (bbox[2] - bbox[0]) > max_width:
                overflowed = True
                break
    return lines[:max_lines], overflowed


def _fit_red_split_hook_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int = 930,
    max_height: int = 230,
    config: dict[str, Any] | None = None,
) -> tuple[ImageFont.FreeTypeFont, list[str], int]:
    """Fit bold Vietnamese hook text into red-split safe zone (~52-56px preferred)."""
    for size in (56, 54, 52, 48, 44, 40, 36):
        font = _load_red_split_font(size, config=config)
        lines, overflowed = _wrap_multiline_text(draw, text, font, max_width=max_width, max_lines=4)
        if not lines:
            return font, [], size
        line_gap = max(12, int(round(size * 0.30)))
        line_h = int(round(size * 1.15))
        total_h = len(lines) * line_h + max(0, len(lines) - 1) * line_gap
        if not overflowed and total_h <= max_height:
            return font, lines, size

    font = _load_red_split_font(36, config=config)
    lines, _ = _wrap_multiline_text(draw, text, font, max_width=max_width, max_lines=4)
    return font, lines, 36


def create_red_split_panel_overlay(
    hook_text: str,
    output_png: str | Path,
    style_options: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    """Create 1080x1920 RGBA overlay for red_split_beatdrop Scene 1.

    Top split_ratio (default 60% = 1152px) stays transparent so the motion video
    shows through; below it renders a crisp white divider bar, solid accent_color
    panel, white left vertical accent bar, and bold Vietnamese hook text in y=1230..1460.
    """
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])
    opts = {**DEFAULT_RED_SPLIT_OPTIONS, **(style_options or {})}

    split_ratio = max(0.35, min(0.75, float(opts["split_ratio"])))
    top_h = int(round(height * split_ratio))
    top_h -= top_h % 2  # keep even for yuv420p
    divider_h = max(0, int(opts["divider_height_px"]))
    accent_rgb = _parse_hex_color(str(opts["accent_color"]))

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # Crisp white horizontal divider bar
    if divider_h > 0:
        draw.rectangle([0, top_h, width, top_h + divider_h], fill=(255, 255, 255, 255))

    # Solid crimson red bottom panel
    panel_y0 = top_h + divider_h
    draw.rectangle([0, panel_y0, width, height], fill=(*accent_rgb, 255))

    clean = unicodedata.normalize("NFC", hook_text or "").strip()
    if clean:
        text_x = 86
        max_text_w = min(930, width - text_x - 56)
        zone_top = max(panel_y0 + 68, 1230)
        zone_bottom = min(height - 460, 1460)
        zone_h = max(140, zone_bottom - zone_top)

        font, lines, font_size = _fit_red_split_hook_text(
            draw=draw,
            text=clean,
            max_width=max_text_w,
            max_height=zone_h,
            config=cfg,
        )

        if lines:
            line_gap = max(14, int(round(font_size * 0.32)))
            metrics: list[tuple[str, int, int, int]] = []
            for ln in lines:
                bb = draw.textbbox((0, 0), ln, font=font)
                # (text, width, height, top_offset)
                metrics.append((ln, bb[2] - bb[0], bb[3] - bb[1], bb[1]))

            total_text_h = sum(m[2] for m in metrics) + line_gap * max(0, len(metrics) - 1)
            y_start = zone_top + max(0, (zone_h - total_text_h) // 3)

            # Crisp white vertical accent bar on left (x=58, width=8px) matching text block
            bar_x0 = 58
            bar_w = 8
            bar_y0 = max(panel_y0 + 36, y_start - 8)
            bar_y1 = min(zone_bottom + 24, y_start + total_text_h + 12)
            # Subtle shadow behind accent bar
            draw.rounded_rectangle(
                [bar_x0 + 2, bar_y0 + 3, bar_x0 + bar_w + 2, bar_y1 + 3],
                radius=4,
                fill=(0, 0, 0, 150),
            )
            draw.rounded_rectangle(
                [bar_x0, bar_y0, bar_x0 + bar_w, bar_y1],
                radius=4,
                fill=(255, 255, 255, 255),
            )

            # Render bold white Vietnamese lines with crisp dark drop shadow + subtle edge contrast
            y_cursor = y_start
            for ln, _lw, lh, top_off in metrics:
                draw_y = y_cursor - top_off
                # Crisp dark drop shadow
                draw.text((text_x + 3, draw_y + 4), ln, font=font, fill=(10, 4, 6, 210))
                draw.text(
                    (text_x, draw_y),
                    ln,
                    font=font,
                    fill=(255, 255, 255, 255),
                    stroke_width=2,
                    stroke_fill=(20, 4, 8, 175),
                )
                y_cursor += lh + line_gap

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "PNG")
    return out_path


def _fit_gradient_hero_hook_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int = 820,
    max_height: int = 300,
    config: dict[str, Any] | None = None,
) -> tuple[ImageFont.FreeTypeFont, list[str], int]:
    """Fit bold ALL-CAPS Vietnamese hook text into gradient-hero safe zone (~46-50px preferred)."""
    for size in (50, 48, 46, 44, 42, 38, 34):
        font = _load_red_split_font(size, config=config)
        lines, overflowed = _wrap_multiline_text(draw, text, font, max_width=max_width, max_lines=5)
        if not lines:
            return font, [], size
        line_gap = max(12, int(round(size * 0.28)))
        line_h = int(round(size * 1.15))
        total_h = len(lines) * line_h + max(0, len(lines) - 1) * line_gap
        if not overflowed and total_h <= max_height:
            return font, lines, size

    font = _load_red_split_font(34, config=config)
    lines, _ = _wrap_multiline_text(draw, text, font, max_width=max_width, max_lines=5)
    return font, lines, 34


def create_gradient_hero_overlay(
    hook_text: str,
    output_png: str | Path,
    style_options: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    """Create 1080x1920 RGBA gradient poster overlay for gradient_hero_beatdrop Scene 1.

    - Vertical bottom gradient in `gradient_color` (default #0B47B8 Royal Blue):
      transparent for y=0..820, smoothly ramping alpha 0 -> 240 across y=820..1300,
      solid alpha=255 for y=1300..1920.
    - Optional bold gold/yellow `kicker_text` with crisp dark outline at x=68, y=1040.
    - Bold ALL-CAPS white Vietnamese `hook_banner` (explicit '\\n' supported, ~46-50px)
      with crisp black drop shadow, left-aligned at x=68, y=1110..1410, max width 820px
      so it stays completely clear of TikTok right-side buttons and bottom y>=1460 UI.
    """
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])
    opts = {**DEFAULT_GRADIENT_HERO_OPTIONS, **(style_options or {})}

    grad_rgb = _parse_hex_color(str(opts["gradient_color"]), fallback=(11, 71, 184))
    ramp_start_y = 820
    ramp_end_y = 1300

    # Build exact 1px-wide vertical RGBA gradient strip then expand horizontally
    strip_pixels: list[tuple[int, int, int, int]] = []
    ramp_span = max(1, ramp_end_y - ramp_start_y)
    for y in range(height):
        if y <= ramp_start_y:
            strip_pixels.append((0, 0, 0, 0))
        elif y < ramp_end_y:
            t = (y - ramp_start_y) / ramp_span
            smooth = t * t * (3.0 - 2.0 * t)
            alpha = int(round(240.0 * smooth))
            strip_pixels.append((*grad_rgb, alpha))
        else:
            strip_pixels.append((*grad_rgb, 255))

    strip = Image.new("RGBA", (1, height))
    strip.putdata(strip_pixels)
    canvas = strip.resize((width, height), resample=Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(canvas)

    text_x = 68
    max_text_w = min(820, width - text_x - 192)

    # Optional kicker / hashtag line above hook text at x=68, y=1040
    kicker = unicodedata.normalize("NFC", str(opts.get("kicker_text") or "")).strip()
    if kicker:
        kicker_font = _load_red_split_font(38, config=cfg)
        for ksize in (38, 36, 34, 30, 26):
            cand_font = _load_red_split_font(ksize, config=cfg)
            kbb = draw.textbbox((0, 0), kicker, font=cand_font)
            kicker_font = cand_font
            if (kbb[2] - kbb[0]) <= max_text_w:
                break
        kbb = draw.textbbox((0, 0), kicker, font=kicker_font)
        kicker_draw_y = 1040 - kbb[1]
        # Crisp black drop shadow + bold gold/yellow with dark outline
        draw.text((text_x + 2, kicker_draw_y + 3), kicker, font=kicker_font, fill=(0, 0, 0, 220))
        draw.text(
            (text_x, kicker_draw_y),
            kicker,
            font=kicker_font,
            fill=(255, 214, 51, 255),
            stroke_width=3,
            stroke_fill=(12, 14, 20, 235),
        )

    # Bold ALL-CAPS Vietnamese Hook text at x=68, y=1110..1410, max width 820px
    clean_hook = unicodedata.normalize("NFC", hook_text or "").strip().upper()
    if clean_hook:
        zone_top = 1110
        zone_bottom = min(height - 510, 1410)
        zone_h = max(180, zone_bottom - zone_top)

        font, lines, font_size = _fit_gradient_hero_hook_text(
            draw=draw,
            text=clean_hook,
            max_width=max_text_w,
            max_height=zone_h,
            config=cfg,
        )
        if lines:
            line_gap = max(12, int(round(font_size * 0.28)))
            metrics: list[tuple[str, int, int, int]] = []
            for ln in lines:
                bb = draw.textbbox((0, 0), ln, font=font)
                metrics.append((ln, bb[2] - bb[0], bb[3] - bb[1], bb[1]))

            total_text_h = sum(m[2] for m in metrics) + line_gap * max(0, len(metrics) - 1)
            if kicker:
                y_start = zone_top
            else:
                y_start = zone_top + max(0, min(36, (zone_h - total_text_h) // 4))
            # Clamp bottom strictly <= zone_bottom (1410) so text stays well clear of y>=1460
            if y_start + total_text_h > zone_bottom:
                y_start = max(zone_top, zone_bottom - total_text_h)

            y_cursor = y_start
            for ln, _lw, lh, top_off in metrics:
                draw_y = y_cursor - top_off
                # Crisp black drop shadow + bold white text with subtle dark edge for vibrant contrast
                draw.text((text_x + 3, draw_y + 4), ln, font=font, fill=(0, 0, 0, 230))
                draw.text(
                    (text_x, draw_y),
                    ln,
                    font=font,
                    fill=(255, 255, 255, 255),
                    stroke_width=2,
                    stroke_fill=(8, 10, 16, 185),
                )
                y_cursor += lh + line_gap

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "PNG")
    return out_path


def create_variant_label_overlay(
    label_text: str,
    output_png: str | Path,
    config: dict[str, Any] | None = None,
) -> Path:
    """Create 1080x1920 transparent PNG with minimalist variant pill at upper-left Safe Zone (x=60, y=250)."""
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    clean = unicodedata.normalize("NFC", label_text or "").strip()
    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not clean:
        canvas.save(out_path, "PNG")
        return out_path

    draw = ImageDraw.Draw(canvas)
    pill_x0 = 60
    pill_y0 = 250
    max_pill_w = min(760, width - pill_x0 - 200)
    pad_x = 28
    pad_y = 16
    dot_space = 22

    font, lines = _fit_text_lines(
        draw=draw,
        text=clean,
        max_width=max_pill_w - pad_x * 2 - dot_space,
        max_lines=1,
        max_font_size=34,
        min_font_size=24,
        bold=True,
        config=cfg,
    )
    rendered = lines[0] if lines else clean
    bb = draw.textbbox((0, 0), rendered, font=font)
    tw = bb[2] - bb[0]
    th = bb[3] - bb[1]

    pill_w = min(max_pill_w, tw + pad_x * 2 + dot_space)
    pill_h = max(62, th + pad_y * 2)
    pill_x1 = pill_x0 + pill_w
    pill_y1 = pill_y0 + pill_h
    radius = pill_h // 2

    # Subtle soft shadow
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        [pill_x0 + 2, pill_y0 + 5, pill_x1 + 2, pill_y1 + 5],
        radius=radius,
        fill=(0, 0, 0, 125),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))
    canvas = Image.alpha_composite(canvas, shadow)
    draw = ImageDraw.Draw(canvas)

    # Sleek translucent dark rounded badge
    draw.rounded_rectangle(
        [pill_x0, pill_y0, pill_x1, pill_y1],
        radius=radius,
        fill=(14, 16, 22, 192),
        outline=(255, 255, 255, 95),
        width=2,
    )

    # Minimalist crisp accent dot on left
    dot_r = 6
    dot_cx = pill_x0 + 24
    dot_cy = pill_y0 + pill_h // 2
    draw.ellipse(
        [dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r],
        fill=(255, 212, 59, 255),
    )

    # Crisp white Vietnamese text
    tx = pill_x0 + pad_x + dot_space - 4
    ty = pill_y0 + (pill_h - th) // 2 - bb[1]
    draw.text((tx + 1, ty + 2), rendered, font=font, fill=(0, 0, 0, 160))
    draw.text((tx, ty), rendered, font=font, fill=(255, 255, 255, 255))

    canvas.save(out_path, "PNG")
    return out_path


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
    pill_x: int | None = None,
    pill_y: int | None = None,
) -> Path:
    """Create 1080x1920 transparent PNG with bottom-left CTA yellow-cart pointer badge.

    Default placement sits strictly inside Safe Zone (x >= 68, y in [1330, 1432]) below
    subtitles and directly above TikTok's bottom-left yellow cart. Optional pill_x/pill_y
    override allows custom placement (e.g. x=64, y=1390 for red_split_beatdrop).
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
    safe_left = int(pill_x) if pill_x is not None else max(68, int(safe.get("left", 60)) + 8)
    safe_bottom_y = height - int(safe.get("bottom", 480))  # 1440
    # Leave room for pointer arrow tip ending cleanly at safe_bottom_y - 8 (1432)
    arrow_h = 22
    pill_h = 74 if pill_y is not None else 78
    if pill_y is not None:
        pill_y0 = int(pill_y)
        pill_y1 = pill_y0 + pill_h
    else:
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


def _resolve_scene_image_path(raw_path: str | Path, job_dir: Path) -> Path:
    p = Path(raw_path)
    if not p.is_absolute():
        p = job_dir / p
    return p


def _prepare_red_split_top_canvas(
    scene: dict[str, Any],
    job_dir: Path,
    dst_png: Path,
    canvas_w: int = 1620,
    canvas_h: int = 1728,
) -> Path:
    """Prepare the top 60% image canvas for red_split_beatdrop Scene 1.

    Supports side-by-side `split_images: [left_path, right_path]` stitched cleanly
    with a crisp center seam, or falls back to single `image` / `image_path`.
    """
    split_imgs = scene.get("split_images")
    dst_png.parent.mkdir(parents=True, exist_ok=True)

    if isinstance(split_imgs, (list, tuple)) and len(split_imgs) >= 2:
        left_path = _resolve_scene_image_path(split_imgs[0], job_dir)
        right_path = _resolve_scene_image_path(split_imgs[1], job_dir)
        half_w = canvas_w // 2
        right_w = canvas_w - half_w
        stitched = Image.new("RGB", (canvas_w, canvas_h))
        with Image.open(left_path) as l_raw:
            left_fit = ImageOps.fit(l_raw.convert("RGB"), (half_w, canvas_h), method=Image.Resampling.LANCZOS)
            stitched.paste(left_fit, (0, 0))
        with Image.open(right_path) as r_raw:
            right_fit = ImageOps.fit(r_raw.convert("RGB"), (right_w, canvas_h), method=Image.Resampling.LANCZOS)
            stitched.paste(right_fit, (half_w, 0))
        stitched.save(dst_png, "PNG")
        return dst_png

    single_ref = scene.get("image") or scene.get("image_path")
    if not single_ref:
        raise ValueError("Scene 1 requires either 'split_images' (2 paths) or 'image'/'image_path'.")
    single_path = _resolve_scene_image_path(single_ref, job_dir)
    with Image.open(single_path) as img:
        fitted = ImageOps.fit(img.convert("RGB"), (canvas_w, canvas_h), method=Image.Resampling.LANCZOS)
        fitted.save(dst_png, "PNG")
    return dst_png


def create_red_split_cover_thumbnail(
    scene: dict[str, Any],
    job_dir: Path,
    hook_text: str,
    output_png: str | Path,
    style_options: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    """Render Scene 1's iconic 60/40 split red-panel composition cleanly as 1080x1920 cover.png."""
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])
    opts = {**DEFAULT_RED_SPLIT_OPTIONS, **(style_options or {})}

    split_ratio = max(0.35, min(0.75, float(opts["split_ratio"])))
    top_h = int(round(height * split_ratio))
    top_h -= top_h % 2

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_top = out_path.parent / "_tmp_red_split_top.png"
    tmp_panel = out_path.parent / "_tmp_red_split_panel.png"

    try:
        _prepare_red_split_top_canvas(scene, job_dir, tmp_top, canvas_w=width, canvas_h=top_h)
        create_red_split_panel_overlay(hook_text, tmp_panel, style_options=opts, config=cfg)

        base = Image.new("RGBA", (width, height), (0, 0, 0, 255))
        with Image.open(tmp_top) as top_img:
            base.paste(top_img.convert("RGBA"), (0, 0))
        with Image.open(tmp_panel) as panel_img:
            base = Image.alpha_composite(base, panel_img.convert("RGBA"))
        base.convert("RGB").save(out_path, "PNG")
    finally:
        for tmp in (tmp_top, tmp_panel):
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    return out_path


def create_gradient_hero_cover_thumbnail(
    scene1_image_path: str | Path,
    hook_text: str,
    output_png: str | Path,
    style_options: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    """Render Scene 1's vibrant gradient_hero_beatdrop poster frame cleanly as 1080x1920 cover.png."""
    cfg = config or load_config()
    width = int(cfg["video"]["width"])
    height = int(cfg["video"]["height"])
    opts = {**DEFAULT_GRADIENT_HERO_OPTIONS, **(style_options or {})}

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_overlay = out_path.parent / "_tmp_gradient_hero_overlay.png"

    try:
        with Image.open(scene1_image_path) as raw:
            base = ImageOps.fit(
                raw.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS
            ).convert("RGBA")
        create_gradient_hero_overlay(
            hook_text=hook_text,
            output_png=tmp_overlay,
            style_options=opts,
            config=cfg,
        )
        with Image.open(tmp_overlay) as ov_img:
            base = Image.alpha_composite(base, ov_img.convert("RGBA"))
        base.convert("RGB").save(out_path, "PNG")
    finally:
        if tmp_overlay.exists():
            try:
                tmp_overlay.unlink()
            except OSError:
                pass
    return out_path


def build_opening_punch_zoompan_expr(
    frames: int,
    fps: int,
    target_end_zoom: float = 1.04,
    punch_duration_sec: float = OPENING_PUNCH_DURATION_SEC,
    punch_zoom: float = OPENING_PUNCH_ZOOM_DELTA,
) -> tuple[str, str, str]:
    """Build smooth ease-out opening punch-in (1.07 -> 1.00 in first 0.45s) + gentle slow zoom-in.

    Includes a subtle upward entrance glide strictly bounded inside the zoom margin so
    frame 0.0s..3.0s is immediately alive and never static without risking black edges.
    """
    p_frames = max(1, min(frames, int(round(punch_duration_sec * fps))))
    rest_denom = max(1, frames - p_frames - 1)
    end_delta = max(0.0, float(target_end_zoom) - 1.0)
    pz = max(0.01, float(punch_zoom))

    z_expr = (
        f"if(lt(on,{p_frames}),"
        f"1.0+{pz:.4f}*pow(1-on/{p_frames},2),"
        f"1.0+{end_delta:.4f}*((on-{p_frames})/{rest_denom}))"
    )
    x_expr = "iw/2-(iw/zoom/2)"
    y_expr = (
        f"ih/2-(ih/zoom/2)+"
        f"if(lt(on,{p_frames}),(ih-ih/zoom)*0.18*pow(1-on/{p_frames},2),0)"
    )
    return z_expr, x_expr, y_expr


def _render_red_split_scene1_clip(
    top_canvas_png: Path,
    panel_overlay_png: Path,
    output_mp4: Path,
    duration: float,
    top_h: int = 1152,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    opening_punch: bool = True,
) -> Path:
    """Render red_split_beatdrop Scene 1: top 60% opening punch-in (1.07->1.00 in 0.45s) + smooth zoom + red panel."""
    frames = max(1, int(round(duration * fps)))
    n_denom = max(1, frames - 1)
    top_h_even = top_h - (top_h % 2)

    if opening_punch:
        z_expr, x_expr, y_expr = build_opening_punch_zoompan_expr(
            frames=frames,
            fps=fps,
            target_end_zoom=1.04,
            punch_duration_sec=OPENING_PUNCH_DURATION_SEC,
            punch_zoom=OPENING_PUNCH_ZOOM_DELTA,
        )
    else:
        z_expr = f"1.0+0.04*(on/{n_denom})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"

    filter_complex = (
        f"[0:v]zoompan=z='{z_expr}':"
        f"x='{x_expr}':y='{y_expr}':"
        f"d={frames}:s={width}x{top_h_even}:fps={fps},"
        f"pad={width}:{height}:0:0:color=black[top];"
        f"[1:v]format=rgba[panel];"
        f"[top][panel]overlay=0:0:shortest=1,format=yuv420p,setsar=1[vout]"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(top_canvas_png),
        "-loop",
        "1",
        "-t",
        f"{frames / fps:.4f}",
        "-i",
        str(panel_overlay_png),
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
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
    _run_subprocess(cmd, f"render red_split Scene 1 clip {output_mp4.name}")
    return output_mp4


def _render_motion_scene_clip(
    canvas_png: Path,
    output_mp4: Path,
    duration: float,
    motion_index: int,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    overlay_png: Path | None = None,
    opening_punch: bool = False,
) -> Path:
    """Render a single smooth-motion scene clip using high-res zoompan (with optional static overlay)."""
    frames = max(1, int(round(duration * fps)))
    n_denom = max(1, frames - 1)
    profile = motion_index % 4

    if opening_punch:
        z_expr, x_expr, y_expr = build_opening_punch_zoompan_expr(
            frames=frames,
            fps=fps,
            target_end_zoom=1.09,
            punch_duration_sec=OPENING_PUNCH_DURATION_SEC,
            punch_zoom=OPENING_PUNCH_ZOOM_DELTA,
        )
    elif profile == 0:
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

    if overlay_png is not None:
        filter_complex = (
            f"[0:v]zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':"
            f"d={frames}:s={width}x{height}:fps={fps}[base];"
            f"[1:v]format=rgba[ov];"
            f"[base][ov]overlay=0:0:shortest=1,format=yuv420p,setsar=1[vout]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(canvas_png),
            "-loop",
            "1",
            "-t",
            f"{frames / fps:.4f}",
            "-i",
            str(overlay_png),
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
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
    else:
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


def generate_opening_hook_sfx_wav(
    output_wav: Path,
    duration: float = OPENING_SFX_DURATION_SEC,
    sample_rate: int = 48000,
) -> Path:
    """Synthesize a crisp, subtle 0.0s attention-hook SFX (~0.22s soft-whoosh + bright soft pop).

    Designed to be mixed gently at -16 dB right at t=0.0s so frame 0 catches the ear
    without clipping or overpowering Scene 1 speech.
    """
    n_samples = max(1, int(round(duration * sample_rate)))
    rng = random.Random(303)
    two_pi = 2.0 * math.pi
    sin = math.sin
    exp = math.exp
    tanh = math.tanh

    hp_l = lp_l = prev_l = 0.0
    hp_r = lp_r = prev_r = 0.0
    pop_phase = 0.0
    pcm = array("h", [0]) * (n_samples * 2)

    for i in range(n_samples):
        t = i / sample_rate
        u = i / max(1, n_samples - 1)

        # 1. Short clean air whoosh (0.00s..0.22s) with smooth fast attack & natural fade-out
        whoosh_att = min(1.0, t / 0.014)
        whoosh_rel = sin(math.pi * u) ** 1.15 * exp(-u * 1.35)
        whoosh_env = whoosh_att * whoosh_rel
        # Sweeping bandpass air texture
        cutoff_alpha = 0.06 + 0.34 * sin(math.pi * min(1.0, u * 1.15))
        nl = rng.uniform(-1.0, 1.0)
        nr = rng.uniform(-1.0, 1.0)
        hp_l = 0.84 * (hp_l + nl - prev_l)
        prev_l = nl
        lp_l = lp_l + cutoff_alpha * (hp_l - lp_l)
        hp_r = 0.84 * (hp_r + nr - prev_r)
        prev_r = nr
        lp_r = lp_r + cutoff_alpha * (hp_r - lp_r)
        whoosh_l = lp_l * whoosh_env * 0.55
        whoosh_r = lp_r * whoosh_env * 0.55

        # 2. Bright soft pop transient near t=0.003s..0.11s (clean upward chirp + airy shimmer)
        pop_val = 0.0
        if t >= 0.002:
            tp = t - 0.002
            pop_freq = 480.0 + 520.0 * (1.0 - exp(-tp * 52.0))
            pop_phase += two_pi * pop_freq / sample_rate
            pop_att = min(1.0, tp / 0.004)
            pop_env = pop_att * exp(-tp * 34.0)
            shimmer_env = pop_att * exp(-tp * 58.0)
            pop_val = (sin(pop_phase) * pop_env * 0.58) + (sin(2.0 * pop_phase) * shimmer_env * 0.16)

        # Final micro fade-out in last 8ms to guarantee zero click
        tail_env = min(1.0, max(0.0, (duration - t) / 0.008))
        vl = tanh((whoosh_l + pop_val) * 1.05) * 0.72 * tail_env
        vr = tanh((whoosh_r + pop_val) * 1.05) * 0.72 * tail_env
        pcm[i * 2] = max(-32767, min(32767, int(vl * 32767.0)))
        pcm[i * 2 + 1] = max(-32767, min(32767, int(vr * 32767.0)))

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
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


def generate_beatdrop_bgm_wav(
    output_wav: Path,
    total_duration: float,
    beat_drop_sec: float,
    sample_rate: int = 48000,
    bpm: float = 120.0,
) -> Path:
    """Synthesize a clean royalty-free Chill-Trap / R&B beat-drop track (48kHz stereo, pure Python).

    - Intro (0s .. beat_drop_sec): warm minor R&B synth pad + subtle muffled pulse (~ -18 dB).
    - Drop (beat_drop_sec .. total_duration): punchy kick, tight snare/clap on 2 & 4, rolling
      120 BPM hi-hat groove, warm 808 bassline, and Rhodes-like chord stabs (~ -11 dB),
      fading out smoothly in the final 0.6s.
    """
    n_samples = max(1, int(round(total_duration * sample_rate)))
    drop_sample = max(0, min(n_samples, int(round(beat_drop_sec * sample_rate))))
    output_wav.parent.mkdir(parents=True, exist_ok=True)

    sin = math.sin
    exp = math.exp
    tanh = math.tanh
    two_pi = 2.0 * math.pi
    rng = random.Random(108)

    left = array("f", [0.0]) * n_samples
    right = array("f", [0.0]) * n_samples

    def _add_mono(buf_src: array, start_idx: int, gain_l: float, gain_r: float) -> None:
        end_idx = min(n_samples, start_idx + len(buf_src))
        if start_idx >= n_samples or end_idx <= 0:
            return
        src_off = max(0, -start_idx)
        dst_off = max(0, start_idx)
        count = end_idx - dst_off
        for k in range(count):
            v = buf_src[src_off + k]
            left[dst_off + k] += v * gain_l
            right[dst_off + k] += v * gain_r

    # --- 1. Precompute drum & FX one-shots ---
    # Punchy 808/Trap Kick (0.28s)
    kick_n = int(0.28 * sample_rate)
    kick_buf = array("f", [0.0]) * kick_n
    phase = 0.0
    for i in range(kick_n):
        t = i / sample_rate
        freq = 47.0 + 108.0 * exp(-t * 36.0)
        phase += two_pi * freq / sample_rate
        body = sin(phase) * exp(-t * 10.5)
        click = sin(two_pi * 1200.0 * t) * exp(-t * 180.0) * 0.28
        env = min(1.0, t / 0.0025)
        kick_buf[i] = tanh((body + click) * 1.45) * env

    # Tight Snare / Stereo Handclap (0.20s)
    snare_n = int(0.20 * sample_rate)
    snare_l = array("f", [0.0]) * snare_n
    snare_r = array("f", [0.0]) * snare_n
    hp_l = lp_l = hp_r = lp_r = 0.0
    prev_nl = prev_nr = 0.0
    for i in range(snare_n):
        t = i / sample_rate
        # 3 micro-layered clap bursts + smooth crisp tail
        clap_env = (
            exp(-t * 45.0)
            + (0.75 * exp(-((t - 0.011) * 55.0)) if t >= 0.011 else 0.0)
            + (0.60 * exp(-((t - 0.022) * 28.0)) if t >= 0.022 else 0.0)
        ) * 0.55
        tone = sin(two_pi * (195.0 - 45.0 * min(1.0, t * 20.0)) * t) * exp(-t * 28.0) * 0.45
        nl = rng.uniform(-1.0, 1.0)
        nr = rng.uniform(-1.0, 1.0)
        # Bandpass feel: simple 1-pole highpass then lowpass
        hp_l = 0.78 * (hp_l + nl - prev_nl)
        prev_nl = nl
        lp_l = lp_l + 0.38 * (hp_l - lp_l)
        hp_r = 0.78 * (hp_r + nr - prev_nr)
        prev_nr = nr
        lp_r = lp_r + 0.38 * (hp_r - lp_r)
        snare_l[i] = (tone + lp_l * clap_env) * 0.82
        snare_r[i] = (tone + lp_r * clap_env) * 0.82

    # Closed Hi-Hat (0.045s) & Open Hi-Hat (0.14s)
    def _make_hat(dur: float, decay: float) -> array:
        hn = int(dur * sample_rate)
        hb = array("f", [0.0]) * hn
        hp = prev_x = 0.0
        for i in range(hn):
            t = i / sample_rate
            x = rng.uniform(-1.0, 1.0)
            hp = 0.88 * (hp + x - prev_x)
            prev_x = x
            shimmer = 0.25 * sin(two_pi * 6400.0 * t) * sin(two_pi * 9200.0 * t)
            env = min(1.0, t / 0.0015) * exp(-t * decay)
            hb[i] = (hp * 0.85 + shimmer) * env
        return hb

    hat_closed = _make_hat(0.045, 78.0)
    hat_open = _make_hat(0.14, 22.0)

    # Pre-drop soft air riser (0.60s leading into beat_drop_sec)
    riser_n = int(0.60 * sample_rate)
    riser_buf = array("f", [0.0]) * riser_n
    lp = 0.0
    for i in range(riser_n):
        u = i / max(1, riser_n - 1)
        alpha = 0.02 + 0.26 * (u * u)
        lp = lp + alpha * (rng.uniform(-1.0, 1.0) - lp)
        swell = (u ** 2.2) * (1.0 - max(0.0, (u - 0.94) / 0.06))
        riser_buf[i] = lp * swell * 0.28

    # Subtle muffled intro pulse (0.14s)
    pulse_n = int(0.14 * sample_rate)
    pulse_buf = array("f", [0.0]) * pulse_n
    for i in range(pulse_n):
        t = i / sample_rate
        env = min(1.0, t / 0.012) * exp(-t * 24.0)
        pulse_buf[i] = sin(two_pi * (78.0 - 22.0 * min(1.0, t * 10.0)) * t) * env * 0.40

    # --- 2. Precompute Minor R&B Chords (Fm9 -> DbMaj9 -> AbMaj7 -> Eb6/9) ---
    # Frequencies for Rhodes stabs and 808 bass roots
    chord_defs = [
        (58.27 * 0.7492, (174.61, 207.65, 261.63, 311.13, 392.00)),  # Fm9  (F1 ~43.65Hz)
        (69.30,          (138.59, 174.61, 207.65, 261.63, 311.13)),  # DbMaj9 (Db2)
        (51.91,          (207.65, 261.63, 311.13, 392.00)),          # AbMaj7 (Ab1)
        (77.78,          (155.56, 196.00, 233.08, 261.63, 349.23)),  # Eb6/9  (Eb2)
    ]

    # Precompute 1-shot Rhodes chord stabs (1.15s each) & 808 bass notes (0.85s each)
    rhodes_n = int(1.15 * sample_rate)
    bass_n = int(0.85 * sample_rate)
    rhodes_bufs_l: list[array] = []
    rhodes_bufs_r: list[array] = []
    bass_bufs: list[array] = []

    for root_f, notes in chord_defs:
        rl = array("f", [0.0]) * rhodes_n
        rr = array("f", [0.0]) * rhodes_n
        n_notes = len(notes)
        inv_n = 1.0 / n_notes
        for i in range(rhodes_n):
            t = i / sample_rate
            att = min(1.0, t / 0.010)
            body_env = att * exp(-t * 2.15)
            bell_env = att * exp(-t * 14.0)
            sl = 0.0
            sr = 0.0
            for idx_f, f in enumerate(notes):
                w = two_pi * f * t
                tone = sin(w) * body_env + 0.24 * sin(2.0 * w) * bell_env + 0.08 * sin(3.0 * w) * bell_env
                pan = (idx_f / max(1, n_notes - 1)) * 0.5 + 0.25  # 0.25 .. 0.75
                sl += tone * (1.0 - pan * 0.45)
                sr += tone * (0.55 + pan * 0.45)
            rl[i] = sl * inv_n
            rr[i] = sr * inv_n
        rhodes_bufs_l.append(rl)
        rhodes_bufs_r.append(rr)

        bb = array("f", [0.0]) * bass_n
        # Ensure strong audibility on phone speakers via warm 2nd harmonic
        f_sub = root_f if root_f >= 50.0 else root_f * 2.0
        for i in range(bass_n):
            t = i / sample_rate
            att = min(1.0, t / 0.018)  # subtle sidechain pocket behind kick transient
            rel = min(1.0, max(0.0, (0.85 - t) / 0.08))
            env = att * rel * exp(-t * 1.45)
            fund = sin(two_pi * f_sub * t)
            harm2 = 0.38 * sin(two_pi * (f_sub * 2.0) * t)
            harm3 = 0.12 * sin(two_pi * (f_sub * 3.0) * t)
            bb[i] = tanh((fund + harm2 + harm3) * 1.35) * env
        bass_bufs.append(bb)

    # --- 3. Synthesize Intro (0 .. beat_drop_sec): Warm minor R&B pad + muffled pulse ---
    beat_sec = 60.0 / max(60.0, bpm)
    sixteenth_sec = beat_sec / 4.0
    intro_chords = [chord_defs[0][1], chord_defs[1][1]]  # Fm9 -> DbMaj9
    intro_chord_len = 2.0  # 1 bar at 120 BPM
    intro_gain = 0.56  # ~ -18 dBFS warm bed ducked under voiceover

    for i in range(drop_sample):
        t = i / sample_rate
        fade_in = min(1.0, t / 0.45)
        # Gentle dip right before drop for punchier contrast
        pre_drop_t = (drop_sample - i) / sample_rate
        pre_drop_dip = 1.0 if pre_drop_t > 0.18 else max(0.25, pre_drop_t / 0.18)

        c_pos = (t / intro_chord_len) % 2.0
        c_idx = int(c_pos)
        c_frac = c_pos - c_idx
        nxt_idx = 1 - c_idx
        xf = max(0.0, (c_frac - 0.80) / 0.20) if c_frac > 0.80 else 0.0

        lfo = 0.86 + 0.14 * sin(two_pi * 0.5 * t)
        c_a = intro_chords[c_idx]
        c_b = intro_chords[nxt_idx]
        sl = sr = 0.0
        for j in range(4):
            fa = c_a[j]
            fb = c_b[j]
            sa = sin(two_pi * fa * t) * 0.78 + sin(two_pi * (fa * 0.5) * t) * 0.22
            sb = sin(two_pi * fb * t) * 0.78 + sin(two_pi * (fb * 0.5) * t) * 0.22
            s = sa * (1.0 - xf) + sb * xf
            if j % 2 == 0:
                sl += s * 0.62
                sr += s * 0.45
            else:
                sl += s * 0.45
                sr += s * 0.62
        scale = intro_gain * fade_in * pre_drop_dip * lfo * 0.38
        left[i] += sl * scale
        right[i] += sr * scale

    # Subtle muffled pulse on each intro beat
    t_pulse = 0.0
    while t_pulse + 0.25 < beat_drop_sec:
        p_idx = int(round(t_pulse * sample_rate))
        _add_mono(pulse_buf, p_idx, intro_gain * 0.55, intro_gain * 0.55)
        t_pulse += beat_sec

    # Smooth riser right into beat drop
    if drop_sample > int(0.3 * sample_rate):
        riser_start = max(0, drop_sample - riser_n)
        _add_mono(riser_buf, riser_start, intro_gain * 1.15, intro_gain * 1.15)

    # --- 4. Synthesize Drop (beat_drop_sec .. total_duration): Chill-Trap / R&B Groove ---
    drop_gain = 0.92  # Energetic showcase level (~ -11 dBFS RMS)
    drop_dur = max(0.0, total_duration - beat_drop_sec)
    total_steps = int(math.ceil(drop_dur / sixteenth_sec)) + 1

    for step in range(total_steps):
        step_t = beat_drop_sec + step * sixteenth_sec
        if step_t >= total_duration:
            break
        s_idx = int(round(step_t * sample_rate))
        bar_idx = (step // 16) % len(chord_defs)
        step_in_bar = step % 16

        # Punchy Kick on beat 1 (0), syncopated 2.5 (6), and 3.5 (10)
        if step_in_bar in (0, 6, 10):
            k_vel = 1.0 if step_in_bar == 0 else (0.88 if step_in_bar == 10 else 0.82)
            _add_mono(kick_buf, s_idx, drop_gain * 0.72 * k_vel, drop_gain * 0.72 * k_vel)

        # Warm 808 bassline following chord roots
        if step_in_bar in (0, 6, 10):
            b_vel = 0.92 if step_in_bar == 0 else 0.76
            _add_mono(bass_bufs[bar_idx], s_idx, drop_gain * 0.62 * b_vel, drop_gain * 0.62 * b_vel)

        # Tight Snare / Clap on beats 2 & 4 (steps 4, 12)
        if step_in_bar in (4, 12):
            end_i = min(n_samples, s_idx + snare_n)
            cnt = end_i - s_idx
            g = drop_gain * 0.56
            for k in range(cnt):
                left[s_idx + k] += snare_l[k] * g
                right[s_idx + k] += snare_r[k] * g

        # Rolling Hi-Hat groove: crisp 8th notes + subtle 16th-note trap roll near bar end
        if step_in_bar % 2 == 0:
            is_open = (step_in_bar == 14 and bar_idx % 2 == 1)
            vel = 0.42 if step_in_bar % 4 == 0 else 0.28
            pan_l = 0.92 if (step_in_bar % 4 == 0) else 0.72
            pan_r = 0.72 if (step_in_bar % 4 == 0) else 0.92
            hb = hat_open if is_open else hat_closed
            _add_mono(hb, s_idx, drop_gain * vel * pan_l, drop_gain * vel * pan_r)
        elif step_in_bar in (13, 15) and (bar_idx % 2 == 0):
            _add_mono(hat_closed, s_idx, drop_gain * 0.22, drop_gain * 0.30)

        # Rhodes-like electric piano chord stabs on beat 1 (0) and syncopated 3.5 (10)
        if step_in_bar in (0, 10):
            r_vel = 0.70 if step_in_bar == 0 else 0.52
            rl = rhodes_bufs_l[bar_idx]
            rr = rhodes_bufs_r[bar_idx]
            end_i = min(n_samples, s_idx + rhodes_n)
            cnt = end_i - s_idx
            g = drop_gain * r_vel
            for k in range(cnt):
                left[s_idx + k] += rl[k] * g
                right[s_idx + k] += rr[k] * g

    # --- 5. Master soft limiting + smooth 0.6s outro fade-out + 16-bit PCM WAV export ---
    fade_out_samples = min(n_samples, int(round(0.60 * sample_rate)))
    fade_start = n_samples - fade_out_samples
    pcm = array("h", [0]) * (n_samples * 2)
    for i in range(n_samples):
        env = 1.0
        if i >= fade_start and fade_out_samples > 0:
            env = max(0.0, (n_samples - i) / fade_out_samples)
        vl = tanh(left[i] * 1.05) * env
        vr = tanh(right[i] * 1.05) * env
        pcm[i * 2] = max(-32767, min(32767, int(vl * 32767.0)))
        pcm[i * 2 + 1] = max(-32767, min(32767, int(vr * 32767.0)))

    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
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
    style: str = "standard",
    beat_drop_sec: float | None = None,
) -> Path:
    """Mix narration + BGM (or ambient/beat-drop bed) + optional SFX and 2-pass loudnorm to -14 LUFS."""
    video_cfg = config["video"]
    sample_rate = int(video_cfg.get("audio_sample_rate", 48000))
    bgm_db = float(video_cfg.get("bgm_volume_db", -22.0))
    opening_sfx_enabled = bool(video_cfg.get("opening_sfx_enabled", True))
    opening_sfx_db = float(video_cfg.get("opening_sfx_volume_db", OPENING_SFX_VOLUME_DB))
    target_i = float(video_cfg.get("target_lufs", -14.0))
    target_lra = float(video_cfg.get("target_lra", 11.0))
    target_tp = float(video_cfg.get("target_tp", -1.5))

    is_red_split = style == "red_split_beatdrop"
    is_gradient_hero = style == "gradient_hero_beatdrop"
    use_beatdrop_audio = is_red_split or is_gradient_hero or (beat_drop_sec is not None)
    mixed_raw = work_dir / "audio_mixed_raw.wav"

    opening_sfx_path: Path | None = None
    if opening_sfx_enabled:
        opening_sfx_path = generate_opening_hook_sfx_wav(
            work_dir / "opening_hook_sfx.wav",
            duration=OPENING_SFX_DURATION_SEC,
            sample_rate=sample_rate,
        )

    sfx_input_args = ["-i", str(opening_sfx_path)] if opening_sfx_path is not None else []
    if opening_sfx_path is not None:
        sfx_filter = (
            f"[2:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={opening_sfx_db:.1f}dB[sfx];"
        )
        amix_stage = (
            f"[narr][bgm][sfx]amix=inputs=3:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.95[mix]"
        )
    else:
        sfx_filter = ""
        amix_stage = (
            f"[narr][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.95[mix]"
        )

    if use_beatdrop_audio:
        drop_t = float(beat_drop_sec) if beat_drop_sec is not None else min(6.0, total_duration * 0.45)
        if bgm_source is None:
            bgm_path = generate_beatdrop_bgm_wav(
                work_dir / "beatdrop_bgm.wav",
                total_duration=total_duration,
                beat_drop_sec=drop_t,
                sample_rate=sample_rate,
            )
            bgm_input_args = ["-i", str(bgm_path)]
            # Built-in beatdrop_bgm already carries -18dB intro, -11dB drop, and 0.6s outro fade
            filter_complex = (
                f"[0:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo[narr];"
                f"[1:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS[bgm];"
                f"{sfx_filter}"
                f"{amix_stage}"
            )
        else:
            bgm_input_args = ["-stream_loop", "-1", "-i", str(bgm_source)]
            fade_out_start = max(0.0, total_duration - 0.6)
            # Duck custom BGM to ~ -18dB during Scene 1 voiceover, then boost to ~ -11dB on beat drop
            filter_complex = (
                f"[0:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo[narr];"
                f"[1:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:st=0:d=0.4,afade=t=out:st={fade_out_start:.3f}:d=0.6,"
                f"volume='if(lt(t,{drop_t:.3f}),0.126,0.282)':eval=frame[bgm];"
                f"{sfx_filter}"
                f"{amix_stage}"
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
            *sfx_input_args,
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
        _run_subprocess(cmd_mix, "mix narration and beat-drop BGM")
    else:
        if bgm_source is None:
            bgm_path = _generate_ambient_bgm_wav(work_dir / "ambient_bgm.wav", total_duration, sample_rate)
            bgm_input_args = ["-i", str(bgm_path)]
        else:
            bgm_input_args = ["-stream_loop", "-1", "-i", str(bgm_source)]

        fade_out_start = max(0.0, total_duration - 1.0)
        filter_complex = (
            f"[0:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo[narr];"
            f"[1:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.3f}:d=1.0,"
            f"volume={bgm_db:.1f}dB[bgm];"
            f"{sfx_filter}"
            f"{amix_stage}"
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
            *sfx_input_args,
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
        _run_subprocess(cmd_mix, "mix narration, BGM, and opening hook SFX")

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
    min_dur = float(video_cfg.get("min_duration_sec", 12.0))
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

    checks["duration_12_to_60s"] = (min_dur <= duration <= max_dur)
    if not checks["duration_12_to_60s"]:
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

    style, style_opts = resolve_style_options(job)
    is_red_split = style == "red_split_beatdrop"
    is_gradient_hero = style == "gradient_hero_beatdrop"
    is_beatdrop_preset = is_red_split or is_gradient_hero

    # Validate scene images exist before spending TTS/render time
    scenes = job.get("scenes") or []
    resolved_images: list[Path | None] = []
    for idx, scene in enumerate(scenes):
        if is_red_split and idx == 0 and isinstance(scene.get("split_images"), (list, tuple)) and len(scene["split_images"]) >= 2:
            for side_idx, side_ref in enumerate(scene["split_images"][:2]):
                side_path = _resolve_scene_image_path(side_ref, jdir)
                if not side_path.exists():
                    raise FileNotFoundError(f"Scene 1 split_images[{side_idx}] not found: {side_path}")
            resolved_images.append(None)
            continue

        img_ref = scene.get("image") or scene.get("image_path")
        if not img_ref:
            raise ValueError(f"Scene {idx + 1} missing 'image' (or 'image_path') field.")
        img_path = _resolve_scene_image_path(img_ref, jdir)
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
    beat_drop_sec = timeline.get("beat_drop_sec")

    # 3. Mix audio (Narration + BGM/Ambient/Beat-drop) & normalize to -14 LUFS
    bgm_source = _find_bgm_file(job, jdir, cfg)
    master_audio_wav = _mix_and_normalize_audio(
        narration_wav=narration_wav,
        bgm_source=bgm_source,
        work_dir=work_dir,
        total_duration=total_duration,
        config=cfg,
        style=style,
        beat_drop_sec=beat_drop_sec,
    )

    # 4. Prepare high-res canvases & render per-scene smooth motion clips
    width = int(video_cfg.get("width", 1080))
    height = int(video_cfg.get("height", 1920))
    fps = int(video_cfg.get("fps", 30))
    is_beatdrop_mode = is_beatdrop_preset or (beat_drop_sec is not None)
    trans_dur = 0.18 if is_beatdrop_mode else float(video_cfg.get("transition_duration", 0.25))
    hook_text = str(job.get("hook_banner", "")).strip()

    clips_dir = work_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    scene_clips: list[Path] = []
    n_scenes = len(timeline_scenes)

    for idx, (sc_info, raw_scene, img_path) in enumerate(zip(timeline_scenes, scenes, resolved_images)):
        # Add transition overlap duration to every clip except the final clip
        clip_dur = float(sc_info["duration"]) + (trans_dur if idx < n_scenes - 1 else 0.0)
        clip_mp4 = clips_dir / f"scene_{idx + 1:02d}_motion.mp4"

        if is_red_split and idx == 0:
            split_ratio = float(style_opts["split_ratio"])
            top_h = int(round(height * split_ratio))
            top_h -= top_h % 2
            top_canvas_h = int(round(1620 * top_h / width))
            top_canvas_h -= top_canvas_h % 2

            top_canvas_png = clips_dir / "scene_01_red_split_top.png"
            _prepare_red_split_top_canvas(
                raw_scene,
                job_dir=jdir,
                dst_png=top_canvas_png,
                canvas_w=1620,
                canvas_h=top_canvas_h,
            )
            panel_overlay_png = work_dir / "red_split_panel.png"
            create_red_split_panel_overlay(
                hook_text=hook_text or str(job.get("product_name", "")),
                output_png=panel_overlay_png,
                style_options=style_opts,
                config=cfg,
            )
            _render_red_split_scene1_clip(
                top_canvas_png=top_canvas_png,
                panel_overlay_png=panel_overlay_png,
                output_mp4=clip_mp4,
                duration=clip_dur,
                top_h=top_h,
                width=width,
                height=height,
                fps=fps,
            )
        elif is_gradient_hero and idx == 0:
            assert img_path is not None
            canvas_png = clips_dir / "scene_01_canvas.png"
            _prepare_scene_canvas(img_path, canvas_png, canvas_w=1620, canvas_h=2880)

            gradient_overlay_png = work_dir / "gradient_hero_overlay.png"
            create_gradient_hero_overlay(
                hook_text=hook_text or str(job.get("product_name", "")),
                output_png=gradient_overlay_png,
                style_options=style_opts,
                config=cfg,
            )
            _render_motion_scene_clip(
                canvas_png=canvas_png,
                output_mp4=clip_mp4,
                duration=clip_dur,
                motion_index=0,
                width=width,
                height=height,
                fps=fps,
                overlay_png=gradient_overlay_png,
                opening_punch=True,
            )
        else:
            assert img_path is not None
            canvas_png = clips_dir / f"scene_{idx + 1:02d}_canvas.png"
            _prepare_scene_canvas(img_path, canvas_png, canvas_w=1620, canvas_h=2880)

            label_overlay: Path | None = None
            label_text = str(raw_scene.get("label", "")).strip()
            if label_text:
                label_overlay = clips_dir / f"scene_{idx + 1:02d}_label.png"
                create_variant_label_overlay(label_text, label_overlay, config=cfg)

            motion_idx = (idx - 1) if is_beatdrop_preset else idx
            _render_motion_scene_clip(
                canvas_png=canvas_png,
                output_mp4=clip_mp4,
                duration=clip_dur,
                motion_index=motion_idx,
                width=width,
                height=height,
                fps=fps,
                overlay_png=label_overlay,
                opening_punch=(not is_beatdrop_preset and idx == 0),
            )
        scene_clips.append(clip_mp4)

    # 5. Create Pillow overlays (Hook Banner for standard + Bottom-Left CTA Yellow Cart Pointer) & Cover
    hook_png = work_dir / "hook_overlay.png"
    if not is_beatdrop_preset:
        create_hook_banner_overlay(hook_text, hook_png, config=cfg)

    cta_scenes = [sc for sc in timeline_scenes if sc.get("cta_arrow")]
    cta_text = ""
    for sc in cta_scenes:
        if sc.get("cta_text"):
            cta_text = str(sc["cta_text"]).strip()
            break
    if not cta_text:
        default_cta = "Bấm giỏ hàng góc trái chọn màu" if is_beatdrop_preset else "BẤM GIỎ HÀNG GÓC TRÁI"
        cta_text = str(job.get("cta_text", default_cta)).strip()
    cta_png = work_dir / "cta_overlay.png"
    if is_red_split:
        create_cta_cart_overlay(cta_text, cta_png, config=cfg, pill_x=64, pill_y=1390)
    else:
        create_cta_cart_overlay(cta_text, cta_png, config=cfg)

    cover_png = jdir / "cover.png"
    if is_red_split:
        create_red_split_cover_thumbnail(
            scene=scenes[0],
            job_dir=jdir,
            hook_text=hook_text or str(job.get("product_name", "")),
            output_png=cover_png,
            style_options=style_opts,
            config=cfg,
        )
    elif is_gradient_hero:
        assert resolved_images[0] is not None
        create_gradient_hero_cover_thumbnail(
            scene1_image_path=resolved_images[0],
            hook_text=hook_text or str(job.get("product_name", "")),
            output_png=cover_png,
            style_options=style_opts,
            config=cfg,
        )
    else:
        assert resolved_images[0] is not None
        create_cover_thumbnail(
            scene1_image_path=resolved_images[0],
            hook_text=hook_text or str(job.get("product_name", "")),
            product_name=str(job.get("product_name", "")),
            output_png=cover_png,
            config=cfg,
        )

    # 6. Composite xfade chain + Hook Banner (standard only) + CTA Bounce Badge + Safe Zone ASS Subtitles
    final_mp4 = jdir / "final.mp4"
    input_args: list[str] = []
    for clip in scene_clips:
        input_args.extend(["-i", str(clip.resolve())])

    next_idx = len(scene_clips)
    hook_idx: int | None = None
    if not is_beatdrop_preset:
        hook_idx = next_idx
        input_args.extend(["-loop", "1", "-t", f"{total_duration:.3f}", "-i", str(hook_png.resolve())])
        next_idx += 1

    cta_idx = next_idx
    input_args.extend(["-loop", "1", "-t", f"{total_duration:.3f}", "-i", str(cta_png.resolve())])
    next_idx += 1

    audio_idx = next_idx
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

    # Overlay 5-second Hook Banner during Scene 1 (standard style only; beatdrop presets render it in Scene 1)
    hook_end = min(float(video_cfg.get("hook_duration", 5.0)), float(timeline_scenes[0]["end"]))
    if not is_beatdrop_preset and hook_idx is not None and hook_text and hook_end > 0.2:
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

    # Burn UTF-8 ASS subtitles when cues are present (run with cwd=work_dir so Windows path escaping is clean)
    has_subtitles = int(timeline.get("cue_count", 0)) > 0
    if not has_subtitles:
        filter_parts.append(f"[{current_v}]format=yuv420p[vout]")
    else:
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
