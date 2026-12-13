"""Unit and integration tests for the TikTok 3-Second Rule (Quy tắc 3 giây đầu) upgrades."""

from __future__ import annotations

import copy
import math
import struct
import subprocess
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from src.config import load_config
from src.policy_guard import check_job_policy, count_words, extract_first_clause
from src.render_tiktok import (
    OPENING_SFX_DURATION_SEC,
    _mix_and_normalize_audio,
    _render_motion_scene_clip,
    _render_red_split_scene1_clip,
    build_opening_punch_zoompan_expr,
    create_red_split_panel_overlay,
    generate_opening_hook_sfx_wav,
)
from src.tts_subtitles import probe_audio_duration, synthesize_job_narration


def _make_clean_job() -> dict:
    return {
        "job_id": "test_3s_rule_01",
        "product_name": "Quần Jeans Ống Suông Wash Xanh",
        "category": "fashion",
        "hook_banner": "QUẦN JEANS HACK DÁNG CỰC ĐỈNH",
        "caption": "Quần jeans ống suông tôn dáng cực đẹp, mặc đi làm đi chơi đều hợp.",
        "hashtags": ["#quanjeans", "#thoitrangnam", "#hackdang", "#tiktokshop"],
        "cart_url": "https://shop.tiktok.com/view/product/1234567890",
        "scenes": [
            {
                "id": "scene_01",
                "image": "scenes/s1.png",
                "narration": "Tìm quần ống suông hack dáng cực đỉnh? Xem ngay mẫu jeans wash mới này!",
            },
            {
                "id": "scene_02",
                "image": "scenes/s2.png",
                "narration": "Chất denim dày dặn đứng form, che khuyết điểm chân cực tốt mà mặc cả ngày vẫn rất thoáng mát.",
            },
            {
                "id": "scene_03",
                "image": "scenes/s3.png",
                "narration": "Đường may sắc nét, cạp cao tôn eo giúp kéo dài đôi chân tự nhiên khi phối cùng áo thun hay sơ mi.",
            },
            {
                "id": "scene_04",
                "image": "scenes/s4.png",
                "narration": "Có đủ năm màu wash thời thượng từ xanh sky đến đen tuyền cho anh em thoải mái đổi phong cách mỗi ngày.",
            },
            {
                "id": "scene_05",
                "image": "scenes/s5.png",
                "narration": "Bấm ngay giỏ hàng góc trái màn hình để chọn màu và size chuẩn của bạn hôm nay nhé!",
                "cta_arrow": True,
            },
        ],
    }


def _make_tone_mp3(path: Path, duration_sec: float = 2.0, freq_hz: float = 340.0) -> Path:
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


def _make_silence_wav(path: Path, duration_sec: float = 4.0, sample_rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(round(duration_sec * sample_rate))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00" * (n_samples * 4))
    return path


def _wav_rms_and_peak(wav_path: Path, start_sec: float, end_sec: float) -> tuple[float, float]:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        start_f = max(0, int(round(start_sec * sr)))
        end_f = min(wf.getnframes(), int(round(end_sec * sr)))
        wf.setpos(start_f)
        raw = wf.readframes(max(1, end_f - start_f))
    samples = struct.unpack(f"<{len(raw) // 2}h", raw)
    if not samples:
        return -120.0, 0.0
    norm = [s / 32768.0 for s in samples]
    peak = max(abs(x) for x in norm)
    mean_sq = sum(x * x for x in norm) / len(norm)
    rms_db = 10.0 * math.log10(max(1e-12, mean_sq))
    return rms_db, peak


# --- 1. Policy Guard: 3-Second Hook Opener & First-Clause Tests ---


@pytest.mark.parametrize(
    "weak_narration",
    [
        "Xin chào các bạn, mẫu quần jeans ống suông này đẹp lắm!",
        "XIN CHÀO mọi người, hôm nay xem mẫu quần mới nhé.",
        "Chào các bạn! Mẫu quần jeans này hack dáng cực đỉnh.",
        "Chào mọi người, ai đang tìm quần ống suông thì xem ngay.",
        "Hello mọi người, lại thêm một siêu phẩm quần jeans nữa đây!",
        "hello các bạn! Quần jeans wash xanh cực đẹp cho Tết.",
        "Hi mọi người, đừng bỏ lỡ mẫu quần jeans tôn dáng này.",
        "Hôm nay mình sẽ giới thiệu mẫu quần jeans ống suông siêu đẹp.",
        "Hôm nay em sẽ review nhanh mẫu quần jeans đang hot.",
        "Lại là mình đây! Cùng xem ngay mẫu quần jeans wash mới.",
        "“Xin chào các bạn” — mẫu quần jeans mới về cực hot.",
    ],
)
def test_policy_guard_blocks_weak_greeting_openers_in_scene1(weak_narration: str) -> None:
    job = _make_clean_job()
    job["scenes"][0]["narration"] = weak_narration
    report = check_job_policy(job)

    assert report["status"] == "FAIL"
    assert any(
        e["code"] == "WEAK_HOOK_OPENER" and e["field"] == "scenes[0].narration"
        for e in report["errors"]
    ), f"Expected WEAK_HOOK_OPENER error for: {weak_narration!r}, got {report['errors']}"


def test_policy_guard_does_not_block_greeting_phrase_outside_scene1_start() -> None:
    job = _make_clean_job()
    # Clean Scene 1 opener; mention greeting phrase later in Scene 2 -> should NOT trigger WEAK_HOOK_OPENER
    job["scenes"][1]["narration"] = "Mặc mẫu này đi chúc Tết gửi lời xin chào năm mới nhìn cực kỳ lịch sự và gọn gàng."
    report = check_job_policy(job)

    assert report["status"] == "PASS"
    assert not any(e["code"] == "WEAK_HOOK_OPENER" for e in report["errors"])


def test_policy_guard_first_clause_warning_over_16_words_and_clean_hook_zero_warnings() -> None:
    # Clean punchy hook (first clause = 8 words <= 16) -> PASS with 0 warnings
    clean_job = _make_clean_job()
    first_clean = extract_first_clause(clean_job["scenes"][0]["narration"])
    assert count_words(first_clean) <= 14

    clean_report = check_job_policy(clean_job)
    assert clean_report["status"] == "PASS"
    assert clean_report["summary"]["error_count"] == 0
    assert clean_report["summary"]["warning_count"] == 0
    assert clean_report["metrics"]["hook_first_clause_word_count"] == count_words(first_clean)

    # First clause with 18 words (> 16) before first punctuation -> WARN (do not block!)
    long_clause_job = copy.deepcopy(clean_job)
    long_clause_job["scenes"][0]["narration"] = (
        "Anh em nào đang tìm một chiếc quần jeans ống suông mặc đi chơi Tết vừa đứng dáng vừa dễ phối đồ!"
    )
    fc_words = count_words(extract_first_clause(long_clause_job["scenes"][0]["narration"]))
    assert 16 < fc_words <= 22

    warn_report = check_job_policy(long_clause_job)
    assert warn_report["status"] == "PASS"
    assert warn_report["summary"]["error_count"] == 0
    assert any(
        w["code"] == "HOOK_FIRST_CLAUSE_LONG" and "10–14" in w["message"]
        for w in warn_report["warnings"]
    )
    assert warn_report["metrics"]["hook_first_clause_word_count"] == fc_words


# --- 2. TTS Leading Pad (0.02s instant voice entry) & Config Defaults ---


def test_config_three_second_rule_defaults() -> None:
    cfg = load_config()
    assert cfg["tts"]["opening_lead_sec"] == pytest.approx(0.02)
    assert cfg["video"]["opening_sfx_enabled"] is True


def test_scene1_speech_starts_at_or_under_0_03s(tmp_path: Path) -> None:
    job = {
        "job_id": "test_instant_entry",
        "scenes": [
            {"id": "s1", "image": "s1.png", "narration": "Tìm quần hack dáng? Xem ngay mẫu này!"},
            {"id": "s2", "image": "s2.png", "narration": "Chất vải dày dặn, mặc cực kỳ thoải mái cả ngày."},
        ],
    }

    def _fake_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3 = _make_tone_mp3(Path(output_mp3), duration_sec=2.0)
        return {
            "audio_path": str(mp3),
            "duration": probe_audio_duration(mp3),
            "boundaries": [],
            "text": text,
            "tts_engine": "edge-tts",
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_tts):
        tl = synthesize_job_narration(job, work_dir=tmp_path / "work_default")

    assert tl["opening_lead_sec"] == pytest.approx(0.02)
    assert tl["scenes"][0]["speech_start"] <= 0.03
    assert tl["scenes"][0]["speech_start"] == pytest.approx(0.02, abs=0.005)
    # Scene 2 retains normal inter-scene breath pad (0.18s after Scene 2 start)
    s2 = tl["scenes"][1]
    assert (s2["speech_start"] - s2["start"]) == pytest.approx(0.18, abs=0.01)

    # Custom opening_lead_sec override (including 0.0s) is respected
    job_zero = copy.deepcopy(job)
    job_zero["opening_lead_sec"] = 0.0
    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_tts):
        tl_zero = synthesize_job_narration(job_zero, work_dir=tmp_path / "work_zero")
    assert tl_zero["opening_lead_sec"] == pytest.approx(0.0)
    assert tl_zero["scenes"][0]["speech_start"] == pytest.approx(0.0)


# --- 3. Opening 0.0s Attention-Hook SFX & Audio Bed Integration ---


def test_generate_opening_hook_sfx_wav_timing_and_headroom(tmp_path: Path) -> None:
    sfx_wav = generate_opening_hook_sfx_wav(tmp_path / "opening_hook_sfx.wav")
    assert sfx_wav.exists()
    with wave.open(str(sfx_wav), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 48000
        dur = wf.getnframes() / wf.getframerate()
        assert abs(dur - OPENING_SFX_DURATION_SEC) < 0.01

    # Crisp audible transient in 0.00s..0.12s, zero clipping (peak < 0.90)
    rms_db, peak = _wav_rms_and_peak(sfx_wav, 0.0, 0.14)
    assert -28.0 <= rms_db <= -6.0, f"Unexpected SFX RMS: {rms_db:.2f} dB"
    assert 0.10 <= peak <= 0.90, f"Unexpected SFX peak: {peak:.3f}"


@pytest.mark.parametrize("style", ["standard", "red_split_beatdrop"])
def test_mix_and_normalize_audio_includes_opening_sfx_for_both_styles(
    tmp_path: Path,
    style: str,
) -> None:
    cfg = load_config()
    work_dir = tmp_path / f"mix_{style}"
    work_dir.mkdir(parents=True, exist_ok=True)
    # Create a real tone narration starting at 0.02s so loudnorm measures valid speech levels
    narr_mp3 = _make_tone_mp3(work_dir / "narr.mp3", duration_sec=3.5, freq_hz=320.0)
    narr_wav = work_dir / "narration.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(narr_mp3),
            "-af",
            "adelay=20|20,apad=whole_dur=4.0,atrim=duration=4.0",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(narr_wav),
        ],
        check=True,
    )

    out_wav = _mix_and_normalize_audio(
        narration_wav=narr_wav,
        bgm_source=None,
        work_dir=work_dir,
        total_duration=4.0,
        config=cfg,
        style=style,
        beat_drop_sec=2.0 if style == "red_split_beatdrop" else None,
    )
    assert out_wav.exists()
    assert (work_dir / "opening_hook_sfx.wav").exists()
    assert abs(probe_audio_duration(out_wav) - 4.0) < 0.15

    # Also verify opening_sfx_enabled=False skips generating opening_hook_sfx.wav cleanly
    cfg_off = copy.deepcopy(cfg)
    cfg_off["video"]["opening_sfx_enabled"] = False
    work_off = tmp_path / f"mix_{style}_nosfx"
    work_off.mkdir(parents=True, exist_ok=True)
    out_off = _mix_and_normalize_audio(
        narration_wav=narr_wav,
        bgm_source=None,
        work_dir=work_off,
        total_duration=4.0,
        config=cfg_off,
        style=style,
        beat_drop_sec=2.0 if style == "red_split_beatdrop" else None,
    )
    assert out_off.exists()
    assert not (work_off / "opening_hook_sfx.wav").exists()


# --- 4. Opening Visual Punch-In Motion (first 0.45s of Scene 1) ---


def _make_patterned_canvas(path: Path, size: tuple[int, int]) -> Path:
    img = Image.new("RGB", size, (30, 60, 110))
    draw = ImageDraw.Draw(img)
    w, h = size
    for step in range(80, min(w, h) // 2, 120):
        draw.rectangle([step, step, w - step, h - step], outline=(240, 210, 80), width=16)
    img.save(path, "PNG")
    return path


def _extract_frame(mp4_path: Path, frame_idx: int, out_png: Path) -> Image.Image:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(mp4_path),
            "-vf",
            f"select=eq(n\\,{frame_idx})",
            "-vframes",
            "1",
            str(out_png),
        ],
        check=True,
    )
    return Image.open(out_png).convert("RGB")


def test_opening_punch_zoompan_expr_and_renders_cleanly_for_both_styles(tmp_path: Path) -> None:
    z_expr, x_expr, y_expr = build_opening_punch_zoompan_expr(frames=60, fps=30, target_end_zoom=1.04)
    assert "if(lt(on,14)" in z_expr
    assert "0.0700*pow(1-on/14,2)" in z_expr
    assert "iw/2-(iw/zoom/2)" == x_expr
    assert "pow(1-on/14,2)" in y_expr

    # 1. red_split_beatdrop Scene 1 with opening punch-in
    top_canvas = _make_patterned_canvas(tmp_path / "top.png", (1620, 1728))
    panel_png = create_red_split_panel_overlay("Quần Jeans Hack Dáng Tết", tmp_path / "panel.png")
    red_mp4 = _render_red_split_scene1_clip(
        top_canvas_png=top_canvas,
        panel_overlay_png=panel_png,
        output_mp4=tmp_path / "red_scene1.mp4",
        duration=1.2,
        top_h=1152,
        width=1080,
        height=1920,
        fps=30,
        opening_punch=True,
    )
    assert red_mp4.exists()
    f0 = _extract_frame(red_mp4, 0, tmp_path / "red_f0.png")
    f14 = _extract_frame(red_mp4, 14, tmp_path / "red_f14.png")
    # Crop top visual frame (y < 1100) and confirm energetic motion between t=0.0s and t=0.47s
    b0 = f0.crop((0, 0, 1080, 1100)).tobytes()
    b14 = f14.crop((0, 0, 1080, 1100)).tobytes()
    changed_bytes = sum(1 for a, b in zip(b0, b14) if abs(a - b) > 12)
    assert changed_bytes > 50_000, f"Expected visible opening punch-in motion, got {changed_bytes} changed bytes"

    # 2. standard style Scene 1 with opening_punch=True
    std_canvas = _make_patterned_canvas(tmp_path / "std.png", (1620, 2880))
    std_mp4 = _render_motion_scene_clip(
        canvas_png=std_canvas,
        output_mp4=tmp_path / "std_scene1.mp4",
        duration=1.2,
        motion_index=0,
        width=1080,
        height=1920,
        fps=30,
        opening_punch=True,
    )
    assert std_mp4.exists()
    sf0 = _extract_frame(std_mp4, 0, tmp_path / "std_f0.png")
    sf14 = _extract_frame(std_mp4, 14, tmp_path / "std_f14.png")
    std_changed = sum(1 for a, b in zip(sf0.tobytes(), sf14.tobytes()) if abs(a - b) > 12)
    assert std_changed > 50_000, f"Expected visible standard opening punch-in motion, got {std_changed} changed bytes"
