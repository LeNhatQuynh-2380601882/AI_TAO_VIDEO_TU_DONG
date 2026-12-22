"""Per-scene Vietnamese TTS synthesis (edge-tts primary + gTTS fallback) and Safe Zone ASS subtitles.

Features:
- Primary: synthesizes each scene's narration via edge-tts (default vi-VN-NamMinhNeural,
  +24% rate, +3Hz pitch) with SentenceBoundary, clean fast retries (up to 2 attempts/voice,
  0.5s backoff, connect_timeout=8, receive_timeout=20), and automatic alternate voice
  fallback (vi-VN-HoaiMyNeural) before falling back to gTTS.
- Phrase-level expressive intonation ("nhấn nhá"): splits narration on natural sentence/clause
  boundaries (`.`, `!`, `?`, `—`) and synthesizes each phrase with lively prosody variation
  (brighter +2Hz pitch & crisp pace on questions/exclamations) separated by crisp 0.07s
  micro-pauses.
- Unified vocal polish FFmpeg chain applied to BOTH edge-tts and gTTS audio:
  * gTTS fallback: energetic tempo (`atempo=1.28` default) + subtle +4% pitch lift
    (`aresample=48000,asetrate=49920,aresample=48000,atempo=1/1.04`).
  * Tight silence trimming (leading/trailing dead air & long mid-sentence pauses > 0.12s).
  * Crisp TikTok vocal presence EQ (`highpass=f=95`, 3.2kHz presence boost, light compression).
- Hook duration clamping for `red_split_beatdrop` Scene 1: if Scene 1 narration exceeds
  `hook_max_duration_sec` (default 9.5s), applies a gentle additional `atempo` (capped at
  1.35x) so the beat drops cleanly within the 5-10 second TikTok curiosity window.
- Records active tts_engine ("edge-tts" or "gtts") in timeline.json.
- Measures exact audio duration per scene via ffprobe and pads/concatenates cleanly to 48kHz WAV.
- Generates UTF-8 BOM .ass subtitles strictly inside the TikTok Safe Zone
  (MarginV >= 500, MarginR >= 185, MarginL >= 65) using a verified Vietnamese-safe bold font.
- Handles WordBoundary, SentenceBoundary, and Vietnamese phrase-splitting fallback seamlessly.
"""

from __future__ import annotations

import asyncio
import math
import re
import shutil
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

DEFAULT_VOICE = "vi-VN-NamMinhNeural"
DEFAULT_VOICE_RATE = "+24%"
DEFAULT_VOICE_PITCH = "+3Hz"
DEFAULT_VOICE_VOLUME = "+0%"
DEFAULT_GTTS_TEMPO = 1.28
DEFAULT_GTTS_PITCH_FACTOR = 1.04
DEFAULT_HOOK_MAX_DURATION_SEC = 9.5
DEFAULT_OPENING_LEAD_SEC = 0.02
HOOK_CLAMP_MAX_ATEMPO = 1.35
PHRASE_MICRO_PAUSE_SEC = 0.07
EDGE_CONNECT_TIMEOUT_SEC = 8
EDGE_RECEIVE_TIMEOUT_SEC = 20
EDGE_MAX_ATTEMPTS_PER_VOICE = 2
EDGE_RETRY_BACKOFF_SEC = 0.5
EDGE_VI_ALTERNATE_VOICES = ("vi-VN-NamMinhNeural", "vi-VN-HoaiMyNeural")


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


def _parse_signed_int(value: str | None, suffix: str, default: int = 0) -> int:
    """Parse signed integer prosody strings like '+24%' or '+5Hz'."""
    if not value:
        return default
    pattern = rf"\s*([+-]?\d+(?:\.\d+)?)\s*{re.escape(suffix)}\s*"
    m = re.fullmatch(pattern, str(value), flags=re.IGNORECASE)
    if not m:
        return default
    return int(round(float(m.group(1))))


def _build_atempo_filters(factor: float) -> list[str]:
    """Split a tempo factor into FFmpeg-safe chained atempo filters within [0.5, 2.0]."""
    remaining = max(0.25, min(4.0, float(factor)))
    if abs(remaining - 1.0) <= 0.002:
        return []
    filters: list[str] = []
    while remaining > 2.0:
        filters.append("atempo=2.000")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.500")
        remaining /= 0.5
    if abs(remaining - 1.0) > 0.002:
        filters.append(f"atempo={remaining:.4f}")
    return filters


def split_expressive_phrases(text: str) -> list[str]:
    """Split Vietnamese narration into natural short sentences/clauses on `.`, `!`, `?`, `—`."""
    norm = unicodedata.normalize("NFC", text or "").strip()
    if not norm:
        return []

    raw_parts = re.split(r"(?<=[.!?])\s+|\s*—\s*", norm)
    phrases: list[str] = []
    for part in raw_parts:
        cleaned = re.sub(r"\s+", " ", part).strip()
        if not cleaned or not re.search(r"[0-9A-Za-zÀ-ỹà-ỹ]", cleaned):
            continue
        # Avoid tiny non-expressive 1-word fragments without terminal punctuation
        if (
            phrases
            and len(cleaned.split()) == 1
            and not cleaned.endswith(("!", "?"))
            and not phrases[-1].endswith((".", "!", "?"))
        ):
            phrases[-1] = f"{phrases[-1]} {cleaned}"
        else:
            phrases.append(cleaned)

    return phrases or [norm]


def compute_phrase_prosody(
    phrase: str,
    base_rate: str = DEFAULT_VOICE_RATE,
    base_pitch: str = DEFAULT_VOICE_PITCH,
    phrase_index: int = 0,
    total_phrases: int = 1,
) -> dict[str, str]:
    """Compute lively phrase-level prosody ('nhấn nhá') for energetic TikTok Vietnamese delivery."""
    rate_pct = _parse_signed_int(base_rate, "%", default=24)
    pitch_hz = _parse_signed_int(base_pitch, "Hz", default=3)
    stripped = (phrase or "").rstrip()

    if stripped.endswith("?"):
        pitch_hz += 2
        rate_pct += 2
        tone = "question"
    elif stripped.endswith("!"):
        pitch_hz += 2
        rate_pct += 3
        tone = "exclamation"
    elif phrase_index == 0 and total_phrases > 1:
        pitch_hz += 1
        rate_pct += 1
        tone = "hook_lead"
    elif phrase_index == total_phrases - 1 and total_phrases > 1:
        rate_pct += 1
        tone = "closing"
    elif total_phrases > 2:
        pitch_hz += 1 if phrase_index % 2 == 1 else -1
        tone = "statement"
    else:
        tone = "neutral"

    rate_pct = max(-50, min(60, rate_pct))
    pitch_hz = max(-20, min(25, pitch_hz))
    return {
        "rate": f"{rate_pct:+d}%",
        "pitch": f"{pitch_hz:+d}Hz",
        "tone": tone,
    }


def build_vocal_polish_filter_chain(
    is_gtts: bool = False,
    gtts_tempo: float = DEFAULT_GTTS_TEMPO,
    gtts_pitch_factor: float = DEFAULT_GTTS_PITCH_FACTOR,
    trim_silence: bool = True,
    vocal_presence_eq: bool = True,
    sample_rate: int = 48000,
) -> str:
    """Build the unified FFmpeg vocal polish filter chain for edge-tts and gTTS audio."""
    filters: list[str] = [f"aresample={sample_rate}"]

    if is_gtts:
        if abs(gtts_pitch_factor - 1.0) > 0.001:
            lifted_rate = int(round(sample_rate * gtts_pitch_factor))
            filters.append(f"asetrate={lifted_rate}")
            filters.append(f"aresample={sample_rate}")
            filters.append(f"atempo={1.0 / gtts_pitch_factor:.6f}")
        filters.extend(_build_atempo_filters(gtts_tempo))

    if trim_silence:
        # Remove leading dead air and tighten long mid-sentence pauses (> 0.12s) without clipping syllables
        filters.append(
            "silenceremove=start_periods=1:start_silence=0.03:start_threshold=-40dB"
            ":stop_periods=-1:stop_duration=0.12:stop_threshold=-40dB"
        )
        # Cleanly remove trailing dead air
        filters.append("areverse")
        filters.append("silenceremove=start_periods=1:start_silence=0.03:start_threshold=-40dB")
        filters.append("areverse")

    if vocal_presence_eq:
        filters.append("highpass=f=95")
        filters.append("equalizer=f=3200:t=q:w=1.2:g=3.0")
        filters.append("acompressor=threshold=-18dB:ratio=3:attack=5:release=60")

    return ",".join(filters)


def _apply_vocal_polish_ffmpeg(
    input_audio: Path,
    output_mp3: Path,
    is_gtts: bool = False,
    gtts_tempo: float = DEFAULT_GTTS_TEMPO,
    gtts_pitch_factor: float = DEFAULT_GTTS_PITCH_FACTOR,
    trim_silence: bool = True,
    vocal_presence_eq: bool = True,
    sample_rate: int = 48000,
) -> None:
    """Run the vocal polish FFmpeg chain on input_audio and write polished MP3 to output_mp3."""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    if not is_gtts and not trim_silence and not vocal_presence_eq and input_audio.suffix.lower() == ".mp3":
        if input_audio.resolve() != output_mp3.resolve():
            shutil.copyfile(input_audio, output_mp3)
        return

    af = build_vocal_polish_filter_chain(
        is_gtts=is_gtts,
        gtts_tempo=gtts_tempo,
        gtts_pitch_factor=gtts_pitch_factor,
        trim_silence=trim_silence,
        vocal_presence_eq=vocal_presence_eq,
        sample_rate=sample_rate,
    )
    target = output_mp3
    inplace = input_audio.resolve() == output_mp3.resolve()
    if inplace:
        target = output_mp3.with_name(f"{output_mp3.stem}_polished_tmp.mp3")

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(input_audio),
        "-af",
        af,
        "-c:a",
        "libmp3lame",
        "-ar",
        str(sample_rate),
        "-b:a",
        "192k",
        str(target),
    ]
    _run_subprocess(cmd, f"vocal polish for {output_mp3.name}")

    # Defensive guard: if silence trimming stripped an unusually quiet clip to ~0s, re-run without trim
    if trim_silence and probe_audio_duration(target) < 0.05:
        af_no_trim = build_vocal_polish_filter_chain(
            is_gtts=is_gtts,
            gtts_tempo=gtts_tempo,
            gtts_pitch_factor=gtts_pitch_factor,
            trim_silence=False,
            vocal_presence_eq=vocal_presence_eq,
            sample_rate=sample_rate,
        )
        cmd[cmd.index("-af") + 1] = af_no_trim
        _run_subprocess(cmd, f"vocal polish (no-trim fallback) for {output_mp3.name}")

    if inplace:
        target.replace(output_mp3)


def clamp_audio_duration(
    audio_path: str | Path,
    max_duration_sec: float = DEFAULT_HOOK_MAX_DURATION_SEC,
    max_atempo: float = HOOK_CLAMP_MAX_ATEMPO,
    sample_rate: int = 48000,
) -> tuple[float, float]:
    """If audio exceeds max_duration_sec, gently speed up via atempo (capped at max_atempo).

    Returns (new_duration_sec, applied_atempo).
    """
    path = Path(audio_path)
    current_dur = probe_audio_duration(path)
    if max_duration_sec <= 0 or current_dur <= max_duration_sec:
        return current_dur, 1.0

    # Target slightly under max_duration_sec (~9.1s for 9.5s cap) for crisp beat-drop headroom
    target_dur = max(0.5, min(max_duration_sec - 0.15, max_duration_sec * 0.96))
    needed_tempo = current_dur / target_dur
    applied_tempo = round(min(max_atempo, max(1.01, needed_tempo)), 4)

    af = ",".join(_build_atempo_filters(applied_tempo))
    tmp_out = path.with_name(f"{path.stem}_clamped{path.suffix}")
    codec_args = (
        ["-c:a", "pcm_s16le", "-ar", str(sample_rate)]
        if path.suffix.lower() == ".wav"
        else ["-c:a", "libmp3lame", "-ar", str(sample_rate), "-b:a", "192k"]
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-af",
        af,
        *codec_args,
        str(tmp_out),
    ]
    _run_subprocess(cmd, f"clamp hook duration ({current_dur:.2f}s -> <={max_duration_sec:.2f}s)")
    tmp_out.replace(path)
    new_dur = probe_audio_duration(path)
    return new_dur, applied_tempo


def _scale_boundaries(boundaries: list[dict[str, Any]], scale_factor: float) -> None:
    """Rescale boundary offset/duration timestamps in place after tempo adjustment."""
    if not boundaries or abs(scale_factor - 1.0) <= 1e-4:
        return
    for ev in boundaries:
        ev["offset"] = round(float(ev.get("offset", 0.0)) * scale_factor, 4)
        ev["duration"] = round(max(0.0, float(ev.get("duration", 0.0)) * scale_factor), 4)


def _candidate_edge_voices(primary_voice: str) -> list[str]:
    """Return ordered edge-tts voice candidates, adding alternate Vietnamese voice fallback."""
    voices: list[str] = [primary_voice]
    if primary_voice.lower().startswith("vi-"):
        for alt in EDGE_VI_ALTERNATE_VOICES:
            if alt not in voices:
                voices.append(alt)
    return voices


async def _synthesize_edge_tts_async(
    text: str,
    output_mp3: Path,
    voice: str,
    rate: str,
    pitch: str = DEFAULT_VOICE_PITCH,
    volume: str = DEFAULT_VOICE_VOLUME,
    boundary: str = "SentenceBoundary",
    connect_timeout: int = EDGE_CONNECT_TIMEOUT_SEC,
    receive_timeout: int = EDGE_RECEIVE_TIMEOUT_SEC,
    timeout_sec: float | None = None,
) -> list[dict[str, Any]]:
    """Run edge-tts synthesis with short timeouts and SentenceBoundary to avoid 1006 hangs."""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
        volume=volume,
        pitch=pitch,
        boundary=boundary,
        connect_timeout=connect_timeout,
        receive_timeout=receive_timeout,
        max_retries=0,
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

    overall_timeout = (
        float(timeout_sec)
        if timeout_sec is not None
        else float(connect_timeout + receive_timeout)
    )
    await asyncio.wait_for(_collect(), timeout=overall_timeout)

    if not audio_bytes:
        raise RuntimeError(f"edge-tts returned no audio bytes for voice={voice}")

    output_mp3.write_bytes(bytes(audio_bytes))
    return boundaries


async def _synthesize_edge_phrase_with_retry(
    text: str,
    output_mp3: Path,
    voices: list[str],
    rate: str,
    pitch: str,
    volume: str,
    boundary: str = "SentenceBoundary",
    max_attempts_per_voice: int = EDGE_MAX_ATTEMPTS_PER_VOICE,
    backoff_sec: float | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Try edge-tts with up to 2 fast retries per voice (0.5s backoff) across candidate voices."""
    sleep_sec = EDGE_RETRY_BACKOFF_SEC if backoff_sec is None else backoff_sec
    last_exc: Exception | None = None
    for v_idx, cand_voice in enumerate(voices):
        for attempt in range(max_attempts_per_voice):
            try:
                boundaries = await _synthesize_edge_tts_async(
                    text=text,
                    output_mp3=output_mp3,
                    voice=cand_voice,
                    rate=rate,
                    pitch=pitch,
                    volume=volume,
                    boundary=boundary,
                    connect_timeout=EDGE_CONNECT_TIMEOUT_SEC,
                    receive_timeout=EDGE_RECEIVE_TIMEOUT_SEC,
                )
                return cand_voice, boundaries
            except Exception as exc:
                last_exc = exc
                is_last = v_idx == len(voices) - 1 and attempt == max_attempts_per_voice - 1
                if not is_last and sleep_sec > 0:
                    await asyncio.sleep(sleep_sec)
    assert last_exc is not None
    raise last_exc


def _decode_phrase_mp3_to_wav(
    input_mp3: Path,
    output_wav: Path,
    trim_edges: bool = True,
    sample_rate: int = 48000,
) -> float:
    """Decode a phrase MP3 to 48kHz stereo WAV with optional light dead-air trim."""
    base_af = f"aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo"
    af = (
        f"{base_af},"
        "silenceremove=start_periods=1:start_silence=0.02:start_threshold=-42dB,"
        "areverse,"
        "silenceremove=start_periods=1:start_silence=0.02:start_threshold=-42dB,"
        "areverse"
        if trim_edges
        else base_af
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
    _run_subprocess(cmd, f"decode phrase {input_mp3.name} to WAV")
    dur = probe_audio_duration(output_wav)
    if trim_edges and dur < 0.04:
        cmd[cmd.index("-af") + 1] = base_af
        _run_subprocess(cmd, f"decode phrase {input_mp3.name} to WAV (no-trim)")
        dur = probe_audio_duration(output_wav)
    return dur


async def _synthesize_edge_expressive_async(
    text: str,
    output_mp3: Path,
    voice: str,
    rate: str,
    pitch: str,
    volume: str,
    trim_silence: bool = True,
    vocal_presence_eq: bool = True,
    sample_rate: int = 48000,
    micro_pause_sec: float = PHRASE_MICRO_PAUSE_SEC,
    max_attempts_per_voice: int = EDGE_MAX_ATTEMPTS_PER_VOICE,
    backoff_sec: float | None = None,
) -> tuple[str, list[dict[str, Any]], int]:
    """Synthesize a scene with phrase-level expressive prosody, 0.07s micro-pauses, and vocal polish."""
    phrases = split_expressive_phrases(text)
    candidate_voices = _candidate_edge_voices(voice)
    tmp_dir = output_mp3.parent / f".{output_mp3.stem}_edge_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        if len(phrases) == 1:
            prosody = compute_phrase_prosody(
                phrases[0],
                base_rate=rate,
                base_pitch=pitch,
                phrase_index=0,
                total_phrases=1,
            )
            raw_mp3 = tmp_dir / "phrase_00.mp3"
            used_voice, boundaries = await _synthesize_edge_phrase_with_retry(
                text=phrases[0],
                output_mp3=raw_mp3,
                voices=candidate_voices,
                rate=prosody["rate"],
                pitch=prosody["pitch"],
                volume=volume,
                boundary="SentenceBoundary",
                max_attempts_per_voice=max_attempts_per_voice,
                backoff_sec=backoff_sec,
            )
            _apply_vocal_polish_ffmpeg(
                raw_mp3,
                output_mp3,
                is_gtts=False,
                trim_silence=trim_silence,
                vocal_presence_eq=vocal_presence_eq,
                sample_rate=sample_rate,
            )
            return used_voice, boundaries, 1

        locked_voice: str | None = None
        wav_parts: list[Path] = []
        merged_boundaries: list[dict[str, Any]] = []
        cumulative_offset = 0.0

        for idx, phrase in enumerate(phrases):
            prosody = compute_phrase_prosody(
                phrase,
                base_rate=rate,
                base_pitch=pitch,
                phrase_index=idx,
                total_phrases=len(phrases),
            )
            phrase_mp3 = tmp_dir / f"phrase_{idx:02d}.mp3"
            phrase_wav = tmp_dir / f"phrase_{idx:02d}.wav"
            voices_for_phrase = [locked_voice] if locked_voice else candidate_voices

            used_voice, p_boundaries = await _synthesize_edge_phrase_with_retry(
                text=phrase,
                output_mp3=phrase_mp3,
                voices=voices_for_phrase,
                rate=prosody["rate"],
                pitch=prosody["pitch"],
                volume=volume,
                boundary="SentenceBoundary",
                max_attempts_per_voice=max_attempts_per_voice,
                backoff_sec=backoff_sec,
            )
            if locked_voice is None:
                locked_voice = used_voice

            p_dur = _decode_phrase_mp3_to_wav(
                phrase_mp3,
                phrase_wav,
                trim_edges=trim_silence,
                sample_rate=sample_rate,
            )
            for ev in p_boundaries:
                merged_boundaries.append(
                    {
                        "type": ev["type"],
                        "offset": round(cumulative_offset + float(ev.get("offset", 0.0)), 4),
                        "duration": round(max(0.0, float(ev.get("duration", 0.0))), 4),
                        "text": ev["text"],
                    }
                )
            wav_parts.append(phrase_wav)
            cumulative_offset += p_dur

            if idx < len(phrases) - 1 and micro_pause_sec > 0:
                pause_wav = tmp_dir / f"pause_{idx:02d}.wav"
                _generate_silence_wav(pause_wav, micro_pause_sec, sample_rate=sample_rate)
                wav_parts.append(pause_wav)
                cumulative_offset += micro_pause_sec

        merged_wav = tmp_dir / "merged.wav"
        _concat_wavs(wav_parts, merged_wav, sample_rate=sample_rate)
        _apply_vocal_polish_ffmpeg(
            merged_wav,
            output_mp3,
            is_gtts=False,
            trim_silence=trim_silence,
            vocal_presence_eq=vocal_presence_eq,
            sample_rate=sample_rate,
        )
        return locked_voice or voice, merged_boundaries, len(phrases)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _synthesize_gtts_fallback(
    text: str,
    output_mp3: Path,
    rate: str = DEFAULT_VOICE_RATE,
    gtts_tempo: float | None = None,
    trim_silence: bool = True,
    vocal_presence_eq: bool = True,
    sample_rate: int = 48000,
) -> None:
    """Synthesize Vietnamese speech via gTTS (lang='vi') and apply tempo, pitch lift, trim & EQ polish."""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    if gtts_tempo is not None:
        effective_tempo = round(max(0.5, min(2.0, float(gtts_tempo))), 3)
    elif rate == DEFAULT_VOICE_RATE:
        effective_tempo = DEFAULT_GTTS_TEMPO
    else:
        effective_tempo = parse_rate_to_atempo(rate)

    raw_mp3 = output_mp3.with_name(f"{output_mp3.stem}_gtts_raw.mp3")
    try:
        tts = gTTS(text=text, lang="vi", slow=False)
        tts.save(str(raw_mp3))
        _apply_vocal_polish_ffmpeg(
            raw_mp3,
            output_mp3,
            is_gtts=True,
            gtts_tempo=effective_tempo,
            gtts_pitch_factor=DEFAULT_GTTS_PITCH_FACTOR,
            trim_silence=trim_silence,
            vocal_presence_eq=vocal_presence_eq,
            sample_rate=sample_rate,
        )
    finally:
        if raw_mp3.exists():
            try:
                raw_mp3.unlink()
            except OSError:
                pass


def synthesize_scene_tts(
    text: str,
    output_mp3: str | Path,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_VOICE_RATE,
    pitch: str = DEFAULT_VOICE_PITCH,
    volume: str = DEFAULT_VOICE_VOLUME,
    prefer_engine: str = "edge-tts",
    gtts_tempo: float | None = None,
    trim_silence: bool = True,
    vocal_presence_eq: bool = True,
    sample_rate: int = 48000,
    max_duration_sec: float | None = None,
) -> dict[str, Any]:
    """Synthesize a single scene narration MP3 (edge-tts primary with expressive prosody, automatic gTTS fallback)."""
    clean_text = unicodedata.normalize("NFC", text).strip()
    if not clean_text:
        raise ValueError("Scene narration text cannot be empty.")

    out_path = Path(output_mp3)
    boundaries: list[dict[str, Any]] = []
    tts_engine = "edge-tts"
    used_voice = voice
    phrase_count = len(split_expressive_phrases(clean_text))
    fallback_reason: str | None = None

    def _run_gtts() -> None:
        # Preserve 3-arg call signature when optional polish args are at defaults for backward-compatible mocks
        if (
            gtts_tempo is None
            and trim_silence is True
            and vocal_presence_eq is True
            and sample_rate == 48000
        ):
            _synthesize_gtts_fallback(clean_text, out_path, rate=rate)
        else:
            _synthesize_gtts_fallback(
                clean_text,
                out_path,
                rate=rate,
                gtts_tempo=gtts_tempo,
                trim_silence=trim_silence,
                vocal_presence_eq=vocal_presence_eq,
                sample_rate=sample_rate,
            )

    if prefer_engine == "edge-tts":
        try:
            used_voice, boundaries, phrase_count = asyncio.run(
                _synthesize_edge_expressive_async(
                    text=clean_text,
                    output_mp3=out_path,
                    voice=voice,
                    rate=rate,
                    pitch=pitch,
                    volume=volume,
                    trim_silence=trim_silence,
                    vocal_presence_eq=vocal_presence_eq,
                    sample_rate=sample_rate,
                )
            )
            tts_engine = "edge-tts"
        except Exception as exc:
            fallback_reason = f"{type(exc).__name__}: {exc}"
            _run_gtts()
            tts_engine = "gtts"
            used_voice = "gtts-vi"
            boundaries = []
    else:
        _run_gtts()
        tts_engine = "gtts"
        used_voice = "gtts-vi"
        boundaries = []

    duration = probe_audio_duration(out_path)
    hook_clamped = False
    hook_clamp_tempo = 1.0
    if max_duration_sec is not None and duration > max_duration_sec:
        duration, hook_clamp_tempo = clamp_audio_duration(
            out_path,
            max_duration_sec=max_duration_sec,
            max_atempo=HOOK_CLAMP_MAX_ATEMPO,
            sample_rate=sample_rate,
        )
        if hook_clamp_tempo > 1.0:
            hook_clamped = True
            _scale_boundaries(boundaries, 1.0 / hook_clamp_tempo)

    return {
        "audio_path": str(out_path),
        "duration": duration,
        "boundaries": boundaries,
        "text": clean_text,
        "tts_engine": tts_engine,
        "voice": used_voice,
        "phrase_count": phrase_count,
        "hook_clamped": hook_clamped,
        "hook_clamp_tempo": hook_clamp_tempo,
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

    voice = str(job.get("voice") or tts_cfg.get("default_voice", DEFAULT_VOICE))
    rate = str(job.get("voice_rate") or tts_cfg.get("voice_rate", DEFAULT_VOICE_RATE))
    pitch = str(job.get("voice_pitch") or tts_cfg.get("voice_pitch", DEFAULT_VOICE_PITCH))
    volume = str(job.get("voice_volume") or tts_cfg.get("voice_volume", DEFAULT_VOICE_VOLUME))
    gtts_tempo = float(job.get("gtts_tempo") or tts_cfg.get("gtts_tempo", DEFAULT_GTTS_TEMPO))
    trim_silence = bool(
        job["trim_silence"] if "trim_silence" in job else tts_cfg.get("trim_silence", True)
    )
    vocal_presence_eq = bool(
        job["vocal_presence_eq"]
        if "vocal_presence_eq" in job
        else tts_cfg.get("vocal_presence_eq", True)
    )
    sample_rate = int(video_cfg.get("audio_sample_rate", 48000))
    fps = int(video_cfg.get("fps", 30))
    max_chars_per_line = int(sub_cfg.get("max_chars_per_line", 24))
    max_lines = int(sub_cfg.get("max_lines", 2))

    style = str(job.get("style") or "standard").strip().lower()
    is_red_split = style == "red_split_beatdrop"
    is_gradient_hero = style == "gradient_hero_beatdrop"
    is_beatdrop_preset = is_red_split or is_gradient_hero
    style_opts = job.get("style_options") if isinstance(job.get("style_options"), dict) else {}
    hide_subtitles_in_red_split = bool(style_opts.get("hide_subtitles_in_red_split", True))
    hide_subtitles_in_gradient_hero = bool(style_opts.get("hide_subtitles_in_scene1", True))
    raw_explicit_hook_max = (
        job["hook_max_duration_sec"]
        if job.get("hook_max_duration_sec") is not None
        else style_opts.get("hook_max_duration_sec")
    )
    explicit_hook_max = float(raw_explicit_hook_max) if raw_explicit_hook_max is not None else None
    hook_max_duration_sec = (
        explicit_hook_max
        if explicit_hook_max is not None
        else float(tts_cfg.get("hook_max_duration_sec", DEFAULT_HOOK_MAX_DURATION_SEC))
    )
    raw_opening_lead = (
        job["opening_lead_sec"]
        if "opening_lead_sec" in job and job["opening_lead_sec"] is not None
        else tts_cfg.get("opening_lead_sec", DEFAULT_OPENING_LEAD_SEC)
    )
    opening_lead_sec = round(max(0.0, float(raw_opening_lead)), 4)

    scenes = job.get("scenes") or []
    if not scenes:
        raise ValueError("job.json contains no scenes to synthesize.")

    only_scene1_narrated_input = (
        len(scenes) >= 2
        and bool(unicodedata.normalize("NFC", str(scenes[0].get("narration", ""))).strip())
        and all(
            not unicodedata.normalize("NFC", str(sc.get("narration", ""))).strip()
            for sc in scenes[1:]
        )
    )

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
            if raw_dur is None and is_beatdrop_preset and idx > 0:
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
            hook_clamped = False
            hook_clamp_tempo = 1.0
        else:
            synth = synthesize_scene_tts(
                text=narration,
                output_mp3=raw_mp3,
                voice=voice,
                rate=rate,
                pitch=pitch,
                volume=volume,
                prefer_engine=preferred_engine,
                gtts_tempo=gtts_tempo,
                trim_silence=trim_silence,
                vocal_presence_eq=vocal_presence_eq,
                sample_rate=sample_rate,
            )
            used_engine = str(synth["tts_engine"])
            engines_used.append(used_engine)
            if synth.get("fallback_reason") and not fallback_reason:
                fallback_reason = str(synth["fallback_reason"])
            # Avoid repeating blocked edge-tts timeouts on subsequent scenes in the same job
            if used_engine == "gtts" and preferred_engine == "edge-tts":
                preferred_engine = "gtts"

            speech_dur = float(synth["duration"])
            scene_boundaries = list(synth["boundaries"])
            hook_clamped = bool(synth.get("hook_clamped", False))
            hook_clamp_tempo = float(synth.get("hook_clamp_tempo", 1.0))

            pad_before = opening_lead_sec if idx == 0 else 0.18
            should_clamp_hook = idx == 0 and (
                explicit_hook_max is not None
                or is_beatdrop_preset
                or only_scene1_narrated_input
            )
            min_tail_pad = 0.12

            # Clamp Scene 1 hook audio cleanly within hook_max_duration_sec when applicable
            if should_clamp_hook and hook_max_duration_sec > 0:
                max_speech_dur = max(0.5, hook_max_duration_sec - pad_before - min_tail_pad)
                if speech_dur > max_speech_dur:
                    speech_dur, clamp_tempo = clamp_audio_duration(
                        raw_mp3,
                        max_duration_sec=max_speech_dur,
                        max_atempo=HOOK_CLAMP_MAX_ATEMPO,
                        sample_rate=sample_rate,
                    )
                    if clamp_tempo > 1.0:
                        hook_clamped = True
                        hook_clamp_tempo = round(hook_clamp_tempo * clamp_tempo, 3)
                        _scale_boundaries(scene_boundaries, 1.0 / clamp_tempo)

            pad_after = 0.35 if idx < len(scenes) - 1 else 0.45
            if (
                should_clamp_hook
                and hook_max_duration_sec > 0
                and pad_before + speech_dur + pad_after > hook_max_duration_sec
            ):
                pad_after = max(min_tail_pad, hook_max_duration_sec - pad_before - speech_dur)

            default_min_dur = (
                min(2.0, hook_max_duration_sec)
                if should_clamp_hook and hook_max_duration_sec > 0
                else 2.0
            )
            min_scene_dur = float(scene.get("duration_sec") or scene.get("min_duration", default_min_dur))
            raw_scene_dur = max(min_scene_dur, pad_before + speech_dur + pad_after)
            if (
                should_clamp_hook
                and hook_max_duration_sec > 0
                and raw_scene_dur <= hook_max_duration_sec + 1e-4
            ):
                max_frames = max(1, int(math.floor(hook_max_duration_sec * fps + 1e-9)))
                frames = min(max_frames, max(1, int(round(raw_scene_dur * fps))))
                scene_dur = round(frames / fps, 3)
            else:
                scene_dur = round(round(raw_scene_dur * fps) / fps, 3)

            _pad_audio_to_wav(raw_mp3, padded_wav, pad_before, scene_dur, sample_rate=sample_rate)
            padded_wavs.append(padded_wav)

            speech_start = cursor + pad_before
            scene_end = round(cursor + scene_dur, 3)
            boundary_count = len(scene_boundaries)
            scene_cues = build_scene_cue_events(
                narration=narration,
                boundaries=scene_boundaries,
                speech_start=speech_start,
                speech_duration=speech_dur,
                max_chars_per_line=max_chars_per_line,
                max_lines=max_lines,
            )
            # Keep cues strictly inside this scene's time window (never bleed into silent music showcase)
            for cue in scene_cues:
                if float(cue["end"]) > scene_end:
                    cue["end"] = round(max(float(cue["start"]) + 0.1, scene_end), 3)
            suppress_scene1_subs = idx == 0 and (
                (is_red_split and hide_subtitles_in_red_split)
                or (is_gradient_hero and hide_subtitles_in_gradient_hero)
            )
            if not suppress_scene1_subs:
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
                "hook_clamped": hook_clamped,
                "hook_clamp_tempo": hook_clamp_tempo,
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

    only_scene1_narrated = (
        len(timeline_scenes) >= 2
        and bool(timeline_scenes[0]["narration"])
        and all(not sc["narration"] for sc in timeline_scenes[1:])
    )
    beat_drop_sec = (
        round(float(timeline_scenes[0]["end"]), 3)
        if len(timeline_scenes) >= 2 and (is_beatdrop_preset or only_scene1_narrated)
        else None
    )
    timeline = {
        "style": style,
        "beat_drop_sec": beat_drop_sec,
        "tts_engine": active_engine,
        "tts_fallback_reason": fallback_reason,
        "voice": voice,
        "rate": rate,
        "pitch": pitch,
        "gtts_tempo": gtts_tempo,
        "hook_max_duration_sec": hook_max_duration_sec,
        "opening_lead_sec": opening_lead_sec,
        "total_duration": round(cursor, 3),
        "narration_wav": str(narration_wav),
        "subtitles_ass": str(ass_path),
        "scene_count": len(timeline_scenes),
        "cue_count": len(all_cues),
        "scenes": timeline_scenes,
    }
    write_json_atomic(work / "timeline.json", timeline)
    return timeline
