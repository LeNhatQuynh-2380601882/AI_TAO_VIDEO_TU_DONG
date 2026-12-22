"""Configuration loading, path helpers, atomic JSON IO, and Windows UTF-8 console setup."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"

SUPPORTED_STYLES: tuple[str, ...] = (
    "standard",
    "red_split_beatdrop",
    "gradient_hero_beatdrop",
)

DEFAULT_CONFIG: dict[str, Any] = {
    "timezone": "Asia/Ho_Chi_Minh",
    "golden_hours": ["11:30", "19:30"],
    "min_lead_minutes": 10,
    "tts": {
        "default_voice": "vi-VN-NamMinhNeural",
        "voice_rate": "+24%",
        "voice_pitch": "+3Hz",
        "voice_volume": "+0%",
        "gtts_tempo": 1.28,
        "hook_max_duration_sec": 9.5,
        "opening_lead_sec": 0.02,
        "trim_silence": True,
        "vocal_presence_eq": True,
    },
    "video": {
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "video_codec": "libx264",
        "pixel_format": "yuv420p",
        "crf": 20,
        "preset": "medium",
        "audio_codec": "aac",
        "audio_sample_rate": 48000,
        "audio_bitrate": "192k",
        "target_lufs": -14.0,
        "target_lra": 11.0,
        "target_tp": -1.5,
        "transition_duration": 0.25,
        "hook_duration": 5.0,
        "bgm_volume_db": -22.0,
        "sfx_volume_db": -14.0,
        "opening_sfx_enabled": True,
        "min_duration_sec": 12.0,
        "max_duration_sec": 60.0,
    },
    "safe_zone": {
        "top": 260,
        "bottom": 480,
        "right": 180,
        "left": 60,
    },
    "subtitles": {
        "font_name": "Arial",
        "font_size": 58,
        "margin_l": 70,
        "margin_r": 190,
        "margin_v": 610,
        "max_chars_per_line": 24,
        "max_lines": 2,
    },
    "fonts": {
        "bold_paths": [
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
        ],
        "regular_paths": [
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
        ],
    },
    "paths": {
        "jobs_dir": "jobs",
        "bgm_dir": "assets/bgm",
        "queue_file": "queue.json",
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load config.json merged with defaults."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return _deep_merge(DEFAULT_CONFIG, raw)


def resolve_project_path(rel_or_abs: str | Path, root: Path | None = None) -> Path:
    """Resolve a path relative to project root if not already absolute."""
    p = Path(rel_or_abs)
    if p.is_absolute():
        return p
    return (root or PROJECT_ROOT) / p


def find_vietnamese_font(bold: bool = True, config: dict[str, Any] | None = None) -> Path:
    """Locate a verified Windows Vietnamese-safe TrueType font."""
    cfg = config or load_config()
    fonts_cfg = cfg.get("fonts", {})
    candidates = fonts_cfg.get("bold_paths" if bold else "regular_paths", [])
    fallback_candidates = [
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ]
    for candidate in list(candidates) + fallback_candidates:
        p = Path(candidate)
        if p.exists():
            return p
    raise FileNotFoundError(
        "No Vietnamese-safe TrueType font found. Checked Arial/Segoe UI in C:\\Windows\\Fonts."
    )


def ensure_utf8_console() -> None:
    """Configure stdout/stderr to UTF-8 on Windows PowerShell/CMD."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def read_json(path: str | Path) -> Any:
    """Read UTF-8 JSON file (accepting UTF-8 BOM if present)."""
    with Path(path).open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def write_json_atomic(path: str | Path, data: Any) -> Path:
    """Atomically write JSON with UTF-8 encoding and clean formatting."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target
