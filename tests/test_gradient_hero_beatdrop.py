"""Unit and end-to-end tests for Style 3 (`gradient_hero_beatdrop`) and male voice defaults."""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from src.config import SUPPORTED_STYLES, load_config, write_json_atomic
from src.policy_guard import check_job_policy, count_words
from src.render_tiktok import (
    DEFAULT_GRADIENT_HERO_OPTIONS,
    build_tiktok_video,
    create_gradient_hero_cover_thumbnail,
    create_gradient_hero_overlay,
    resolve_style_options,
)
from src.tts_subtitles import probe_audio_duration, synthesize_job_narration


def _make_gradient_hero_job(
    gradient_color: str = "#0B47B8",
    kicker_text: str = "#phoidotet",
) -> dict:
    return {
        "job_id": "test_gradient_hero_01",
        "style": "gradient_hero_beatdrop",
        "hook_max_duration_sec": 3.2,
        "style_options": {
            "gradient_color": gradient_color,
            "kicker_text": kicker_text,
        },
        "product_name": "Áo Khoác Zip Form Boxy",
        "category": "fashion",
        "hook_banner": "Phối đồ Tết chuẩn gu,\nÁo khoác zip đứng form\nMặc lên là nổi bật!",
        "cta_text": "Bấm giỏ hàng góc trái chọn màu",
        "caption": "Áo khoác zip form boxy dày dặn cực sang, đủ bốn phối màu hot cho mùa Tết.",
        "hashtags": ["#phoidotet", "#aokhoacnam", "#thoitrangnam", "#tiktokshop"],
        "cart_url": "https://shop.tiktok.com/view/product/1729777777777",
        "scenes": [
            {
                "id": "scene_01",
                "image": "scenes/s1_hero.png",
                # 12 words — crisp 3-second hook!
                "narration": "Phối đồ Tết sao cho nổi bật? Xem ngay bốn phối màu!",
            },
            {
                "id": "scene_02",
                "image": "scenes/s2.png",
                "narration": "",
                "duration_sec": 2.4,
                "label": "Trắng Kem Cổ Nâu",
            },
            {
                "id": "scene_03",
                "image": "scenes/s3.png",
                "narration": "",
                "duration_sec": 2.4,
                "label": "Be Sáng Thanh Lịch",
            },
            {
                "id": "scene_04",
                "image": "scenes/s4.png",
                "narration": "",
                "duration_sec": 2.4,
                "label": "Nâu Đất Vintage",
            },
            {
                "id": "scene_05",
                "image": "scenes/s5.png",
                "narration": "",
                "duration_sec": 2.5,
                "label": "Đen Tuyền Cổ Nâu",
                "cta_arrow": True,
            },
        ],
    }


def _write_solid_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (540, 960)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "PNG")
    return path


def _write_patterned_hero_png(path: Path, bg: tuple[int, int, int] = (205, 220, 235)) -> Path:
    """Create a 1080x1920 hero lookbook placeholder with high-contrast upper shapes for motion checks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (1080, 1920), bg)
    draw = ImageDraw.Draw(img)
    for step in range(90, 420, 110):
        draw.rectangle([step, step, 1080 - step, 780 - step // 2], outline=(40, 60, 95), width=14)
    img.save(path, "PNG")
    return path


def _write_sine_mp3(path: Path, duration_sec: float = 2.6, freq_hz: float = 300.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={freq_hz}:duration={duration_sec:.2f}",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return path


def _extract_frame_at_time(video_path: Path, t_sec: float, out_png: Path) -> Image.Image:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{t_sec:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            str(out_png),
        ],
        check=True,
    )
    return Image.open(out_png).convert("RGB")


# --- 1. Config & Style Options Tests ---


def test_config_and_style_options_defaults_for_gradient_hero() -> None:
    cfg = load_config()
    assert "gradient_hero_beatdrop" in SUPPORTED_STYLES
    assert cfg["tts"]["default_voice"] == "vi-VN-NamMinhNeural"
    assert cfg["tts"]["voice_rate"] == "+24%"
    assert cfg["tts"]["voice_pitch"] == "+3Hz"

    style, opts = resolve_style_options({"style": "gradient_hero_beatdrop"})
    assert style == "gradient_hero_beatdrop"
    assert opts["gradient_color"] == DEFAULT_GRADIENT_HERO_OPTIONS["gradient_color"] == "#0B47B8"
    assert opts["kicker_text"] == ""
    assert opts["hide_subtitles_in_scene1"] is True

    style2, opts2 = resolve_style_options(
        {
            "style": "gradient_hero_beatdrop",
            "style_options": {"gradient_color": "#E04F00", "kicker_text": "#phoidotet"},
        }
    )
    assert style2 == "gradient_hero_beatdrop"
    assert opts2["gradient_color"] == "#E04F00"
    assert opts2["kicker_text"] == "#phoidotet"


# --- 2. Policy Guard Tests ---


def test_gradient_hero_policy_pass_with_3s_hook_and_silent_scenes() -> None:
    job = _make_gradient_hero_job()
    assert count_words(job["scenes"][0]["narration"]) == 12
    report = check_job_policy(job)

    assert report["status"] == "PASS", f"Unexpected errors: {report['errors']}"
    assert report["style"] == "gradient_hero_beatdrop"
    assert report["summary"]["error_count"] == 0
    assert report["summary"]["warning_count"] == 0, f"Unexpected warnings: {report['warnings']}"
    assert report["metrics"]["music_showcase_mode"] is True

    # Silent Scenes 2..N without explicit duration_sec also allowed (default 2.2s)
    job_no_dur = copy.deepcopy(job)
    for sc in job_no_dur["scenes"][1:]:
        sc.pop("duration_sec", None)
    rep2 = check_job_policy(job_no_dur)
    assert rep2["status"] == "PASS"
    assert rep2["metrics"]["music_showcase_mode"] is True


def test_gradient_hero_policy_blocks_weak_opener_empty_scene1_and_bad_kicker() -> None:
    j_empty = _make_gradient_hero_job()
    j_empty["scenes"][0]["narration"] = ""
    r_empty = check_job_policy(j_empty)
    assert r_empty["status"] == "FAIL"
    assert any(e["code"] == "EMPTY_NARRATION" for e in r_empty["errors"])

    j_weak = _make_gradient_hero_job()
    j_weak["scenes"][0]["narration"] = "Xin chào mọi người, xem ngay mẫu áo khoác Tết cực đẹp!"
    r_weak = check_job_policy(j_weak)
    assert r_weak["status"] == "FAIL"
    assert any(e["code"] == "WEAK_HOOK_OPENER" for e in r_weak["errors"])

    j_kicker = _make_gradient_hero_job(kicker_text="Mua trên Shopee")
    r_kicker = check_job_policy(j_kicker)
    assert r_kicker["status"] == "FAIL"
    assert any(
        e["code"] == "RIVAL_PLATFORM" and e["field"] == "style_options.kicker_text"
        for e in r_kicker["errors"]
    )

    j_short = _make_gradient_hero_job()
    j_short["scenes"][0]["narration"] = "Áo khoác cực đẹp nhé!"
    r_short = check_job_policy(j_short)
    assert r_short["status"] == "FAIL"
    assert any(e["code"] == "TOTAL_WORDS_TOO_SHORT" for e in r_short["errors"])


# --- 3. Timeline, Hook Clamping & Scene 1 Subtitle Suppression Tests ---


def test_gradient_hero_timeline_hides_scene1_subs_clamps_hook_and_sets_beatdrop(tmp_path: Path) -> None:
    job = _make_gradient_hero_job()
    # Omit duration_sec on Scene 3 to verify 2.2s default fallback works
    del job["scenes"][2]["duration_sec"]
    work_dir = tmp_path / "work"

    captured_kwargs: list[dict] = []

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        captured_kwargs.append(kwargs)
        mp3 = _write_sine_mp3(Path(output_mp3), duration_sec=3.6)
        return {
            "audio_path": str(mp3),
            "duration": probe_audio_duration(mp3),
            "boundaries": [{"type": "SentenceBoundary", "offset": 0.0, "duration": 3.5, "text": text}],
            "text": text,
            "tts_engine": "edge-tts",
            "voice": kwargs.get("voice", "vi-VN-NamMinhNeural"),
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts) as mock_tts:
        tl = synthesize_job_narration(job, work_dir=work_dir)

    assert mock_tts.call_count == 1
    assert captured_kwargs[0]["voice"] == "vi-VN-NamMinhNeural"
    assert captured_kwargs[0]["rate"] == "+24%"
    assert captured_kwargs[0]["pitch"] == "+3Hz"

    assert tl["style"] == "gradient_hero_beatdrop"
    assert tl["voice"] == "vi-VN-NamMinhNeural"
    assert tl["pitch"] == "+3Hz"
    assert tl["beat_drop_sec"] == tl["scenes"][0]["end"]
    assert tl["beat_drop_sec"] <= 3.2
    assert tl["scenes"][0]["hook_clamped"] is True
    assert tl["scenes"][2]["duration"] == pytest.approx(2.2, abs=0.04)

    # Redundant Scene 1 ASS subtitles hidden by default -> 0 dialogue cues
    assert tl["cue_count"] == 0
    ass_text = Path(tl["subtitles_ass"]).read_text(encoding="utf-8-sig")
    assert "Dialogue:" not in ass_text


# --- 4. Gradient Poster Overlay & Cover Visual Tests ---


@pytest.mark.parametrize(
    ("hex_color", "expected_rgb"),
    [
        ("#0B47B8", (11, 71, 184)),
        ("#E04F00", (224, 79, 0)),
        ("#A80B1A", (168, 11, 26)),
    ],
)
def test_gradient_hero_overlay_alpha_ramp_typography_and_safe_zones(
    tmp_path: Path,
    hex_color: str,
    expected_rgb: tuple[int, int, int],
) -> None:
    out_png = tmp_path / f"grad_{hex_color.lstrip('#')}.png"
    create_gradient_hero_overlay(
        hook_text="Phối đồ Tết chuẩn gu,\nÁo khoác zip đứng form\nMặc lên là nổi bật!",
        output_png=out_png,
        style_options={"gradient_color": hex_color, "kicker_text": "#phoidotet"},
    )

    with Image.open(out_png) as img:
        assert img.size == (1080, 1920)
        assert img.mode == "RGBA"

        # 1. Transparent from y=0..820 so top hero model stays crystal-clear
        assert img.getpixel((540, 100))[3] == 0
        assert img.getpixel((540, 820))[3] == 0

        # 2. Smooth monotonic alpha ramp from 0 at y=820 to 240 at y=1300
        # Sample x=1000 (right clear margin) where no text sits
        a_860 = img.getpixel((1000, 860))[3]
        a_1060 = img.getpixel((1000, 1060))[3]
        a_1260 = img.getpixel((1000, 1260))[3]
        a_1299 = img.getpixel((1000, 1299))[3]
        assert 0 < a_860 < a_1060 < a_1260 <= a_1299 <= 240
        assert 100 <= a_1060 <= 140

        # 3. Solid alpha=255 in gradient_color from y=1300..1920
        assert img.getpixel((1000, 1300)) == (*expected_rgb, 255)
        assert img.getpixel((540, 1650)) == (*expected_rgb, 255)
        assert img.getpixel((540, 1919)) == (*expected_rgb, 255)

        # 4. Gold/yellow kicker_text present around x=68..320, y=1040..1085
        gold_px = sum(
            1
            for y in range(1038, 1090, 2)
            for x in range(66, 360, 3)
            if (px := img.getpixel((x, y)))[3] == 255 and px[0] > 220 and px[1] > 180 and px[2] < 90
        )
        assert gold_px >= 60, f"Expected gold kicker_text at (68, 1040), got {gold_px} sampled gold px"

        # 5. Bold ALL-CAPS crisp white hook text rendered in x=68..888, y=1110..1410
        white_text_px = sum(
            1
            for y in range(1110, 1412, 4)
            for x in range(68, 888, 4)
            if img.getpixel((x, y)) == (255, 255, 255, 255)
        )
        assert white_text_px >= 180, f"Expected bold white ALL-CAPS hook text, got {white_text_px} sampled px"

        # 6. Completely clear of TikTok right-side buttons (x >= 910) AND bottom safe zone (y >= 1460)
        right_white = sum(
            1
            for y in range(1030, 1460, 4)
            for x in range(910, 1080, 4)
            if img.getpixel((x, y))[:3] == (255, 255, 255)
        )
        assert right_white == 0, f"Hook text bled into right-side TikTok UI margin: {right_white} px"

        bottom_non_grad = sum(
            1
            for y in range(1460, 1920, 8)
            for x in range(0, 1080, 12)
            if img.getpixel((x, y)) != (*expected_rgb, 255)
        )
        assert bottom_non_grad == 0, f"Bottom y>=1460 safe zone must be clean solid gradient, found {bottom_non_grad} dirty px"


def test_gradient_hero_cover_thumbnail_renders_vibrant_poster(tmp_path: Path) -> None:
    hero_png = _write_solid_png(tmp_path / "hero.png", (180, 210, 235), size=(1080, 1920))
    cover_png = tmp_path / "cover.png"

    create_gradient_hero_cover_thumbnail(
        scene1_image_path=hero_png,
        hook_text="PHỐI ĐỒ TẾT CHUẨN GU\nHACK DÁNG CỰC ĐỈNH",
        output_png=cover_png,
        style_options={"gradient_color": "#0B47B8", "kicker_text": "#phoidotet"},
    )

    with Image.open(cover_png) as cov:
        assert cov.size == (1080, 1920)
        assert cov.mode == "RGB"
        # Top hero region preserved cleanly
        assert cov.getpixel((540, 300)) == (180, 210, 235)
        # Bottom region solid Royal Blue #0B47B8
        assert cov.getpixel((540, 1720)) == (11, 71, 184)
        # Crisp white ALL-CAPS text visible inside y=1110..1410
        white_px = sum(
            1
            for y in range(1110, 1410, 4)
            for x in range(68, 888, 4)
            if cov.getpixel((x, y)) == (255, 255, 255)
        )
        assert white_px >= 120


# --- 5. End-to-End FFmpeg Render + Visual & Audio QC Test ---


def test_gradient_hero_beatdrop_end_to_end_render_and_qc(tmp_path: Path) -> None:
    job_dir = tmp_path / "gradient_hero_job"
    scenes_dir = job_dir / "scenes"
    _write_patterned_hero_png(scenes_dir / "s1_hero.png", bg=(205, 220, 235))
    _write_solid_png(scenes_dir / "s2.png", (215, 225, 235))
    _write_solid_png(scenes_dir / "s3.png", (195, 210, 225))
    _write_solid_png(scenes_dir / "s4.png", (185, 195, 210))
    _write_solid_png(scenes_dir / "s5.png", (140, 150, 170))

    job = _make_gradient_hero_job(gradient_color="#E04F00", kicker_text="#phoidotet")
    job_json = job_dir / "job.json"
    write_json_atomic(job_json, job)

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3 = _write_sine_mp3(Path(output_mp3), duration_sec=3.5)
        return {
            "audio_path": str(mp3),
            "duration": probe_audio_duration(mp3),
            "boundaries": [{"type": "SentenceBoundary", "offset": 0.0, "duration": 3.4, "text": text}],
            "text": text,
            "tts_engine": "edge-tts",
            "voice": kwargs.get("voice", "vi-VN-NamMinhNeural"),
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts):
        result = build_tiktok_video(job_json)

    assert result["status"] == "PASS", f"QC errors: {result.get('qc_report', {}).get('errors')}"
    assert result["policy_report"]["status"] == "PASS"
    assert result["policy_report"]["summary"]["warning_count"] == 0

    tl = result["timeline"]
    assert tl["style"] == "gradient_hero_beatdrop"
    assert tl["voice"] == "vi-VN-NamMinhNeural"
    assert tl["beat_drop_sec"] is not None
    assert tl["beat_drop_sec"] <= 3.2
    assert tl["cue_count"] == 0

    work_dir = job_dir / "work"
    assert (work_dir / "gradient_hero_overlay.png").exists()
    assert not (work_dir / "hook_overlay.png").exists()
    assert (work_dir / "beatdrop_bgm.wav").exists()
    assert (work_dir / "opening_hook_sfx.wav").exists()
    for sc_num in (2, 3, 4, 5):
        assert (work_dir / "clips" / f"scene_{sc_num:02d}_label.png").exists()

    qc = result["qc_report"]
    assert qc["status"] == "PASS"
    assert qc["checks"]["policy_pass"] is True
    assert qc["checks"]["resolution_1080x1920"] is True
    assert qc["checks"]["fps_approx_30"] is True
    assert qc["checks"]["video_codec_h264"] is True
    assert qc["checks"]["pix_fmt_yuv420p"] is True
    assert qc["checks"]["audio_codec_aac"] is True
    assert qc["checks"]["audio_sample_rate_48k"] is True
    assert qc["checks"]["audio_non_silent"] is True
    assert qc["checks"]["duration_12_to_60s"] is True
    assert qc["checks"]["cover_1080x1920"] is True
    assert 12.0 <= qc["metrics"]["duration_sec"] <= 15.0

    final_mp4 = Path(result["video_path"])
    assert final_mp4.exists()
    assert Path(result["cover_path"]).exists()

    # Visual frame verification on rendered MP4:
    # 1. Scene 1 opening punch-in motion between t=0.0s and t=0.47s in top hero area
    f0 = _extract_frame_at_time(final_mp4, 0.0, tmp_path / "f_00.png")
    f_punch = _extract_frame_at_time(final_mp4, 0.47, tmp_path / "f_047.png")
    top_b0 = f0.crop((0, 0, 1080, 780)).tobytes()
    top_bp = f_punch.crop((0, 0, 1080, 780)).tobytes()
    changed_bytes = sum(1 for a, b in zip(top_b0, top_bp) if abs(a - b) > 12)
    assert changed_bytes > 20_000, f"Expected opening punch-in motion in Scene 1 top hero, got {changed_bytes} changed bytes"

    # 2. Scene 1 mid-frame (~1.2s): Burnt Orange (#E04F00) bottom solid gradient + crisp white ALL-CAPS hook
    f_s1 = _extract_frame_at_time(final_mp4, 1.2, tmp_path / "f_s1.png")
    r_bot, g_bot, b_bot = f_s1.getpixel((540, 1700))
    assert r_bot > 195 and 55 <= g_bot <= 105 and b_bot < 35, (
        f"Expected Burnt Orange bottom gradient at (540, 1700), got RGB={(r_bot, g_bot, b_bot)}"
    )
    white_hook_px = sum(
        1
        for y in range(1110, 1410, 4)
        for x in range(68, 888, 4)
        if (px := f_s1.getpixel((x, y)))[0] > 235 and px[1] > 235 and px[2] > 235
    )
    assert white_hook_px >= 140, f"Expected bold white hook text in Scene 1 frame, got {white_hook_px} px"

    # 3. Scene 2 frame (after beat drop): translucent dark variant label pill at (60, 250) + NO orange gradient at bottom
    drop_t = float(tl["beat_drop_sec"])
    f_s2 = _extract_frame_at_time(final_mp4, drop_t + 1.0, tmp_path / "f_s2.png")
    dark_pill_px = sum(
        1
        for y in range(256, 306, 4)
        for x in range(66, 260, 4)
        if sum(f_s2.getpixel((x, y))) / 3.0 < 100
    )
    assert dark_pill_px >= 120, f"Expected translucent dark variant label pill on Scene 2, got {dark_pill_px} px"
    # Bottom of Scene 2 should be clean pastel blue-grey lookbook bg (not orange gradient)
    r2, g2, b2 = f_s2.getpixel((540, 1700))
    assert b2 > 200 and r2 > 190, f"Expected clean Scene 2 bottom bg without gradient, got RGB={(r2, g2, b2)}"

    # 4. Scene 5 frame (CTA scene): yellow-gold bottom-left CTA cart pointer visible
    f_s5 = _extract_frame_at_time(final_mp4, tl["total_duration"] - 1.0, tmp_path / "f_s5.png")
    yellow_px = sum(
        1
        for y in range(1335, 1410, 4)
        for x in range(80, 480, 6)
        if (px := f_s5.getpixel((x, y)))[0] > 210 and px[1] > 170 and px[2] < 85
    )
    assert yellow_px >= 150, f"Expected yellow-gold CTA pill in Scene 5, got {yellow_px} sampled yellow px"
