"""Unit tests for src/tts_subtitles.py."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

from src.tts_subtitles import (
    build_scene_cue_events,
    format_ass_timestamp,
    generate_ass_subtitles,
    parse_rate_to_atempo,
    split_vietnamese_phrases,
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

