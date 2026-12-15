"""Unit and integration tests for universal 3-second-voice + music beat-drop showcase mode in `standard` style."""

from __future__ import annotations

import copy
import math
import re
import struct
import subprocess
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from src.config import load_config, write_json_atomic
from src.policy_guard import check_job_policy, count_words
from src.render_tiktok import _mix_and_normalize_audio, build_tiktok_video
from src.tts_subtitles import probe_audio_duration, synthesize_job_narration


def _make_standard_3s_showcase_job() -> dict:
    """Create a clean `standard` job with a 12-word 3-second Scene 1 hook + silent music-only Scenes 2..5."""
    return {
        "job_id": "test_std_3s_beatdrop_01",
        "style": "standard",
        "hook_max_duration_sec": 3.2,
        "product_name": "Quần Jeans Ống Suông Wash Xanh",
        "category": "fashion",
        "hook_banner": "QUẦN JEANS HACK DÁNG CỰC ĐỈNH",
        "cta_text": "BẤM GIỎ HÀNG GÓC TRÁI",
        "caption": "Quần jeans ống suông tôn dáng cực đẹp, đủ 4 màu wash hot nhất năm nay.",
        "hashtags": ["#quanjeans", "#thoitrangnam", "#hackdang", "#tiktokshop"],
        "cart_url": "https://shop.tiktok.com/view/product/1729888888888",
        "scenes": [
            {
                "id": "scene_01",
                "image": "scenes/s1.png",
                # Exactly 12 words — punchy 3-second hook!
                "narration": "Tìm quần ống suông hack dáng? Xem ngay bốn màu siêu đỉnh!",
            },
            {
                "id": "scene_02",
                "image": "scenes/s2.png",
                "narration": "",
                "duration_sec": 2.5,
                "label": "Wash Xanh Sky",
            },
            {
                "id": "scene_03",
                "image": "scenes/s3.png",
                "narration": "",
                "duration_sec": 2.5,
                "label": "Xám Khói Vintage",
            },
            {
                "id": "scene_04",
                "image": "scenes/s4.png",
                "narration": "",
                "duration_sec": 2.5,
                "label": "Đen Tuyền Basic",
            },
            {
                "id": "scene_05",
                "image": "scenes/s5.png",
                "narration": "",
                "duration_sec": 2.6,
                "label": "Xanh Retro Cổ Điển",
                "cta_arrow": True,
            },
        ],
    }


def _write_solid_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (540, 960)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "PNG")
    return path


def _write_sine_mp3(path: Path, duration_sec: float = 2.8, freq_hz: float = 340.0) -> Path:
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


def _write_sine_wav(path: Path, duration_sec: float = 8.0, freq_hz: float = 440.0, sample_rate: int = 48000) -> Path:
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
        f"sine=frequency={freq_hz}:sample_rate={sample_rate}:duration={duration_sec:.2f}",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return path


def _wav_rms_db(wav_path: Path, start_sec: float, end_sec: float) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        start_f = max(0, int(round(start_sec * sr)))
        end_f = min(wf.getnframes(), int(round(end_sec * sr)))
        wf.setpos(start_f)
        raw = wf.readframes(max(1, end_f - start_f))
    samples = struct.unpack(f"<{len(raw) // 2}h", raw)
    if not samples:
        return -120.0
    mean_sq = sum((s / 32768.0) ** 2 for s in samples) / len(samples)
    return 10.0 * math.log10(max(1e-12, mean_sq))


def _parse_ass_ts(ts: str) -> float:
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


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


# --- 1. Policy Guard Tests ---


def test_standard_music_showcase_policy_pass_with_12_word_hook() -> None:
    job = _make_standard_3s_showcase_job()
    wc = count_words(job["scenes"][0]["narration"])
    assert wc == 12, f"Expected 12-word hook, got {wc}"

    report = check_job_policy(job)
    assert report["status"] == "PASS", f"Unexpected errors: {report['errors']}"
    assert report["summary"]["error_count"] == 0
    assert report["summary"]["warning_count"] == 0, f"Unexpected warnings: {report['warnings']}"
    assert report["style"] == "standard"
    assert report["metrics"]["total_word_count"] == 12
    assert report["metrics"]["music_showcase_mode"] is True


def test_standard_music_showcase_policy_word_floor_and_duration_requirement() -> None:
    # 6-word hook -> PASS with 0 warnings
    job_6 = _make_standard_3s_showcase_job()
    job_6["scenes"][0]["narration"] = "Quần jeans ống suông hack dáng!"
    assert count_words(job_6["scenes"][0]["narration"]) == 6
    rep_6 = check_job_policy(job_6)
    assert rep_6["status"] == "PASS"
    assert rep_6["summary"]["warning_count"] == 0

    # 5-word hook -> FAIL TOTAL_WORDS_TOO_SHORT
    job_5 = _make_standard_3s_showcase_job()
    job_5["scenes"][0]["narration"] = "Quần jeans hack dáng đỉnh!"
    assert count_words(job_5["scenes"][0]["narration"]) == 5
    rep_5 = check_job_policy(job_5)
    assert rep_5["status"] == "FAIL"
    assert any(e["code"] == "TOTAL_WORDS_TOO_SHORT" for e in rep_5["errors"])

    # Silent Scene 2 in standard WITHOUT duration_sec -> FAIL EMPTY_NARRATION
    job_no_dur = _make_standard_3s_showcase_job()
    del job_no_dur["scenes"][1]["duration_sec"]
    rep_no_dur = check_job_policy(job_no_dur)
    assert rep_no_dur["status"] == "FAIL"
    assert any(
        e["code"] == "EMPTY_NARRATION" and e["field"] == "scenes[1].narration"
        for e in rep_no_dur["errors"]
    )

    # Empty Scene 1 -> always FAIL EMPTY_NARRATION
    job_empty_s1 = _make_standard_3s_showcase_job()
    job_empty_s1["scenes"][0]["narration"] = ""
    rep_s1 = check_job_policy(job_empty_s1)
    assert rep_s1["status"] == "FAIL"
    assert any(
        e["code"] == "EMPTY_NARRATION" and e["field"] == "scenes[0].narration"
        for e in rep_s1["errors"]
    )


def test_standard_music_showcase_policy_keeps_all_strict_checks() -> None:
    # 1. Weak greeting opener blocked on Scene 1
    j_greet = _make_standard_3s_showcase_job()
    j_greet["scenes"][0]["narration"] = "Xin chào mọi người, xem ngay mẫu quần jeans hack dáng!"
    r_greet = check_job_policy(j_greet)
    assert r_greet["status"] == "FAIL"
    assert any(e["code"] == "WEAK_HOOK_OPENER" for e in r_greet["errors"])

    # 2. Banned counterfeit / medical phrase blocked
    j_fake = _make_standard_3s_showcase_job()
    j_fake["scenes"][0]["narration"] = "Quần hàng fake loại 1 nhưng lên form cực kỳ hack dáng!"
    r_fake = check_job_policy(j_fake)
    assert r_fake["status"] == "FAIL"
    assert any(e["code"] == "COUNTERFEIT_CLAIM" for e in r_fake["errors"])

    # 3. Rival platform blocked even inside silent scene's variant label
    j_rival = _make_standard_3s_showcase_job()
    j_rival["scenes"][2]["label"] = "Mua trên Shopee"
    r_rival = check_job_policy(j_rival)
    assert r_rival["status"] == "FAIL"
    assert any(e["code"] == "RIVAL_PLATFORM" for e in r_rival["errors"])

    # 4. Phone number blocked in caption
    j_phone = _make_standard_3s_showcase_job()
    j_phone["caption"] = "Gọi 0912.345.678 để đặt mẫu quần này ngay."
    r_phone = check_job_policy(j_phone)
    assert r_phone["status"] == "FAIL"
    assert any(e["code"] == "PHONE_NUMBER" for e in r_phone["errors"])

    # 5. External URL blocked
    j_url = _make_standard_3s_showcase_job()
    j_url["caption"] = "Xem bảng size tại https://myshop.vn/jeans"
    r_url = check_job_policy(j_url)
    assert r_url["status"] == "FAIL"
    assert any(e["code"] == "EXTERNAL_URL" for e in r_url["errors"])

    # 6. Invalid cart_url blocked
    j_cart = _make_standard_3s_showcase_job()
    j_cart["cart_url"] = "https://shopee.vn/item/123"
    r_cart = check_job_policy(j_cart)
    assert r_cart["status"] == "FAIL"
    assert any(e["code"] == "INVALID_CART_URL" for e in r_cart["errors"])


# --- 2. TTS, Hook Clamping & Zero-Empty-Subtitle Tests ---


def test_standard_music_showcase_timeline_hook_clamp_and_zero_empty_subtitles(tmp_path: Path) -> None:
    job = _make_standard_3s_showcase_job()
    work_dir = tmp_path / "work_std"

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        # 3.7s raw speech -> must clamp cleanly so Scene 1 end (beat_drop_sec) <= 3.2s
        mp3 = _write_sine_mp3(Path(output_mp3), duration_sec=3.7)
        return {
            "audio_path": str(mp3),
            "duration": probe_audio_duration(mp3),
            "boundaries": [{"type": "SentenceBoundary", "offset": 0.0, "duration": 3.6, "text": text}],
            "text": text,
            "tts_engine": "edge-tts",
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts) as mock_tts:
        tl = synthesize_job_narration(job, work_dir=work_dir)

    assert mock_tts.call_count == 1
    assert tl["style"] == "standard"
    assert tl["hook_max_duration_sec"] == pytest.approx(3.2)
    assert tl["beat_drop_sec"] == tl["scenes"][0]["end"]
    assert tl["beat_drop_sec"] is not None
    assert tl["beat_drop_sec"] <= 3.2, f"Expected beat_drop_sec <= 3.2s, got {tl['beat_drop_sec']}"
    assert tl["scenes"][0]["hook_clamped"] is True
    assert 1.0 < tl["scenes"][0]["hook_clamp_tempo"] <= 1.35

    # Scenes 2..5 are silent music-only with zero cues
    for sc in tl["scenes"][1:]:
        assert sc["tts_engine"] == "silence"
        assert sc["speech_duration"] == 0.0
        assert sc["cue_count"] == 0

    # Scene 1 subtitles exist and stay strictly within 0.0s .. beat_drop_sec (ZERO cues during showcase)
    assert tl["cue_count"] >= 1
    ass_text = Path(tl["subtitles_ass"]).read_text(encoding="utf-8-sig")
    dialogue_lines = [ln for ln in ass_text.splitlines() if ln.startswith("Dialogue:")]
    assert len(dialogue_lines) == tl["cue_count"]
    for ln in dialogue_lines:
        parts = ln.split(",", 9)
        c_start = _parse_ass_ts(parts[1])
        c_end = _parse_ass_ts(parts[2])
        c_txt = re.sub(r"\{[^}]*\}", "", parts[9]).strip()
        assert c_txt != ""
        assert c_start >= 0.0
        assert c_end <= tl["beat_drop_sec"] + 0.015, (
            f"Subtitle cue {c_start}..{c_end} bled past beat_drop_sec={tl['beat_drop_sec']}"
        )


def test_red_split_respects_custom_3_2s_hook_max_duration_sec(tmp_path: Path) -> None:
    job = _make_standard_3s_showcase_job()
    job["style"] = "red_split_beatdrop"
    work_dir = tmp_path / "work_red"

    def _fake_scene_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3 = _write_sine_mp3(Path(output_mp3), duration_sec=3.6)
        return {
            "audio_path": str(mp3),
            "duration": probe_audio_duration(mp3),
            "boundaries": [],
            "text": text,
            "tts_engine": "edge-tts",
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts):
        tl = synthesize_job_narration(job, work_dir=work_dir)

    assert tl["style"] == "red_split_beatdrop"
    assert tl["beat_drop_sec"] is not None
    assert tl["beat_drop_sec"] <= 3.2
    assert tl["scenes"][0]["hook_clamped"] is True


# --- 3. Beat-Drop Audio Mixing for `standard` Style ---


def test_standard_beatdrop_audio_mix_uses_beatdrop_bed_and_ducks_custom_bgm(tmp_path: Path) -> None:
    cfg = load_config()
    # Create narration WAV: 3.0s speech + 5.0s silence = 8.0s total
    narr_mp3 = _write_sine_mp3(tmp_path / "narr.mp3", duration_sec=2.8, freq_hz=310.0)
    narr_wav = tmp_path / "narration.wav"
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
            "adelay=20|20,apad=whole_dur=8.0,atrim=duration=8.0",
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

    # 1. Built-in beat-drop bed (no custom BGM)
    work_builtin = tmp_path / "mix_builtin"
    work_builtin.mkdir(parents=True, exist_ok=True)
    master_builtin = _mix_and_normalize_audio(
        narration_wav=narr_wav,
        bgm_source=None,
        work_dir=work_builtin,
        total_duration=8.0,
        config=cfg,
        style="standard",
        beat_drop_sec=3.1,
    )
    assert master_builtin.exists()
    assert (work_builtin / "beatdrop_bgm.wav").exists()
    assert not (work_builtin / "ambient_bgm.wav").exists()
    assert (work_builtin / "opening_hook_sfx.wav").exists()

    # Built-in bed has intro noticeably softer than drop groove
    intro_db = _wav_rms_db(work_builtin / "beatdrop_bgm.wav", 0.5, 2.5)
    drop_db = _wav_rms_db(work_builtin / "beatdrop_bgm.wav", 3.4, 7.0)
    assert drop_db > intro_db + 4.0

    # 2. Custom BGM ducked during 0..beat_drop_sec and boosted after beat_drop_sec
    work_custom = tmp_path / "mix_custom"
    work_custom.mkdir(parents=True, exist_ok=True)
    custom_bgm = _write_sine_wav(tmp_path / "custom_bgm.wav", duration_sec=8.0, freq_hz=220.0)
    # Use silent narration so we can directly verify custom BGM duck -> boost gain jump
    silent_narr = work_custom / "silent_narr.wav"
    with wave.open(str(silent_narr), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(b"\x00" * (8 * 48000 * 4))

    cfg_nosfx = copy.deepcopy(cfg)
    cfg_nosfx["video"]["opening_sfx_enabled"] = False
    master_custom = _mix_and_normalize_audio(
        narration_wav=silent_narr,
        bgm_source=custom_bgm,
        work_dir=work_custom,
        total_duration=8.0,
        config=cfg_nosfx,
        style="standard",
        beat_drop_sec=3.1,
    )
    assert master_custom.exists()
    raw_mix = work_custom / "audio_mixed_raw.wav"
    c_intro_db = _wav_rms_db(raw_mix, 0.8, 2.6)
    c_drop_db = _wav_rms_db(raw_mix, 3.5, 6.8)
    assert c_drop_db > c_intro_db + 5.0, (
        f"Expected custom BGM boost after beat drop: intro={c_intro_db:.2f} dB, drop={c_drop_db:.2f} dB"
    )


# --- 4. Full End-to-End Pipeline + Visual Overlay + QC Test ---


def test_standard_3s_voice_music_showcase_end_to_end_render_and_qc(tmp_path: Path) -> None:
    job_dir = tmp_path / "std_beatdrop_job"
    scenes_dir = job_dir / "scenes"
    # Light pastel backgrounds so dark label pill & gold dot & yellow CTA pill stand out clearly
    _write_solid_png(scenes_dir / "s1.png", (70, 110, 165))
    _write_solid_png(scenes_dir / "s2.png", (215, 225, 235))
    _write_solid_png(scenes_dir / "s3.png", (195, 205, 215))
    _write_solid_png(scenes_dir / "s4.png", (210, 215, 220))
    _write_solid_png(scenes_dir / "s5.png", (120, 130, 150))

    job = copy.deepcopy(_make_standard_3s_showcase_job())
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
            "fallback_reason": None,
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_scene_tts):
        result = build_tiktok_video(job_json)

    assert result["status"] == "PASS", f"Build failed: {result.get('qc_report', {}).get('errors')}"
    pol = result["policy_report"]
    assert pol["status"] == "PASS"
    assert pol["summary"]["warning_count"] == 0

    tl = result["timeline"]
    assert tl["style"] == "standard"
    assert tl["beat_drop_sec"] is not None
    assert tl["beat_drop_sec"] <= 3.2
    assert tl["cue_count"] >= 1

    work_dir = job_dir / "work"
    assert (work_dir / "beatdrop_bgm.wav").exists()
    assert (work_dir / "opening_hook_sfx.wav").exists()
    for sc_num in (2, 3, 4, 5):
        assert (work_dir / "clips" / f"scene_{sc_num:02d}_label.png").exists()

    # Technical QC PASS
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

    # Visual verification on rendered frames:
    # Frame in Scene 2 (after beat drop): dark variant label pill at (60, 250) present, hook banner gone!
    drop_t = float(tl["beat_drop_sec"])
    f_s2 = _extract_frame_at_time(final_mp4, drop_t + 1.0, tmp_path / "frame_s2.png")
    # Inside pill area (x=66..260, y=256..306): expect many dark pill pixels (< 100 luma) & crisp white text
    dark_pill_px = sum(
        1
        for y in range(256, 306, 4)
        for x in range(66, 260, 4)
        if sum(f_s2.getpixel((x, y))) / 3.0 < 100
    )
    assert dark_pill_px >= 120, f"Expected dark variant label pill at (60, 250) on Scene 2, got {dark_pill_px} dark px"
    # Gold accent dot at (x=84, y=281) inside the pill
    r_dot, g_dot, b_dot = f_s2.getpixel((84, 281))
    assert r_dot > 190 and g_dot > 160 and b_dot < 110, (
        f"Expected gold accent dot in variant label pill at (84, 281), got RGB={(r_dot, g_dot, b_dot)}"
    )
    # Center-right upper region (x=720, y=350) where hook banner sat during Scene 1 must be clean pastel bg
    r_bg, g_bg, b_bg = f_s2.getpixel((720, 350))
    assert (r_bg + g_bg + b_bg) / 3.0 > 180, (
        f"Expected hook_banner hidden during Scene 2 at (720, 350), got RGB={(r_bg, g_bg, b_bg)}"
    )

    # Frame in Scene 5 (CTA scene): yellow-gold CTA cart pill visible in bottom-left Safe Zone (y=1330..1410)
    f_s5 = _extract_frame_at_time(final_mp4, tl["total_duration"] - 1.0, tmp_path / "frame_s5.png")
    yellow_px = sum(
        1
        for y in range(1335, 1408, 4)
        for x in range(80, 480, 6)
        if (px := f_s5.getpixel((x, y)))[0] > 210 and px[1] > 170 and px[2] < 85
    )
    assert yellow_px >= 150, f"Expected yellow-gold CTA pill in Scene 5, got {yellow_px} sampled yellow px"
