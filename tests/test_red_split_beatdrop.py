"""Unit and integration tests for the `red_split_beatdrop` TikTok style preset."""

from __future__ import annotations

import copy
import math
import struct
import subprocess
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from src.policy_guard import check_job_policy, count_words
from src.render_tiktok import (
    _prepare_red_split_top_canvas,
    build_tiktok_video,
    create_cta_cart_overlay,
    create_red_split_cover_thumbnail,
    create_red_split_panel_overlay,
    create_variant_label_overlay,
    generate_beatdrop_bgm_wav,
    resolve_style_options,
)
from src.tts_subtitles import probe_audio_duration, synthesize_job_narration


def _make_red_split_job() -> dict:
    return {
        "job_id": "test_red_split_01",
        "style": "red_split_beatdrop",
        "style_options": {
            "accent_color": "#A80B1A",
            "split_ratio": 0.60,
            "divider_height_px": 10,
            "hide_subtitles_in_red_split": True,
        },
        "product_name": "Quần Jeans Ống Suông Wash Xanh",
        "category": "fashion",
        "hook_banner": "Tìm Được Chiếc Quần Ưng Ý Đã Khó,\nMặc Lên Hợp Dáng Lại Càng Khó Hơn",
        "cta_text": "Bấm giỏ hàng góc trái chọn màu",
        "caption": "Quần jeans ống suông tôn dáng cực đỉnh, đủ màu wash cực đẹp cho mùa Tết.",
        "hashtags": ["#quanjeans", "#thoitrangnam", "#lookbook", "#tiktokshop"],
        "cart_url": "https://shop.tiktok.com/view/product/1729999999999",
        "scenes": [
            {
                "id": "scene_01",
                "split_images": ["scenes/s1_left.png", "scenes/s1_right.png"],
                "narration": (
                    "Tìm được chiếc quần ưng ý đã khó, mặc lên hợp dáng lại càng khó hơn. "
                    "Mẫu quần jeans ống suông chất denim dày dặn này hack chân cực đỉnh, "
                    "cùng xem ngay bốn phối màu đang hot nhất nhé!"
                ),
            },
            {
                "id": "scene_02",
                "image": "scenes/s2.png",
                "narration": "",
                "duration_sec": 2.2,
                "label": "Wash Xanh Sky",
            },
            {
                "id": "scene_03",
                "image": "scenes/s3.png",
                "narration": "",
                "duration_sec": 2.2,
                "label": "Xám Khói Vintage",
            },
            {
                "id": "scene_04",
                "image": "scenes/s4.png",
                "narration": "",
                "duration_sec": 2.2,
                "label": "Đen Tuyền Basic",
            },
            {
                "id": "scene_05",
                "image": "scenes/s5.png",
                "narration": "",
                "duration_sec": 2.4,
                "label": "Xanh Retro Cổ Điển",
                "cta_arrow": True,
            },
        ],
    }


def _write_solid_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (540, 960)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "PNG")
    return path


def _write_sine_mp3(path: Path, duration_sec: float = 5.0, freq_hz: float = 320.0) -> Path:
    """Create a real playable speech-like MP3 via FFmpeg without network calls."""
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


# --- 1. Policy Guard Tests ---


def test_red_split_policy_allows_long_scene1_up_to_50_words_and_silent_lookbook_cuts() -> None:
    job = _make_red_split_job()
    wc = count_words(job["scenes"][0]["narration"])
    assert 33 <= wc <= 50, f"Expected 33..50 words in test Scene 1, got {wc}"

    report = check_job_policy(job)
    assert report["status"] == "PASS"
    assert report["style"] == "red_split_beatdrop"
    assert report["metrics"]["hook_word_limit"] == 50
    assert report["summary"]["error_count"] == 0


def test_red_split_policy_rejects_scene1_over_50_words_and_empty_scene1() -> None:
    job = _make_red_split_job()
    job["scenes"][0]["narration"] = " ".join(["quần"] * 52)
    report = check_job_policy(job)
    assert report["status"] == "FAIL"
    assert any(e["code"] == "HOOK_TOO_LONG" for e in report["errors"])

    job_empty_s1 = _make_red_split_job()
    job_empty_s1["scenes"][0]["narration"] = ""
    report2 = check_job_policy(job_empty_s1)
    assert report2["status"] == "FAIL"
    assert any(e["code"] == "EMPTY_NARRATION" for e in report2["errors"])


def test_red_split_policy_keeps_strict_banned_rival_phone_url_cart_checks() -> None:
    # Banned rival platform in label pill
    j1 = _make_red_split_job()
    j1["scenes"][1]["label"] = "Mua trên Shopee"
    r1 = check_job_policy(j1)
    assert r1["status"] == "FAIL"
    assert any(e["code"] == "RIVAL_PLATFORM" for e in r1["errors"])

    # Phone number in caption
    j2 = _make_red_split_job()
    j2["caption"] = "Liên hệ 0987.654.321 đặt nhanh"
    r2 = check_job_policy(j2)
    assert r2["status"] == "FAIL"
    assert any(e["code"] == "PHONE_NUMBER" for e in r2["errors"])

    # Invalid cart_url
    j3 = _make_red_split_job()
    j3["cart_url"] = "https://lazada.vn/products/123"
    r3 = check_job_policy(j3)
    assert r3["status"] == "FAIL"
    assert any(e["code"] == "INVALID_CART_URL" for e in r3["errors"])

    # Counterfeit word in Scene 1
    j4 = _make_red_split_job()
    j4["scenes"][0]["narration"] = "Mẫu quần hàng fake loại 1 nhưng mặc cực kỳ đẹp và hack dáng."
    r4 = check_job_policy(j4)
    assert r4["status"] == "FAIL"
    assert any(e["code"] == "COUNTERFEIT_CLAIM" for e in r4["errors"])


# --- 2. Timeline & Empty-Narration Beat-Drop Tests ---


def test_empty_narration_beatdrop_timeline_generation(tmp_path: Path) -> None:
    job = _make_red_split_job()
    work_dir = tmp_path / "work"

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3_path = _write_sine_mp3(Path(output_mp3), duration_sec=5.0)
        return {
            "audio_path": str(mp3_path),
            "duration": probe_audio_duration(mp3_path),
            "boundaries": [],
            "text": text,
            "tts_engine": "edge-tts",
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts) as mock_tts:
        tl = synthesize_job_narration(job, work_dir=work_dir)

    # TTS should only be called once (for Scene 1); Scenes 2..5 are clean silence cuts
    assert mock_tts.call_count == 1
    assert tl["style"] == "red_split_beatdrop"
    assert tl["tts_engine"] == "edge-tts"
    assert tl["scene_count"] == 5
    assert tl["beat_drop_sec"] == tl["scenes"][0]["end"]
    assert tl["scenes"][0]["end"] >= 5.3

    # Scenes 2..5 have exact duration_sec and zero speech_duration
    assert tl["scenes"][1]["duration"] == pytest.approx(2.2, abs=0.04)
    assert tl["scenes"][1]["speech_duration"] == 0.0
    assert tl["scenes"][1]["tts_engine"] == "silence"
    assert tl["scenes"][1]["label"] == "Wash Xanh Sky"
    assert tl["scenes"][4]["duration"] == pytest.approx(2.4, abs=0.04)
    assert tl["scenes"][4]["cta_arrow"] is True

    # hide_subtitles_in_red_split=True suppresses Scene 1 cues -> 0 dialogue lines
    assert tl["cue_count"] == 0
    ass_text = Path(tl["subtitles_ass"]).read_text(encoding="utf-8-sig")
    assert "Dialogue:" not in ass_text

    # Verify concatenated narration.wav exists and matches total_duration
    narr_dur = probe_audio_duration(tl["narration_wav"])
    assert abs(narr_dur - tl["total_duration"]) <= 0.15


def test_red_split_can_opt_in_to_subtitles_when_hide_flag_false(tmp_path: Path) -> None:
    job = _make_red_split_job()
    job["style_options"]["hide_subtitles_in_red_split"] = False
    work_dir = tmp_path / "work"

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3_path = _write_sine_mp3(Path(output_mp3), duration_sec=4.0)
        return {
            "audio_path": str(mp3_path),
            "duration": probe_audio_duration(mp3_path),
            "boundaries": [],
            "text": text,
            "tts_engine": "edge-tts",
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts):
        tl = synthesize_job_narration(job, work_dir=work_dir)

    assert tl["cue_count"] > 0
    ass_text = Path(tl["subtitles_ass"]).read_text(encoding="utf-8-sig")
    assert "Dialogue:" in ass_text


def test_standard_mode_still_rejects_empty_narration_without_duration(tmp_path: Path) -> None:
    job = {
        "job_id": "bad_std",
        "scenes": [{"id": "s1", "image": "s1.png", "narration": ""}],
    }
    with pytest.raises(ValueError, match="duration_sec"):
        synthesize_job_narration(job, work_dir=tmp_path / "work")


# --- 3. Beat-Drop Audio Synthesis Tests ---


def _wav_rms_db(wav_path: Path, start_sec: float, end_sec: float) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        assert sr == 48000
        assert nch == 2
        start_f = int(round(start_sec * sr))
        end_f = int(round(end_sec * sr))
        wf.setpos(max(0, start_f))
        raw = wf.readframes(max(1, end_f - start_f))
    samples = struct.unpack(f"<{len(raw) // 2}h", raw)
    if not samples:
        return -120.0
    mean_sq = sum((s / 32768.0) ** 2 for s in samples) / len(samples)
    return 10.0 * math.log10(max(1e-12, mean_sq))


def test_generate_beatdrop_bgm_wav_intro_drop_dynamics_and_fadeout(tmp_path: Path) -> None:
    wav_out = tmp_path / "beatdrop.wav"
    total_dur = 12.0
    drop_sec = 5.0
    generate_beatdrop_bgm_wav(wav_out, total_duration=total_dur, beat_drop_sec=drop_sec, sample_rate=48000)

    assert wav_out.exists()
    with wave.open(str(wav_out), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 48000
        actual_dur = wf.getnframes() / wf.getframerate()
        assert abs(actual_dur - total_dur) < 0.02

    intro_db = _wav_rms_db(wav_out, 0.8, 4.2)
    drop_db = _wav_rms_db(wav_out, 5.2, 10.8)
    tail_db = _wav_rms_db(wav_out, 11.85, 11.99)

    # Intro should sit cleanly around -18 dB, noticeably softer than energetic ~ -11 dB drop
    assert -22.0 <= intro_db <= -15.0, f"Unexpected intro level: {intro_db:.2f} dB"
    assert -14.0 <= drop_db <= -8.0, f"Unexpected drop level: {drop_db:.2f} dB"
    assert drop_db > intro_db + 4.0, f"Drop ({drop_db:.2f} dB) should be louder than intro ({intro_db:.2f} dB)"
    # Smooth fade-out at the very end
    assert tail_db < drop_db - 12.0, f"Tail ({tail_db:.2f} dB) should fade out cleanly from drop ({drop_db:.2f} dB)"


# --- 4. Visual Overlay & Layout Rendering Tests ---


def test_red_split_panel_overlay_layout_and_custom_options(tmp_path: Path) -> None:
    out_png = tmp_path / "panel.png"
    hook = "Tìm Được Chiếc Quần Ưng Ý Đã Khó,\nMặc Lên Hợp Dáng Lại Càng Khó Hơn"
    create_red_split_panel_overlay(hook, out_png)

    with Image.open(out_png) as img:
        assert img.size == (1080, 1920)
        assert img.mode == "RGBA"

        # Top 60% (y < 1152) is transparent
        assert img.getpixel((540, 500))[3] == 0
        assert img.getpixel((100, 1150))[3] == 0

        # Crisp white horizontal divider at y=1152..1161
        assert img.getpixel((540, 1155)) == (255, 255, 255, 255)

        # Solid crimson red #A80B1A (168, 11, 26) in bottom 40%
        assert img.getpixel((540, 1700)) == (168, 11, 26, 255)

        # White vertical accent bar present around x=62 inside y=1230..1460
        bar_white_pixels = sum(
            1 for y in range(1220, 1470) if img.getpixel((62, y)) == (255, 255, 255, 255)
        )
        assert bar_white_pixels >= 60, f"Expected white vertical bar at x=58..66, got {bar_white_pixels} px"

        # Bold white hook text rendered in x=86..1016, y=1230..1460
        text_white_pixels = sum(
            1
            for y in range(1230, 1460, 4)
            for x in range(86, 980, 4)
            if img.getpixel((x, y))[:3] == (255, 255, 255)
        )
        assert text_white_pixels >= 120, f"Expected crisp white Vietnamese text, got {text_white_pixels} sampled px"


def test_prepare_red_split_top_canvas_side_by_side_and_fallback(tmp_path: Path) -> None:
    left_img = _write_solid_png(tmp_path / "left.png", (20, 120, 220))
    right_img = _write_solid_png(tmp_path / "right.png", (230, 180, 30))

    stitched_out = tmp_path / "stitched.png"
    _prepare_red_split_top_canvas(
        {"split_images": [str(left_img), str(right_img)]},
        job_dir=tmp_path,
        dst_png=stitched_out,
        canvas_w=1080,
        canvas_h=1152,
    )
    with Image.open(stitched_out) as img:
        assert img.size == (1080, 1152)
        assert img.getpixel((200, 500)) == (20, 120, 220)
        assert img.getpixel((880, 500)) == (230, 180, 30)

    # Single image_path fallback
    fallback_out = tmp_path / "fallback.png"
    _prepare_red_split_top_canvas(
        {"image_path": str(left_img)},
        job_dir=tmp_path,
        dst_png=fallback_out,
        canvas_w=1080,
        canvas_h=1152,
    )
    with Image.open(fallback_out) as img:
        assert img.size == (1080, 1152)
        assert img.getpixel((540, 500)) == (20, 120, 220)


def test_red_split_cover_variant_label_and_cta_overlays(tmp_path: Path) -> None:
    left_img = _write_solid_png(tmp_path / "l.png", (45, 95, 165))
    right_img = _write_solid_png(tmp_path / "r.png", (75, 140, 195))

    cover_path = tmp_path / "cover.png"
    create_red_split_cover_thumbnail(
        scene={"split_images": [str(left_img), str(right_img)]},
        job_dir=tmp_path,
        hook_text="Phối Đồ Tết Siêu Đỉnh\nHack Dáng Cực Chuẩn",
        output_png=cover_path,
    )
    with Image.open(cover_path) as cov:
        assert cov.size == (1080, 1920)
        assert cov.mode == "RGB"
        assert cov.getpixel((200, 400)) == (45, 95, 165)
        assert cov.getpixel((850, 400)) == (75, 140, 195)
        assert cov.getpixel((540, 1156)) == (255, 255, 255)
        assert cov.getpixel((540, 1750)) == (168, 11, 26)

    label_path = tmp_path / "label.png"
    create_variant_label_overlay("Wash Xanh Sky", label_path)
    with Image.open(label_path) as lbl:
        assert lbl.size == (1080, 1920)
        assert lbl.mode == "RGBA"
        # Pill rendered at upper-left safe zone (x=60, y=250)
        assert lbl.getpixel((120, 280))[3] > 150
        # Outside pill remains transparent
        assert lbl.getpixel((900, 1500))[3] == 0

    cta_path = tmp_path / "cta.png"
    create_cta_cart_overlay("Bấm giỏ hàng góc trái chọn màu", cta_path, pill_x=64, pill_y=1390)
    with Image.open(cta_path) as cta:
        assert cta.size == (1080, 1920)
        assert cta.mode == "RGBA"
        # Yellow-gold pill sits at x=64, y=1390..1464
        yellow_px = sum(
            1
            for y in range(1394, 1460, 4)
            for x in range(72, 520, 6)
            if (px := cta.getpixel((x, y)))[3] > 200 and px[0] > 220 and px[1] > 180 and px[2] < 80
        )
        assert yellow_px >= 250, f"Expected yellow-gold CTA pill at (64, 1390), found {yellow_px} yellow px"


def test_resolve_style_options_defaults() -> None:
    style, opts = resolve_style_options({"job_id": "x"})
    assert style == "standard"
    assert opts["accent_color"] == "#A80B1A"
    assert opts["split_ratio"] == 0.60
    assert opts["divider_height_px"] == 10
    assert opts["hide_subtitles_in_red_split"] is True


# --- 5. Full End-to-End Pipeline + QC Test (offline, mocked TTS) ---


def test_red_split_beatdrop_end_to_end_render_and_qc_14s(tmp_path: Path) -> None:
    job_dir = tmp_path / "lookbook_job"
    scenes_dir = job_dir / "scenes"
    _write_solid_png(scenes_dir / "s1_left.png", (38, 68, 120))
    _write_solid_png(scenes_dir / "s1_right.png", (62, 108, 158))
    _write_solid_png(scenes_dir / "s2.png", (80, 155, 210))
    _write_solid_png(scenes_dir / "s3.png", (110, 115, 125))
    _write_solid_png(scenes_dir / "s4.png", (32, 34, 42))
    _write_solid_png(scenes_dir / "s5.png", (52, 82, 130))

    job = copy.deepcopy(_make_red_split_job())
    job_json = job_dir / "job.json"
    from src.config import write_json_atomic

    write_json_atomic(job_json, job)

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3_path = _write_sine_mp3(Path(output_mp3), duration_sec=4.8)
        return {
            "audio_path": str(mp3_path),
            "duration": probe_audio_duration(mp3_path),
            "boundaries": [],
            "text": text,
            "tts_engine": "edge-tts",
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts):
        result = build_tiktok_video(job_json)

    assert result["status"] == "PASS", f"QC errors: {result.get('qc_report', {}).get('errors')}"
    qc = result["qc_report"]
    assert qc["status"] == "PASS"
    assert qc["checks"]["resolution_1080x1920"] is True
    assert qc["checks"]["video_codec_h264"] is True
    assert qc["checks"]["pix_fmt_yuv420p"] is True
    assert qc["checks"]["audio_codec_aac"] is True
    assert qc["checks"]["audio_sample_rate_48k"] is True
    assert qc["checks"]["audio_non_silent"] is True
    assert qc["checks"]["duration_12_to_60s"] is True
    # Total duration ~ 5.3 + 2.2 + 2.2 + 2.2 + 2.4 = ~14.3s (matching the 14.17s viral lookbook range!)
    assert 12.0 <= qc["metrics"]["duration_sec"] <= 16.5
    assert Path(result["video_path"]).exists()
    assert Path(result["cover_path"]).exists()
