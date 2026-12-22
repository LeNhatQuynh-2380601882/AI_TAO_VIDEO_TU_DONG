"""Unit tests for src/tts_subtitles.py."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config import load_config
from src.tts_subtitles import (
    _apply_vocal_polish_ffmpeg,
    build_scene_cue_events,
    build_vocal_polish_filter_chain,
    clamp_audio_duration,
    compute_phrase_prosody,
    format_ass_timestamp,
    generate_ass_subtitles,
    parse_rate_to_atempo,
    probe_audio_duration,
    split_expressive_phrases,
    split_vietnamese_phrases,
    synthesize_job_narration,
    synthesize_scene_tts,
)


def test_format_ass_timestamp() -> None:
    assert format_ass_timestamp(0.0) == "0:00:00.00"
    assert format_ass_timestamp(5.25) == "0:00:05.25"
    assert format_ass_timestamp(65.5) == "0:01:05.50"


def test_split_vietnamese_phrases_preserves_diacritics_and_wraps() -> None:
    text = "Bình giữ nhiệt inox 316 dày dặn, giúp giữ lạnh tới mười hai tiếng và giữ ấm suốt buổi làm việc."
    phrases = split_vietnamese_phrases(text, max_chars_per_line=24, max_lines=2)
    assert len(phrases) >= 2
    rejoined = " ".join(p.replace(r"\N", " ") for p in phrases)
    assert "giữ nhiệt" in rejoined
    assert "mười hai tiếng" in rejoined
    assert "buổi làm việc" in rejoined


def test_build_cues_with_word_boundaries() -> None:
    words = [
        {"type": "WordBoundary", "offset": 0.0, "duration": 0.25, "text": "Bình"},
        {"type": "WordBoundary", "offset": 0.25, "duration": 0.22, "text": "giữ"},
        {"type": "WordBoundary", "offset": 0.47, "duration": 0.30, "text": "nhiệt"},
        {"type": "WordBoundary", "offset": 0.80, "duration": 0.35, "text": "inox"},
        {"type": "WordBoundary", "offset": 1.15, "duration": 0.35, "text": "316,"},
        {"type": "WordBoundary", "offset": 1.55, "duration": 0.28, "text": "gọn"},
        {"type": "WordBoundary", "offset": 1.83, "duration": 0.32, "text": "nhẹ"},
        {"type": "WordBoundary", "offset": 2.15, "duration": 0.40, "text": "tiện"},
        {"type": "WordBoundary", "offset": 2.55, "duration": 0.40, "text": "lợi!"},
    ]
    cues = build_scene_cue_events(
        narration="Bình giữ nhiệt inox 316, gọn nhẹ tiện lợi!",
        boundaries=words,
        speech_start=1.0,
        speech_duration=3.0,
    )
    assert len(cues) >= 1
    assert cues[0]["start"] >= 1.0
    for i in range(1, len(cues)):
        assert cues[i]["start"] >= cues[i - 1]["end"]
        assert cues[i]["end"] > cues[i]["start"]


def test_build_cues_with_sentence_boundaries() -> None:
    boundaries = [
        {
            "type": "SentenceBoundary",
            "offset": 0.0,
            "duration": 2.2,
            "text": "Ruột bình bằng inox 316 dày dặn, giữ lạnh cực lâu.",
        },
        {
            "type": "SentenceBoundary",
            "offset": 2.3,
            "duration": 2.0,
            "text": "Bấm ngay giỏ hàng góc trái để chọn màu nhé!",
        },
    ]
    cues = build_scene_cue_events(
        narration="Ruột bình bằng inox 316 dày dặn, giữ lạnh cực lâu. Bấm ngay giỏ hàng góc trái để chọn màu nhé!",
        boundaries=boundaries,
        speech_start=5.0,
        speech_duration=4.5,
    )
    assert len(cues) >= 2
    assert cues[0]["start"] >= 5.0
    for i in range(1, len(cues)):
        assert cues[i]["start"] >= cues[i - 1]["end"]


def test_build_cues_fallback_without_boundaries() -> None:
    narration = "Nắp bật một chạm có khóa gài an toàn và gioăng silicon kín khít, bỏ ba lô không lo rò nước."
    cues = build_scene_cue_events(
        narration=narration,
        boundaries=[],
        speech_start=10.0,
        speech_duration=5.0,
    )
    assert len(cues) >= 2
    assert cues[0]["start"] == 10.0
    assert abs(cues[-1]["end"] - 15.0) <= 0.2
    for i in range(1, len(cues)):
        assert cues[i]["start"] >= cues[i - 1]["end"]


def test_generate_ass_subtitles_safe_zone_and_utf8_bom(tmp_path: Path) -> None:
    cues = [
        {"start": 0.2, "end": 2.1, "text": r"Nắng nóng mà nước đá\Ntan nhanh quá?", "words": None},
        {"start": 2.2, "end": 4.5, "text": "Bấm giỏ hàng góc trái!", "words": None},
    ]
    # Intentionally pass too-small margins to verify hard Safe Zone enforcement
    bad_cfg = {
        "video": {"width": 1080, "height": 1920},
        "subtitles": {
            "font_name": "UnknownWeirdFont",
            "font_size": 58,
            "margin_l": 10,
            "margin_r": 20,
            "margin_v": 100,
        },
    }
    ass_path = tmp_path / "subtitles.ass"
    generate_ass_subtitles(cues, ass_path, config=bad_cfg)

    raw_bytes = ass_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf"), "ASS file should start with UTF-8 BOM"
    content = raw_bytes.decode("utf-8-sig")
    assert "PlayResX: 1080" in content
    assert "PlayResY: 1920" in content
    assert "Nắng nóng mà nước đá" in content
    assert "Bấm giỏ hàng góc trái!" in content

    # Verify enforced Safe Zone minimums in Style line: MarginL >= 65, MarginR >= 185, MarginV >= 500
    style_match = re.search(
        r"Style:\s*TikTokSub,([^,]+),\d+,[^,]+,[^,]+,[^,]+,[^,]+,-1,0,0,0,100,100,0,0,1,[^,]+,[^,]+,2,(\d+),(\d+),(\d+),1",
        content,
    )
    assert style_match is not None
    font_name, ml, mr, mv = style_match.group(1), int(style_match.group(2)), int(style_match.group(3)), int(style_match.group(4))
    assert font_name in ("Arial", "Segoe UI")
    assert ml >= 65
    assert mr >= 185
    assert mv >= 500


def test_parse_rate_to_atempo() -> None:
    assert parse_rate_to_atempo("+10%") == 1.1
    assert parse_rate_to_atempo("-15%") == 0.85
    assert parse_rate_to_atempo("+0%") == 1.0
    assert parse_rate_to_atempo("+200%") == 2.0
    assert parse_rate_to_atempo("-90%") == 0.5
    assert parse_rate_to_atempo("invalid") == 1.0


def test_synthesize_scene_tts_falls_back_to_gtts_on_edge_1006(tmp_path: Path) -> None:
    out_mp3 = tmp_path / "scene_01.mp3"

    async def _fail_edge(*args, **kwargs):
        raise RuntimeError("close code 1006: ConnectionClosedBeforeAudio")

    def _fake_gtts(text: str, output_mp3: Path, rate: str = "+10%") -> None:
        assert "tiếng Việt" in text
        assert rate == "+10%"
        output_mp3.write_bytes(b"FAKE_MP3_BYTES")

    with (
        patch("src.tts_subtitles._synthesize_edge_tts_async", side_effect=_fail_edge),
        patch("src.tts_subtitles._synthesize_gtts_fallback", side_effect=_fake_gtts) as m_gtts,
        patch("src.tts_subtitles.probe_audio_duration", return_value=4.25),
    ):
        res = synthesize_scene_tts(
            text="Xin chào tiếng Việt, đây là thử nghiệm fallback.",
            output_mp3=out_mp3,
            rate="+10%",
        )

    m_gtts.assert_called_once()
    assert res["tts_engine"] == "gtts"
    assert res["duration"] == 4.25
    assert res["boundaries"] == []
    assert "1006" in (res["fallback_reason"] or "")
    assert out_mp3.exists()


def _make_tone_mp3(path: Path, duration_sec: float, freq_hz: float = 340.0) -> Path:
    """Create a real playable MP3 via FFmpeg without network calls."""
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


def test_config_tts_energetic_defaults() -> None:
    cfg = load_config()
    tts = cfg["tts"]
    assert tts["default_voice"] == "vi-VN-NamMinhNeural"
    assert tts["voice_rate"] == "+24%"
    assert tts["voice_pitch"] == "+3Hz"
    assert tts["gtts_tempo"] == pytest.approx(1.28)
    assert tts["hook_max_duration_sec"] == pytest.approx(9.5)
    assert tts["trim_silence"] is True
    assert tts["vocal_presence_eq"] is True


def test_split_expressive_phrases_splits_on_punctuation_and_em_dash() -> None:
    text = (
        "Tìm được chiếc quần ưng ý đã khó — mặc lên hợp dáng lại càng khó hơn! "
        "Bạn có tin mẫu jeans ống suông này hack chân cực đỉnh không? "
        "Cùng xem ngay bốn phối màu hot nhất nhé."
    )
    phrases = split_expressive_phrases(text)
    assert len(phrases) == 4
    assert phrases[0] == "Tìm được chiếc quần ưng ý đã khó"
    assert phrases[1] == "mặc lên hợp dáng lại càng khó hơn!"
    assert phrases[2].endswith("?")
    assert phrases[3].endswith(".")


def test_compute_phrase_prosody_expressive_variation() -> None:
    q = compute_phrase_prosody("Bạn có tin không?", base_rate="+24%", base_pitch="+5Hz", phrase_index=0, total_phrases=3)
    assert q["tone"] == "question"
    assert q["pitch"] == "+7Hz"
    assert q["rate"] == "+26%"

    exc = compute_phrase_prosody("Hack chân cực đỉnh!", base_rate="+24%", base_pitch="+5Hz", phrase_index=1, total_phrases=3)
    assert exc["tone"] == "exclamation"
    assert exc["pitch"] == "+7Hz"
    assert exc["rate"] == "+27%"

    lead = compute_phrase_prosody("Tìm quần ưng ý đã khó.", base_rate="+24%", base_pitch="+5Hz", phrase_index=0, total_phrases=3)
    assert lead["tone"] == "hook_lead"
    assert lead["pitch"] == "+6Hz"
    assert lead["rate"] == "+25%"

    closing = compute_phrase_prosody("Xem ngay giỏ hàng nhé.", base_rate="+24%", base_pitch="+5Hz", phrase_index=2, total_phrases=3)
    assert closing["tone"] == "closing"
    assert closing["pitch"] == "+5Hz"
    assert closing["rate"] == "+25%"


def test_build_vocal_polish_filter_chain_gtts_and_edge() -> None:
    gtts_af = build_vocal_polish_filter_chain(
        is_gtts=True,
        gtts_tempo=1.28,
        trim_silence=True,
        vocal_presence_eq=True,
        sample_rate=48000,
    )
    assert "aresample=48000" in gtts_af
    assert "asetrate=49920" in gtts_af
    assert "atempo=0.961538" in gtts_af
    assert "atempo=1.2800" in gtts_af
    assert "silenceremove=start_periods=1:start_silence=0.03:start_threshold=-40dB:stop_periods=-1:stop_duration=0.12:stop_threshold=-40dB" in gtts_af
    assert "highpass=f=95" in gtts_af
    assert "equalizer=f=3200:t=q:w=1.2:g=3.0" in gtts_af
    assert "acompressor=threshold=-18dB:ratio=3:attack=5:release=60" in gtts_af

    edge_af = build_vocal_polish_filter_chain(
        is_gtts=False,
        trim_silence=True,
        vocal_presence_eq=True,
        sample_rate=48000,
    )
    assert "asetrate=" not in edge_af
    assert "atempo=" not in edge_af
    assert "silenceremove=" in edge_af
    assert "equalizer=f=3200:t=q:w=1.2:g=3.0" in edge_af


def test_apply_vocal_polish_ffmpeg_trims_silence_and_speeds_up_gtts(tmp_path: Path) -> None:
    # Build a synthetic clip: 0.4s silence + 1.5s tone + 0.5s silence + 1.5s tone + 0.4s silence = 4.3s
    raw_wav = tmp_path / "raw_gtts_like.wav"
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=24000:cl=mono:d=0.4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=320:sample_rate=24000:duration=1.5",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=24000:cl=mono:d=0.5",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=24000:duration=1.5",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=24000:cl=mono:d=0.4",
        "-filter_complex",
        "[0:a][1:a][2:a][3:a][4:a]concat=n=5:v=0:a=1[a]",
        "-map",
        "[a]",
        str(raw_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    raw_dur = probe_audio_duration(raw_wav)
    assert raw_dur >= 4.2

    polished_mp3 = tmp_path / "polished.mp3"
    _apply_vocal_polish_ffmpeg(
        raw_wav,
        polished_mp3,
        is_gtts=True,
        gtts_tempo=1.28,
        trim_silence=True,
        vocal_presence_eq=True,
        sample_rate=48000,
    )
    polished_dur = probe_audio_duration(polished_mp3)
    # 3.0s active tone / 1.28 ~= 2.34s + <=0.12s mid pause ~= 2.46s (well below raw 4.3s)
    assert 2.0 <= polished_dur <= 2.9, f"Unexpected polished duration: {polished_dur:.2f}s"


def test_edge_tts_retries_alternate_voice_and_multi_phrase_prosody(tmp_path: Path) -> None:
    out_mp3 = tmp_path / "expressive.mp3"
    calls: list[dict[str, str]] = []

    async def _fake_edge(text: str, output_mp3: Path, voice: str, rate: str, pitch: str = "+5Hz", boundary: str = "SentenceBoundary", **kwargs):
        calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch, "boundary": boundary})
        if voice == "vi-VN-HoaiMyNeural":
            raise RuntimeError("close code 1006: ConnectionClosedBeforeAudio")
        _make_tone_mp3(output_mp3, duration_sec=0.8)
        return [{"type": boundary, "offset": 0.0, "duration": 0.75, "text": text}]

    with (
        patch("src.tts_subtitles._synthesize_edge_tts_async", side_effect=_fake_edge),
        patch("src.tts_subtitles.EDGE_RETRY_BACKOFF_SEC", 0.0),
    ):
        res = synthesize_scene_tts(
            text="Bạn đã thử mẫu này chưa? Hack chân cực đỉnh! Xem ngay nhé.",
            output_mp3=out_mp3,
            voice="vi-VN-HoaiMyNeural",
            rate="+24%",
            pitch="+5Hz",
        )

    assert res["tts_engine"] == "edge-tts"
    assert res["voice"] == "vi-VN-NamMinhNeural"
    assert res["phrase_count"] == 3
    assert out_mp3.exists()
    # First phrase tried HoaiMy twice, then switched and locked to NamMinh for all 3 phrases
    assert [c["voice"] for c in calls[:2]] == ["vi-VN-HoaiMyNeural", "vi-VN-HoaiMyNeural"]
    nam_calls = [c for c in calls if c["voice"] == "vi-VN-NamMinhNeural"]
    assert len(nam_calls) == 3
    assert all(c["boundary"] == "SentenceBoundary" for c in nam_calls)
    assert nam_calls[0]["pitch"] == "+7Hz"  # question boost
    assert nam_calls[1]["pitch"] == "+7Hz"  # exclamation boost
    assert nam_calls[2]["pitch"] == "+5Hz"  # closing statement
    # Boundaries should be shifted cumulatively across the 3 phrases
    assert len(res["boundaries"]) == 3
    assert res["boundaries"][1]["offset"] > res["boundaries"][0]["offset"]
    assert res["boundaries"][2]["offset"] > res["boundaries"][1]["offset"]


def test_default_namminh_retries_hoaimy_on_1006_before_gtts(tmp_path: Path) -> None:
    out_mp3 = tmp_path / "namminh_fallback.mp3"
    calls: list[dict[str, str]] = []

    async def _fake_edge(
        text: str,
        output_mp3: Path,
        voice: str,
        rate: str,
        pitch: str = "+3Hz",
        boundary: str = "SentenceBoundary",
        **kwargs,
    ):
        calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch, "boundary": boundary})
        if voice == "vi-VN-NamMinhNeural":
            raise RuntimeError("close code 1006: ConnectionClosedBeforeAudio")
        _make_tone_mp3(output_mp3, duration_sec=0.8)
        return [{"type": boundary, "offset": 0.0, "duration": 0.75, "text": text}]

    with (
        patch("src.tts_subtitles._synthesize_edge_tts_async", side_effect=_fake_edge),
        patch("src.tts_subtitles.EDGE_RETRY_BACKOFF_SEC", 0.0),
    ):
        res = synthesize_scene_tts(
            text="Áo khoác đứng form siêu đẹp! Xem ngay bốn phối màu nhé.",
            output_mp3=out_mp3,
        )

    assert res["tts_engine"] == "edge-tts"
    assert res["voice"] == "vi-VN-HoaiMyNeural"
    assert out_mp3.exists()
    # First phrase tried default vi-VN-NamMinhNeural twice, then fell back to vi-VN-HoaiMyNeural
    assert [c["voice"] for c in calls[:2]] == ["vi-VN-NamMinhNeural", "vi-VN-NamMinhNeural"]
    hoai_calls = [c for c in calls if c["voice"] == "vi-VN-HoaiMyNeural"]
    assert len(hoai_calls) == 2
    assert hoai_calls[0]["pitch"] == "+5Hz"  # +3Hz base + 2Hz exclamation boost
    assert hoai_calls[1]["pitch"] == "+3Hz"  # closing statement keeps +3Hz base


def test_clamp_audio_duration_clamps_long_hook_and_respects_cap(tmp_path: Path) -> None:
    # 11.2s hook should clamp cleanly <= 9.5s with gentle tempo <= 1.35
    long_mp3 = _make_tone_mp3(tmp_path / "hook_long.mp3", duration_sec=11.2)
    new_dur, tempo = clamp_audio_duration(long_mp3, max_duration_sec=9.5, max_atempo=1.35)
    assert new_dur <= 9.5
    assert 6.0 <= new_dur <= 9.4
    assert 1.15 <= tempo <= 1.35

    # 7.4s hook already within cap should not be modified
    ok_mp3 = _make_tone_mp3(tmp_path / "hook_ok.mp3", duration_sec=7.4)
    same_dur, same_tempo = clamp_audio_duration(ok_mp3, max_duration_sec=9.5, max_atempo=1.35)
    assert same_tempo == 1.0
    assert abs(same_dur - 7.4) < 0.15

    # 15.0s hook must respect the 1.35x atempo ceiling
    huge_mp3 = _make_tone_mp3(tmp_path / "hook_huge.mp3", duration_sec=15.0)
    capped_dur, capped_tempo = clamp_audio_duration(huge_mp3, max_duration_sec=9.5, max_atempo=1.35)
    assert capped_tempo == pytest.approx(1.35)
    assert 10.5 <= capped_dur <= 11.6


def test_red_split_scene1_hook_duration_clamped_in_job_narration(tmp_path: Path) -> None:
    job = {
        "job_id": "test_clamp_hook",
        "style": "red_split_beatdrop",
        "scenes": [
            {
                "id": "scene_01",
                "split_images": ["a.png", "b.png"],
                "narration": "Câu hook mở đầu siêu dài thử nghiệm tự động nén thời lượng xuống dưới chín phẩy năm giây trước khi thả beat cực cháy nhé!",
            },
            {
                "id": "scene_02",
                "image": "c.png",
                "narration": "",
                "duration_sec": 2.2,
                "label": "Wash Xanh Sky",
            },
        ],
    }

    def _fake_long_tts(text: str, output_mp3: Path | str, **kwargs) -> dict:
        mp3 = _make_tone_mp3(Path(output_mp3), duration_sec=11.4)
        return {
            "audio_path": str(mp3),
            "duration": probe_audio_duration(mp3),
            "boundaries": [{"type": "SentenceBoundary", "offset": 0.0, "duration": 11.2, "text": text}],
            "text": text,
            "tts_engine": "gtts",
            "fallback_reason": "simulated",
        }

    with patch("src.tts_subtitles.synthesize_scene_tts", side_effect=_fake_long_tts):
        tl = synthesize_job_narration(job, work_dir=tmp_path / "work")

    s1 = tl["scenes"][0]
    assert s1["hook_clamped"] is True
    assert 1.15 <= s1["hook_clamp_tempo"] <= 1.35
    assert s1["speech_duration"] <= 9.5
    assert 5.0 <= tl["beat_drop_sec"] <= 10.0


