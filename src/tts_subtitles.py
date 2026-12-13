"""Per-scene Vietnamese TTS synthesis (edge-tts primary + gTTS fallback) and Safe Zone ASS subtitles.

Features:
- Primary: synthesizes each scene's narration individually via edge-tts
  (default vi-VN-HoaiMyNeural, +10%) with short timeouts so websocket errors never hang.
- Automatic fallback: if edge-tts fails (e.g., close code 1006 / Sec-MS-GEC / rate-limit),
  automatically falls back to gTTS (lang="vi") + FFmpeg atempo (e.g., 1.10 for +10%).
- Records active tts_engine ("edge-tts" or "gtts") in timeline.json.
- Measures exact audio duration per scene via ffprobe and pads/concatenates cleanly to 48kHz WAV.
- Generates UTF-8 BOM .ass subtitles strictly inside the TikTok Safe Zone
  (MarginV >= 500, MarginR >= 185, MarginL >= 65) using a verified Vietnamese-safe bold font.
- Handles WordBoundary, SentenceBoundary, and Vietnamese phrase-splitting fallback seamlessly.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import unicodedata
import wave
from pathlib import Path
from typing import Any

import edge_tts
from gtts import gTTS

from src.config import load_config, write_json_atomic

# 100-nanosecond ticks per second (Edge TTS offset/duration unit)
TICKS_PER_SECOND = 10_000_000.0

SAFE_FONT_NAMES = ("Arial", "Segoe UI")


def _run_subprocess(cmd: list[str], error_context: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{error_context} failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return proc


def probe_audio_duration(audio_path: str | Path) -> float:
    """Return exact audio duration in seconds via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    proc = _run_subprocess(cmd, f"ffprobe duration for {audio_path}")
    raw = proc.stdout.strip()
    if not raw:
        raise RuntimeError(f"ffprobe returned empty duration for {audio_path}")
    return float(raw)


def parse_rate_to_atempo(rate: str | None) -> float:
    """Convert edge-tts rate string (e.g. '+10%', '-5%') to FFmpeg atempo factor (0.5..2.0)."""
    if not rate:
        return 1.0
    m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*%\s*", str(rate))
    if not m:
        return 1.0
    pct = float(m.group(1))
    factor = 1.0 + (pct / 100.0)
    return round(max(0.5, min(2.0, factor)), 3)


async def _synthesize_edge_tts_async(
    text: str,
    output_mp3: Path,
    voice: str,
    rate: str,
    pitch: str = "+0Hz",
    volume: str = "+0%",
    boundary: str = "WordBoundary",
    timeout_sec: float = 15.0,
) -> list[dict[str, Any]]:
    """Run edge-tts synthesis with short timeout and capture audio + timing boundary events."""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
        volume=volume,
        pitch=pitch,
        boundary=boundary,
        connect_timeout=8,
        receive_timeout=int(timeout_sec),
        max_retries=1,
        retry_delay=0.5,
    )
    boundaries: list[dict[str, Any]] = []
    audio_bytes = bytearray()

    async def _collect() -> None:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                data = chunk.get("data")
                if data:
                    audio_bytes.extend(data)
            elif ctype in ("WordBoundary", "SentenceBoundary"):
                offset = chunk.get("offset", 0)
                duration = chunk.get("duration", 0)
                btext = unicodedata.normalize("NFC", str(chunk.get("text", "")).strip())
                if btext:
                    boundaries.append(
                        {
                            "type": ctype,
                            "offset": float(offset) / TICKS_PER_SECOND,
                            "duration": max(0.0, float(duration) / TICKS_PER_SECOND),
                            "text": btext,
                        }
                    )

    await asyncio.wait_for(_collect(), timeout=timeout_sec)

    if not audio_bytes:
        raise RuntimeError(f"edge-tts returned no audio bytes for voice={voice}")

    output_mp3.write_bytes(bytes(audio_bytes))
    return boundaries


def _synthesize_gtts_fallback(
    text: str,
    output_mp3: Path,
    rate: str = "+10%",
) -> None:
    """Synthesize Vietnamese speech via gTTS (lang='vi') and apply FFmpeg atempo speed match."""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    atempo = parse_rate_to_atempo(rate)
    raw_mp3 = output_mp3.with_name(f"{output_mp3.stem}_gtts_raw.mp3")

    tts = gTTS(text=text, lang="vi", slow=False)
    tts.save(str(raw_mp3))

    if abs(atempo - 1.0) > 0.005:
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(raw_mp3),
            "-af",
            f"atempo={atempo:.3f}",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(output_mp3),
        ]
        _run_subprocess(cmd, f"gTTS atempo={atempo:.3f} for {output_mp3.name}")
        try:
            raw_mp3.unlink()
        except OSError:
            pass
    else:
        raw_mp3.replace(output_mp3)


def synthesize_scene_tts(
    text: str,
    output_mp3: str | Path,
    voice: str = "vi-VN-HoaiMyNeural",
    rate: str = "+10%",
    pitch: str = "+0Hz",
    volume: str = "+0%",
    prefer_engine: str = "edge-tts",
) -> dict[str, Any]:
    """Synthesize a single scene narration MP3 (edge-tts primary, automatic gTTS fallback)."""
    clean_text = unicodedata.normalize("NFC", text).strip()
    if not clean_text:
        raise ValueError("Scene narration text cannot be empty.")

    out_path = Path(output_mp3)
    boundaries: list[dict[str, Any]] = []
    tts_engine = "edge-tts"
    fallback_reason: str | None = None

    if prefer_engine == "edge-tts":
        try:
            boundaries = asyncio.run(
                _synthesize_edge_tts_async(
                    text=clean_text,
                    output_mp3=out_path,
                    voice=voice,
                    rate=rate,
                    pitch=pitch,
                    volume=volume,
                    boundary="WordBoundary",
                    timeout_sec=15.0,
                )
            )
            tts_engine = "edge-tts"
        except Exception as exc:
            fallback_reason = f"{type(exc).__name__}: {exc}"
            _synthesize_gtts_fallback(clean_text, out_path, rate=rate)
            tts_engine = "gtts"
            boundaries = []
    else:
        _synthesize_gtts_fallback(clean_text, out_path, rate=rate)
        tts_engine = "gtts"
        boundaries = []

    duration = probe_audio_duration(out_path)
    return {
        "audio_path": str(out_path),
        "duration": duration,
        "boundaries": boundaries,
        "text": clean_text,
        "tts_engine": tts_engine,
        "fallback_reason": fallback_reason,
    }


def _wrap_balanced_lines(text: str, max_chars_per_line: int = 24, max_lines: int = 2) -> list[str]:
    """Wrap a short Vietnamese phrase into 1..max_lines balanced lines without breaking words."""
    words = text.split()
    if not words:
        return []
    joined = " ".join(words)
    if len(joined) <= max_chars_per_line or max_lines <= 1:
        return [joined]

    if max_lines == 2 and len(joined) <= max_chars_per_line * 2 + 4:
        best_split = 1
        best_score = float("inf")
        for i in range(1, len(words)):
            l1 = " ".join(words[:i])
            l2 = " ".join(words[i:])
            overflow = max(0, len(l1) - max_chars_per_line) + max(0, len(l2) - max_chars_per_line)
            orphan_penalty = 12 if len(words[i:]) == 1 and len(l2) <= 4 else 0
            balance = abs(len(l1) - len(l2))
            score = overflow * 20 + orphan_penalty + balance
            if score < best_score:
                best_score = score
                best_split = i
        return [" ".join(words[:best_split]), " ".join(words[best_split:])]

    lines: list[str] = []
    current: list[str] = []
    for word in words:
        cand = " ".join(current + [word])
        if current and len(cand) > max_chars_per_line and len(lines) < max_lines - 1:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return lines


def split_vietnamese_phrases(
    text: str,
    max_chars_per_line: int = 24,
    max_lines: int = 2,
) -> list[str]:
    """Split Vietnamese narration into balanced subtitle chunks (each formatted with \\N if 2 lines)."""
    norm = unicodedata.normalize("NFC", text or "").strip()
    if not norm:
        return []

    max_chunk_chars = max(12, max_chars_per_line * max_lines)
    raw_clauses = [
        c.strip()
        for c in re.split(r"(?<=[.!?;:\n])\s+|(?<=,)\s+", norm)
        if c.strip()
    ]

    merged_clauses: list[str] = []
    for clause in raw_clauses:
        if (
            merged_clauses
            and len(clause.split()) <= 2
            and len(merged_clauses[-1]) + 1 + len(clause) <= max_chunk_chars
        ):
            merged_clauses[-1] = f"{merged_clauses[-1]} {clause}"
        else:
            merged_clauses.append(clause)

    chunks: list[str] = []
    for clause in merged_clauses:
        if len(clause) <= max_chunk_chars:
            wrapped = _wrap_balanced_lines(clause, max_chars_per_line, max_lines)
            chunks.append(r"\N".join(wrapped))
            continue

        words = clause.split()
        num_parts = max(2, (len(clause) + max_chunk_chars - 1) // max_chunk_chars)
        target_len = len(clause) / num_parts
        part: list[str] = []
        for idx, word in enumerate(words):
            part.append(word)
            part_str = " ".join(part)
            remaining_words = len(words) - idx - 1
            if (
                remaining_words > 0
                and (len(part_str) >= target_len or len(part_str) >= max_chunk_chars - 4)
                and remaining_words >= 2
            ):
                wrapped = _wrap_balanced_lines(part_str, max_chars_per_line, max_lines)
                chunks.append(r"\N".join(wrapped))
                part = []
        if part:
            wrapped = _wrap_balanced_lines(" ".join(part), max_chars_per_line, max_lines)
            chunks.append(r"\N".join(wrapped))

    return [c for c in chunks if c.strip()]


def _escape_ass_text(text: str) -> str:
    """Escape special ASS braces/backslashes while preserving explicit \\N line breaks."""
    placeholder = "\x00NL\x00"
    escaped = text.replace(r"\N", placeholder)
    escaped = escaped.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
    return escaped.replace(placeholder, r"\N")


def _weight_phrase(phrase: str) -> float:
    plain = phrase.replace(r"\N", " ")
    alnum = re.findall(r"[0-9A-Za-zÀ-ỹà-ỹ]", plain)
    return float(max(2, len(alnum)))


def _distribute_phrases_over_span(
    phrases: list[str],
    start_sec: float,
    end_sec: float,
) -> list[dict[str, Any]]:
    if not phrases:
        return []
    total_dur = max(0.3, end_sec - start_sec)
    weights = [_weight_phrase(p) for p in phrases]
    total_w = sum(weights) or 1.0
    cues: list[dict[str, Any]] = []
    cursor = start_sec
    for idx, (phrase, w) in enumerate(zip(phrases, weights)):
        if idx == len(phrases) - 1:
            cue_end = max(cursor + 0.25, end_sec)
        else:
            cue_end = cursor + total_dur * (w / total_w)
        cues.append(
            {
                "start": round(cursor, 3),
                "end": round(cue_end, 3),
                "text": phrase,
                "words": None,
            }
        )
        cursor = cue_end
    return cues


def build_scene_cue_events(
    narration: str,
    boundaries: list[dict[str, Any]] | None,
    speech_start: float,
    speech_duration: float,
    max_chars_per_line: int = 24,
    max_lines: int = 2,
) -> list[dict[str, Any]]:
    """Build timed subtitle cue dicts from WordBoundary, SentenceBoundary, or phrase fallback."""
    norm_text = unicodedata.normalize("NFC", narration or "").strip()
    if not norm_text or speech_duration <= 0:
        return []

    speech_end = speech_start + speech_duration
    events = boundaries or []
    word_events = [e for e in events if e.get("type") == "WordBoundary" and str(e.get("text", "")).strip()]
    sent_events = [e for e in events if e.get("type") == "SentenceBoundary" and str(e.get("text", "")).strip()]

    max_chunk_chars = max(12, max_chars_per_line * max_lines)
    cues: list[dict[str, Any]] = []

    if len(word_events) >= 2:
        groups: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        for ev in word_events:
            word_txt = str(ev["text"]).strip()
            current_txt = " ".join(str(x["text"]).strip() for x in current)
            cand_txt = f"{current_txt} {word_txt}".strip() if current_txt else word_txt
            ends_punct = bool(re.search(r"[.!?,;:]$", word_txt))

            if current and len(cand_txt) > max_chunk_chars:
                groups.append(current)
                current = [ev]
            else:
                current.append(ev)
                if ends_punct and len(cand_txt) >= max_chars_per_line // 2:
                    groups.append(current)
                    current = []
        if current:
            if groups and len(current) == 1 and len(" ".join(str(x["text"]) for x in groups[-1])) + len(str(current[0]["text"])) + 1 <= max_chunk_chars + 4:
                groups[-1].extend(current)
            else:
                groups.append(current)

        for grp in groups:
            raw_phrase = " ".join(str(x["text"]).strip() for x in grp)
            lines = _wrap_balanced_lines(raw_phrase, max_chars_per_line, max_lines)
            formatted = r"\N".join(lines)

            g_start = speech_start + max(0.0, float(grp[0].get("offset", 0.0)))
            last_ev = grp[-1]
            g_end = speech_start + max(
                float(last_ev.get("offset", 0.0)) + max(0.12, float(last_ev.get("duration", 0.18))),
                g_start - speech_start + 0.25,
            )
            g_end = min(g_end, speech_end + 0.12)

            word_timings = []
            for ev in grp:
                w_dur = max(0.08, float(ev.get("duration", 0.15)))
                word_timings.append(
                    {
                        "text": str(ev["text"]).strip(),
                        "offset": speech_start + float(ev.get("offset", 0.0)),
                        "duration": w_dur,
                    }
                )
            cues.append(
                {
                    "start": round(g_start, 3),
                    "end": round(max(g_start + 0.25, g_end), 3),
                    "text": formatted,
                    "words": word_timings,
                }
            )
    elif len(sent_events) >= 1:
        for idx, ev in enumerate(sent_events):
            s_text = str(ev["text"]).strip()
            s_start = speech_start + max(0.0, float(ev.get("offset", 0.0)))
            ev_dur = float(ev.get("duration", 0.0))
            if ev_dur > 0.1:
                s_end = s_start + ev_dur
            elif idx + 1 < len(sent_events):
                s_end = speech_start + float(sent_events[idx + 1].get("offset", speech_duration))
            else:
                s_end = speech_end
            s_end = min(max(s_start + 0.3, s_end), speech_end + 0.12)
            phrases = split_vietnamese_phrases(s_text, max_chars_per_line, max_lines)
            cues.extend(_distribute_phrases_over_span(phrases, s_start, s_end))
    else:
        phrases = split_vietnamese_phrases(norm_text, max_chars_per_line, max_lines)
        cues = _distribute_phrases_over_span(phrases, speech_start, speech_end)

    cleaned: list[dict[str, Any]] = []
    for cue in cues:
        start = max(speech_start, float(cue["start"]))
        end = max(start + 0.22, float(cue["end"]))
        if cleaned and start < cleaned[-1]["end"]:
            mid = max(cleaned[-1]["start"] + 0.2, start)
            cleaned[-1]["end"] = round(mid, 3)
            start = cleaned[-1]["end"]
            end = max(start + 0.22, end)
        cleaned.append(
            {
                "start": round(start, 3),
                "end": round(min(end, speech_end + 0.15), 3),
                "text": cue["text"],
                "words": cue.get("words"),
            }
        )
    return cleaned


def format_ass_timestamp(seconds: float) -> str:
    """Format seconds into ASS timestamp H:MM:SS.cc."""
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    mins = total_min % 60
    hrs = total_min // 60
    return f"{hrs}:{mins:02d}:{sec:02d}.{cs:02d}"


def _build_ass_dialogue_text(cue: dict[str, Any]) -> str:
    """Build animated ASS text line with subtle pop-in and optional word highlight."""
    anim = r"{\fad(70,70)\fscx96\fscy96\t(0,85,\fscx100\fscy100)}"
    words = cue.get("words")
    text = str(cue.get("text", ""))
    if words and len(words) >= 2:
        lines = text.split(r"\N")
        word_idx = 0
        out_lines: list[str] = []
        for line in lines:
            tokens = line.split()
            rendered_tokens: list[str] = []
            for tok in tokens:
                if word_idx < len(words):
                    dur_cs = max(8, int(round(float(words[word_idx]["duration"]) * 100)))
                    word_idx += 1
                else:
                    dur_cs = 18
                rendered_tokens.append(f"{{\\kf{dur_cs}}}{_escape_ass_text(tok)}")
            out_lines.append(" ".join(rendered_tokens))
        return anim + r"\N".join(out_lines)
    return anim + _escape_ass_text(text)


def generate_ass_subtitles(
    cues: list[dict[str, Any]],
    output_ass: str | Path,
    config: dict[str, Any] | None = None,
) -> Path:
    """Write UTF-8 BOM ASS subtitle file strictly respecting TikTok Safe Zone margins."""
    cfg = config or load_config()
    video_cfg = cfg.get("video", {})
    sub_cfg = cfg.get("subtitles", {})

    play_res_x = int(video_cfg.get("width", 1080))
    play_res_y = int(video_cfg.get("height", 1920))

    font_name = str(sub_cfg.get("font_name", "Arial"))
    if font_name not in SAFE_FONT_NAMES:
        font_name = "Arial"

    font_size = int(sub_cfg.get("font_size", 58))
    # Enforce hard TikTok Safe Zone minimums: MarginL >= 65, MarginR >= 185, MarginV >= 500
    margin_l = max(65, int(sub_cfg.get("margin_l", 70)))
    margin_r = max(185, int(sub_cfg.get("margin_r", 190)))
    margin_v = max(500, int(sub_cfg.get("margin_v", 610)))

    header = "\n".join(
        [
            "[Script Info]",
            "; Generated by TikTokAutoStudio - TikTok Safe Zone Animated Vietnamese Subtitles",
            "ScriptType: v4.00+",
            f"PlayResX: {play_res_x}",
            f"PlayResY: {play_res_y}",
            "WrapStyle: 2",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: TikTokSub,{font_name},{font_size},&H0000E5FF,&H00FFFFFF,&H00121212,&H88000000,-1,0,0,0,100,100,0,0,1,4.5,2.5,2,{margin_l},{margin_r},{margin_v},1",
            f"Style: TikTokPlain,{font_name},{font_size},&H00FFFFFF,&H00FFFFFF,&H00121212,&H88000000,-1,0,0,0,100,100,0,0,1,4.5,2.5,2,{margin_l},{margin_r},{margin_v},1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )

    lines = [header]
    for cue in cues:
        start_ts = format_ass_timestamp(float(cue["start"]))
        end_ts = format_ass_timestamp(float(cue["end"]))
        style = "TikTokSub" if cue.get("words") else "TikTokPlain"
        dialogue_text = _build_ass_dialogue_text(cue)
        lines.append(
            f"Dialogue: 0,{start_ts},{end_ts},{style},,0,0,0,,{dialogue_text}"
        )

    out_path = Path(output_ass)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\n")
    return out_path


def _pad_audio_to_wav(
    input_mp3: Path,
    output_wav: Path,
    pad_before: float,
    target_duration: float,
    sample_rate: int = 48000,
) -> None:
    """Convert MP3 to 48kHz stereo WAV with exact leading delay and padded total duration."""
    delay_ms = max(0, int(round(pad_before * 1000)))
    af = (
        f"aresample={sample_rate},"
        f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"adelay={delay_ms}|{delay_ms},"
        f"apad=whole_dur={target_duration:.3f},"
        f"atrim=duration={target_duration:.3f}"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(input_mp3),
        "-af",
        af,
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        "2",
        str(output_wav),
    ]
    _run_subprocess(cmd, f"pad scene audio {input_mp3.name}")


def _generate_silence_wav(
    output_wav: Path,
    duration: float,
    sample_rate: int = 48000,
) -> Path:
    """Write a clean 48kHz stereo 16-bit PCM silence WAV of exact duration."""
    n_samples = max(1, int(round(duration * sample_rate)))
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00" * (n_samples * 4))
    return output_wav


def _concat_wavs(wav_paths: list[Path], output_wav: Path, sample_rate: int = 48000) -> None:
    """Concatenate per-scene WAV files seamlessly via FFmpeg concat demuxer."""
    list_file = output_wav.parent / "concat_audio.txt"
    entries = []
    for p in wav_paths:
        escaped = str(p.resolve()).replace("\\", "/").replace("'", "'\\''")
        entries.append(f"file '{escaped}'")
    list_file.write_text("\n".join(entries) + "\n", encoding="utf-8")

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_file),
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        "2",
        str(output_wav),
    ]
    _run_subprocess(cmd, "concatenate narration WAVs")


def synthesize_job_narration(
    job: dict[str, Any],
    work_dir: str | Path,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synthesize all scenes via edge-tts (with gTTS fallback), concatenate narration, and build .ass subtitles."""
    cfg = config or load_config()
    tts_cfg = cfg.get("tts", {})
    video_cfg = cfg.get("video", {})
    sub_cfg = cfg.get("subtitles", {})

    voice = str(job.get("voice") or tts_cfg.get("default_voice", "vi-VN-HoaiMyNeural"))
    rate = str(job.get("voice_rate") or tts_cfg.get("voice_rate", "+10%"))
    pitch = str(job.get("voice_pitch") or tts_cfg.get("voice_pitch", "+0Hz"))
    volume = str(job.get("voice_volume") or tts_cfg.get("voice_volume", "+0%"))
    sample_rate = int(video_cfg.get("audio_sample_rate", 48000))
    fps = int(video_cfg.get("fps", 30))
    max_chars_per_line = int(sub_cfg.get("max_chars_per_line", 24))
    max_lines = int(sub_cfg.get("max_lines", 2))

    style = str(job.get("style") or "standard").strip().lower()
    style_opts = job.get("style_options") if isinstance(job.get("style_options"), dict) else {}
    hide_subtitles_in_red_split = bool(style_opts.get("hide_subtitles_in_red_split", True))

    scenes = job.get("scenes") or []
    if not scenes:
        raise ValueError("job.json contains no scenes to synthesize.")

    work = Path(work_dir)
    audio_dir = work / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    timeline_scenes: list[dict[str, Any]] = []
    all_cues: list[dict[str, Any]] = []
    padded_wavs: list[Path] = []
    cursor = 0.0

    preferred_engine = str(job.get("tts_engine") or "edge-tts")
    engines_used: list[str] = []
    fallback_reason: str | None = None

    for idx, scene in enumerate(scenes):
        narration = unicodedata.normalize("NFC", str(scene.get("narration", ""))).strip()
        raw_mp3 = audio_dir / f"scene_{idx + 1:02d}_raw.mp3"
        padded_wav = audio_dir / f"scene_{idx + 1:02d}_padded.wav"

        if not narration:
            raw_dur = scene.get("duration_sec")
            if raw_dur is None and style == "red_split_beatdrop" and idx > 0:
                raw_dur = 2.2
            if raw_dur is None or float(raw_dur) <= 0:
                raise ValueError(
                    f"Scene {idx + 1} has empty narration without a positive 'duration_sec'."
                )
            scene_dur = round(round(float(raw_dur) * fps) / fps, 3)
            _generate_silence_wav(padded_wav, scene_dur, sample_rate=sample_rate)
            padded_wavs.append(padded_wav)
            used_engine = "silence"
            speech_start = cursor
            speech_dur = 0.0
            boundary_count = 0
            scene_cues: list[dict[str, Any]] = []
        else:
            synth = synthesize_scene_tts(
                text=narration,
                output_mp3=raw_mp3,
                voice=voice,
                rate=rate,
                pitch=pitch,
                volume=volume,
                prefer_engine=preferred_engine,
            )
            used_engine = str(synth["tts_engine"])
            engines_used.append(used_engine)
            if synth.get("fallback_reason") and not fallback_reason:
                fallback_reason = str(synth["fallback_reason"])
            # Avoid repeating blocked edge-tts timeouts on subsequent scenes in the same job
            if used_engine == "gtts" and preferred_engine == "edge-tts":
                preferred_engine = "gtts"

            speech_dur = float(synth["duration"])

            pad_before = 0.12 if idx == 0 else 0.18
            pad_after = 0.35 if idx < len(scenes) - 1 else 0.45
            min_scene_dur = float(scene.get("duration_sec") or scene.get("min_duration", 2.0))
            scene_dur = max(min_scene_dur, pad_before + speech_dur + pad_after)
            scene_dur = round(round(scene_dur * fps) / fps, 3)

            _pad_audio_to_wav(raw_mp3, padded_wav, pad_before, scene_dur, sample_rate=sample_rate)
            padded_wavs.append(padded_wav)

            speech_start = cursor + pad_before
            boundary_count = len(synth["boundaries"])
            scene_cues = build_scene_cue_events(
                narration=narration,
                boundaries=synth["boundaries"],
                speech_start=speech_start,
                speech_duration=speech_dur,
                max_chars_per_line=max_chars_per_line,
                max_lines=max_lines,
            )
            if not (style == "red_split_beatdrop" and hide_subtitles_in_red_split and idx == 0):
                all_cues.extend(scene_cues)

        timeline_scenes.append(
            {
                "index": idx,
                "scene_id": scene.get("id", f"scene_{idx + 1}"),
                "image": scene.get("image") or scene.get("image_path") or "",
                "split_images": scene.get("split_images"),
                "label": unicodedata.normalize("NFC", str(scene.get("label", ""))).strip(),
                "narration": narration,
                "cta_arrow": bool(scene.get("cta_arrow", False)),
                "cta_text": scene.get("cta_text", ""),
                "tts_engine": used_engine,
                "start": round(cursor, 3),
                "end": round(cursor + scene_dur, 3),
                "duration": scene_dur,
                "speech_start": round(speech_start, 3),
                "speech_duration": round(speech_dur, 3),
                "boundary_count": boundary_count,
                "cue_count": len(scene_cues),
            }
        )
        cursor += scene_dur

    narration_wav = work / "narration.wav"
    _concat_wavs(padded_wavs, narration_wav, sample_rate=sample_rate)

    ass_path = work / "subtitles.ass"
    generate_ass_subtitles(all_cues, ass_path, config=cfg)

    voiced_engines = [e for e in engines_used if e != "silence"]
    if not voiced_engines:
        active_engine = "none"
    elif all(e == "edge-tts" for e in voiced_engines):
        active_engine = "edge-tts"
    else:
        active_engine = "gtts"

    beat_drop_sec = (
        round(float(timeline_scenes[0]["end"]), 3)
        if style == "red_split_beatdrop" and len(timeline_scenes) >= 2
        else None
    )
    timeline = {
        "style": style,
        "beat_drop_sec": beat_drop_sec,
        "tts_engine": active_engine,
        "tts_fallback_reason": fallback_reason,
        "voice": voice,
        "rate": rate,
        "total_duration": round(cursor, 3),
        "narration_wav": str(narration_wav),
        "subtitles_ass": str(ass_path),
        "scene_count": len(timeline_scenes),
        "cue_count": len(all_cues),
        "scenes": timeline_scenes,
    }
    write_json_atomic(work / "timeline.json", timeline)
    return timeline
