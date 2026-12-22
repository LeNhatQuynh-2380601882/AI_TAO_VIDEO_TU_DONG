"""Atomic queue.json golden-hour scheduler, TikTok Content Posting API publisher, and OAuth helper.

Features:
- schedule(): refuses unless policy_report.json and qc_report.json both PASS; assigns next
  available golden-hour slot (default 11:30 & 19:30 Asia/Ho_Chi_Minh, >= 10 min lead, zero collisions).
- list_queue(): supports --due-only filtering for automated prechecks.
- publish_due(): uploads due videos to TikTok Inbox Drafts (/v2/post/publish/inbox/video/init/
  FILE_UPLOAD chunked PUT) when TIKTOK_ACCESS_TOKEN is configured, automatically refreshes an
  expired access_token once via OAuth refresh_token and retries, or falls back to generating
  ready_to_post.txt + marking status 'ready_for_manual_upload'.
- TikTok OAuth v2 URL builder, authorization code exchange, and atomic refresh_token helper.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import tempfile
from collections.abc import Iterable
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from dotenv import dotenv_values

from src.config import load_config, read_json, resolve_project_path, write_json_atomic

TIKTOK_AUTH_BASE_URL = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TIKTOK_INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"

ACTIVE_QUEUE_STATUSES = {"scheduled", "publishing"}
TIKTOK_TOKEN_ERROR_CODES = {"access_token_invalid", "token_expired", "access_token_expired"}

_ENV_ASSIGNMENT_RE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=).*$")
_SECRET_PATTERNS = (
    re.compile(r"(?i)(Bearer\s+)([^\s\"',;]+)"),
    re.compile(r"(?i)((?:access_token|refresh_token|client_secret)\s*[=:]\s*[\"']?)([^\"'\s&,}]+)"),
)


class TikTokAuthError(RuntimeError):
    """Raised when TikTok rejects an access token (HTTP 401 or invalid/expired error code)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


def _redact_secrets(text: str, secrets_to_mask: Iterable[str | None] = ()) -> str:
    """Scrub raw token/secret values from error strings before logging or persisting."""
    redacted = str(text)
    for secret in secrets_to_mask:
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(r"\1[REDACTED]", redacted)
    return redacted


def _read_env_map(env_path: str | Path | None = None) -> tuple[Path, dict[str, str]]:
    """Resolve target .env path and parse key/value pairs without mutating os.environ."""
    target = Path(env_path) if env_path is not None else resolve_project_path(".env")
    if not target.exists():
        return target, {}
    raw = dotenv_values(target)
    return target, {k: str(v) for k, v in raw.items() if k and v is not None}


def _get_env_setting(
    key: str,
    file_env: dict[str, str],
    explicit: str | None = None,
    *,
    prefer_file: bool = False,
) -> str:
    if explicit is not None and explicit.strip():
        return explicit.strip()
    if prefer_file:
        val = file_env.get(key)
        if val is not None and val.strip():
            return val.strip()
        return os.environ.get(key, "").strip()
    val = os.environ.get(key)
    if val is not None and val.strip():
        return val.strip()
    return file_env.get(key, "").strip()


def _collect_known_secrets(
    env_path: str | Path | None = None,
    extra: Iterable[str | None] = (),
) -> list[str]:
    _, file_env = _read_env_map(env_path)
    secret_keys = ("TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN", "TIKTOK_CLIENT_SECRET")
    collected: list[str] = []
    for key in secret_keys:
        for val in (file_env.get(key), os.environ.get(key)):
            if val and val.strip():
                collected.append(val.strip())
    for val in extra:
        if val and val.strip():
            collected.append(val.strip())
    return collected


def _format_env_value(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("Environment variable value must not contain newline characters.")
    if any(ch in value for ch in (" ", "\t", "#", '"', "'", "$")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _update_env_file_atomic(env_path: str | Path, updates: dict[str, str]) -> Path:
    """Atomically update target keys in a .env file while preserving comments and other keys."""
    target = Path(env_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    formatted_updates = {k: _format_env_value(v) for k, v in updates.items()}
    newline_seq = "\n"
    existing_lines: list[str] = []

    if target.exists():
        raw_bytes = target.read_bytes()
        if b"\r\n" in raw_bytes:
            newline_seq = "\r\n"
        raw_text = raw_bytes.decode("utf-8-sig")
        existing_lines = raw_text.splitlines()

    updated_keys: set[str] = set()
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            new_lines.append(line)
            continue
        match = _ENV_ASSIGNMENT_RE.match(line)
        if match and match.group(2) in formatted_updates:
            prefix, key, eq = match.group(1), match.group(2), match.group(3)
            new_lines.append(f"{prefix}{key}{eq}{formatted_updates[key]}")
            updated_keys.add(key)
        else:
            new_lines.append(line)

    for key, val in formatted_updates.items():
        if key not in updated_keys:
            new_lines.append(f"{key}={val}")

    payload = newline_seq.join(new_lines) + (newline_seq if new_lines else "")

    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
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


def _extract_tiktok_error(data: Any) -> tuple[str, str, str]:
    """Extract (code, message, log_id) from TikTok API v2 or OAuth error payloads."""
    if not isinstance(data, dict):
        return "", "", ""
    err = data.get("error")
    if isinstance(err, dict):
        code = str(err.get("code") or "").strip()
        msg = str(err.get("message") or "").strip()
        log_id = str(err.get("log_id") or data.get("log_id") or "").strip()
        return code, msg, log_id
    if isinstance(err, str) and err.strip():
        code = err.strip()
        msg = str(data.get("error_description") or data.get("message") or "").strip()
        log_id = str(data.get("log_id") or "").strip()
        return code, msg, log_id
    return "", "", ""


def _format_sanitized_tiktok_error(
    prefix: str,
    *,
    status_code: int | None = None,
    error_code: str = "",
    error_message: str = "",
    log_id: str = "",
    secrets_to_mask: Iterable[str | None] = (),
) -> str:
    parts: list[str] = []
    if status_code is not None:
        parts.append(f"HTTP {status_code}")
    if error_code:
        parts.append(f"code={error_code}")
    if log_id:
        parts.append(f"log_id={log_id}")
    header = f"{prefix} ({', '.join(parts)})" if parts else prefix
    if error_message:
        return _redact_secrets(f"{header}: {error_message}", secrets_to_mask)
    return _redact_secrets(header, secrets_to_mask)


def _reload_access_token(env_path: Path) -> str:
    _, file_env = _read_env_map(env_path)
    token = file_env.get("TIKTOK_ACCESS_TOKEN", "").strip()
    if token:
        return token
    return os.environ.get("TIKTOK_ACCESS_TOKEN", "").strip()


def _get_queue_path(queue_path: str | Path | None = None, config: dict[str, Any] | None = None) -> Path:
    if queue_path is not None:
        return Path(queue_path)
    cfg = config or load_config()
    return resolve_project_path(cfg.get("paths", {}).get("queue_file", "queue.json"))


def load_queue(queue_path: str | Path | None = None, config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Read queue.json safely (returns empty list if missing)."""
    qpath = _get_queue_path(queue_path, config)
    if not qpath.exists():
        return []
    data = read_json(qpath)
    if not isinstance(data, list):
        raise ValueError(f"Expected JSON list in {qpath}, got {type(data).__name__}")
    return data


def save_queue(
    items: list[dict[str, Any]],
    queue_path: str | Path | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    """Atomically save queue.json."""
    qpath = _get_queue_path(queue_path, config)
    return write_json_atomic(qpath, items)


def _parse_hhmm(slot: str) -> tuple[int, int]:
    parts = slot.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid golden_hour format '{slot}'; expected HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid golden_hour time '{slot}'")
    return hour, minute


def _slot_key(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def find_next_golden_slot(
    existing_queue: list[dict[str, Any]],
    config: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> datetime:
    """Find next available golden-hour slot >= min_lead_minutes ahead without collisions."""
    cfg = config or load_config()
    tz_name = str(cfg.get("timezone", "Asia/Ho_Chi_Minh"))
    tz = ZoneInfo(tz_name)
    golden_hours = sorted(
        (_parse_hhmm(h) for h in cfg.get("golden_hours", ["11:30", "19:30"]))
    )
    if not golden_hours:
        raise ValueError("config.json golden_hours must contain at least one HH:MM slot.")

    min_lead = int(cfg.get("min_lead_minutes", 10))
    current = (now.astimezone(tz) if now else datetime.now(tz))
    earliest = current + timedelta(minutes=min_lead)

    occupied_slots: set[str] = set()
    for item in existing_queue:
        if item.get("status") in ACTIVE_QUEUE_STATUSES and item.get("scheduled_at"):
            try:
                dt = datetime.fromisoformat(str(item["scheduled_at"]))
                occupied_slots.add(_slot_key(dt, tz))
            except ValueError:
                continue

    base_date = earliest.date()
    for day_offset in range(0, 366):
        candidate_date = base_date + timedelta(days=day_offset)
        for hour, minute in golden_hours:
            candidate = datetime.combine(candidate_date, time(hour, minute), tzinfo=tz)
            if candidate < earliest:
                continue
            if _slot_key(candidate, tz) not in occupied_slots:
                return candidate

    raise RuntimeError("No available golden-hour slot found within 365 days.")


def schedule_job(
    job_dir: str | Path,
    config: dict[str, Any] | None = None,
    queue_path: str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Schedule a rendered job into the next golden-hour slot if Policy + QC both PASS."""
    cfg = config or load_config()
    tz_name = str(cfg.get("timezone", "Asia/Ho_Chi_Minh"))
    tz = ZoneInfo(tz_name)
    jdir = Path(job_dir).resolve()

    job_json_path = jdir / "job.json"
    policy_path = jdir / "policy_report.json"
    qc_path = jdir / "qc_report.json"
    video_path = jdir / "final.mp4"
    cover_path = jdir / "cover.png"

    if not job_json_path.exists():
        raise FileNotFoundError(f"job.json not found in {jdir}")
    if not policy_path.exists():
        raise ValueError(f"Cannot schedule: policy_report.json missing in {jdir}. Run check-policy/build first.")
    if not qc_path.exists():
        raise ValueError(f"Cannot schedule: qc_report.json missing in {jdir}. Run build first.")

    policy_report = read_json(policy_path)
    qc_report = read_json(qc_path)

    if policy_report.get("status") != "PASS":
        raise ValueError(
            f"Cannot schedule: policy_report.json status is '{policy_report.get('status')}', must be PASS."
        )
    if qc_report.get("status") != "PASS":
        raise ValueError(
            f"Cannot schedule: qc_report.json status is '{qc_report.get('status')}', must be PASS."
        )
    if not video_path.exists():
        raise FileNotFoundError(f"Cannot schedule: rendered video missing at {video_path}")

    job = read_json(job_json_path)
    job_id = str(job.get("job_id") or jdir.name)

    queue = load_queue(queue_path=queue_path, config=cfg)

    # Check if already actively scheduled
    for item in queue:
        if item.get("job_id") == job_id and item.get("status") in ACTIVE_QUEUE_STATUSES:
            raise ValueError(
                f"Job '{job_id}' is already scheduled for {item.get('scheduled_at')}."
            )

    slot_dt = find_next_golden_slot(queue, config=cfg, now=now)
    now_iso = (now.astimezone(tz) if now else datetime.now(tz)).isoformat()

    entry: dict[str, Any] = {
        "job_id": job_id,
        "product_name": job.get("product_name", ""),
        "job_dir": str(jdir),
        "video_path": str(video_path),
        "cover_path": str(cover_path) if cover_path.exists() else None,
        "caption": job.get("caption", ""),
        "hashtags": job.get("hashtags", []),
        "cart_url": job.get("cart_url", ""),
        "scheduled_at": slot_dt.isoformat(),
        "timezone": tz_name,
        "status": "scheduled",
        "created_at": now_iso,
        "updated_at": now_iso,
        "publish_result": None,
    }
    queue.append(entry)
    save_queue(queue, queue_path=queue_path, config=cfg)
    return entry


def list_queue(
    queue_path: str | Path | None = None,
    due_only: bool = False,
    now: datetime | None = None,
    config: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return queue items, optionally filtered to items due for publishing now."""
    cfg = config or load_config()
    tz = ZoneInfo(str(cfg.get("timezone", "Asia/Ho_Chi_Minh")))
    current = now.astimezone(tz) if now else datetime.now(tz)
    queue = load_queue(queue_path=queue_path, config=cfg)

    if not due_only:
        return queue

    due_items: list[dict[str, Any]] = []
    for item in queue:
        if item.get("status") != "scheduled":
            continue
        sched_raw = item.get("scheduled_at")
        if not sched_raw:
            continue
        try:
            sched_dt = datetime.fromisoformat(str(sched_raw))
            if sched_dt.tzinfo is None:
                sched_dt = sched_dt.replace(tzinfo=tz)
            if sched_dt <= current:
                due_items.append(item)
        except ValueError:
            continue
    return due_items


def write_ready_to_post_package(item: dict[str, Any], reason: str) -> Path:
    """Create ready_to_post.txt in the job folder for clean manual upload fallback."""
    jdir = Path(item["job_dir"])
    jdir.mkdir(parents=True, exist_ok=True)
    out_path = jdir / "ready_to_post.txt"

    hashtags_str = " ".join(str(h).strip() for h in (item.get("hashtags") or []) if str(h).strip())
    caption = str(item.get("caption", "")).strip()
    full_caption = f"{caption}\n{hashtags_str}".strip() if hashtags_str else caption

    lines = [
        "================================================================",
        "TIKTOK AUTO STUDIO - READY TO POST PACKAGE",
        "================================================================",
        f"Job ID          : {item.get('job_id', '')}",
        f"Sản phẩm        : {item.get('product_name', '')}",
        f"Khung giờ vàng  : {item.get('scheduled_at', '')} ({item.get('timezone', 'Asia/Ho_Chi_Minh')})",
        f"Lý do fallback  : {reason}",
        "",
        "--- FILE ĐẦU RA ---",
        f"Video MP4       : {item.get('video_path', '')}",
        f"Ảnh bìa Cover   : {item.get('cover_path', '')}",
        f"Link giỏ hàng   : {item.get('cart_url', '')}",
        "",
        "--- CAPTION & HASHTAGS (SAO CHÉP NGUYÊN VĂN) ---",
        full_caption,
        "",
        "--- HƯỚNG DẪN ĐĂNG NHANH ---",
        "1. Mở TikTok / TikTok Studio -> Tải lên file Video MP4 ở trên.",
        "2. Chọn ảnh bìa từ file cover.png (nếu muốn đồng bộ khung hình đầu).",
        "3. Dán nguyên văn Caption & Hashtags ở trên.",
        "4. Gắn sản phẩm Giỏ hàng vàng tương ứng với Link giỏ hàng.",
        "5. Nhấn Đăng ngay (hoặc hẹn đúng khung giờ vàng).",
        "================================================================",
        "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def refresh_tiktok_access_token(
    env_path: str | Path | None = None,
    client_key: str | None = None,
    client_secret: str | None = None,
    refresh_token: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Refresh TikTok OAuth access_token via refresh_token and atomically update .env.

    Returns ONLY non-secret metadata (ok, expires_in, refresh_expires_in, scope,
    refresh_token_updated) and never logs or returns raw token/secret values.
    """
    target_env, file_env = _read_env_map(env_path)
    prefer_file = env_path is not None

    ck = _get_env_setting("TIKTOK_CLIENT_KEY", file_env, explicit=client_key, prefer_file=prefer_file)
    cs = _get_env_setting("TIKTOK_CLIENT_SECRET", file_env, explicit=client_secret, prefer_file=prefer_file)
    rt = _get_env_setting("TIKTOK_REFRESH_TOKEN", file_env, explicit=refresh_token, prefer_file=prefer_file)

    if not ck or not cs:
        raise ValueError("Both TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET are required to refresh TikTok access token.")
    if not rt:
        raise ValueError("TIKTOK_REFRESH_TOKEN is required to refresh TikTok access token.")

    known_secrets: list[str | None] = [cs, rt, file_env.get("TIKTOK_ACCESS_TOKEN"), os.environ.get("TIKTOK_ACCESS_TOKEN")]

    try:
        resp = requests.post(
            TIKTOK_TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_key": ck,
                "client_secret": cs,
                "grant_type": "refresh_token",
                "refresh_token": rt,
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise RuntimeError(
            f"TikTok token refresh request failed: {_redact_secrets(str(exc), known_secrets)}"
        ) from None

    status_code = resp.status_code if isinstance(resp.status_code, int) else None
    payload: Any = None
    try:
        payload = resp.json()
    except ValueError:
        payload = None

    err_code, err_desc, log_id = _extract_tiktok_error(payload)
    has_err = bool(err_code and err_code.lower() != "ok")

    if has_err or (status_code is not None and status_code >= 400):
        raise RuntimeError(
            _format_sanitized_tiktok_error(
                "TikTok token refresh error",
                status_code=status_code,
                error_code=err_code,
                error_message=err_desc,
                log_id=log_id,
                secrets_to_mask=known_secrets,
            )
        )

    try:
        resp.raise_for_status()
    except requests.HTTPError as exc:
        resp_status = getattr(exc.response, "status_code", status_code)
        raise RuntimeError(
            _format_sanitized_tiktok_error(
                "TikTok token refresh HTTP error",
                status_code=resp_status if isinstance(resp_status, int) else None,
                error_code=err_code,
                error_message=err_desc or str(exc),
                log_id=log_id,
                secrets_to_mask=known_secrets,
            )
        ) from None

    if not isinstance(payload, dict):
        raise RuntimeError(
            f"TikTok token refresh returned invalid JSON response"
            f"{f' (HTTP {status_code})' if status_code is not None else ''}."
        )

    token_obj = (
        payload["data"]
        if isinstance(payload.get("data"), dict) and "access_token" in payload["data"]
        else payload
    )
    new_access_token = str(token_obj.get("access_token") or "").strip()
    new_refresh_token = str(token_obj.get("refresh_token") or "").strip()
    known_secrets.extend([new_access_token, new_refresh_token])

    if not new_access_token:
        raise RuntimeError("TikTok token refresh response did not contain a valid access_token.")

    updates: dict[str, str] = {"TIKTOK_ACCESS_TOKEN": new_access_token}
    if new_refresh_token:
        updates["TIKTOK_REFRESH_TOKEN"] = new_refresh_token

    _update_env_file_atomic(target_env, updates)

    # Keep already-populated process env vars synchronized without leaking new keys into os.environ
    for key, val in updates.items():
        if key in os.environ:
            os.environ[key] = val

    return {
        "ok": True,
        "expires_in": token_obj.get("expires_in"),
        "refresh_expires_in": token_obj.get("refresh_expires_in"),
        "scope": token_obj.get("scope"),
        "refresh_token_updated": bool(new_refresh_token),
    }


def _upload_video_to_tiktok_inbox_once(
    video_path: str | Path,
    access_token: str,
    chunk_size: int = 10 * 1024 * 1024,
    timeout: int = 120,
) -> dict[str, Any]:
    """Perform a single TikTok Creator Inbox/Drafts FILE_UPLOAD attempt."""
    mp4 = Path(video_path)
    if not mp4.exists():
        raise FileNotFoundError(f"Video file not found: {mp4}")

    video_size = mp4.stat().st_size
    if video_size <= 0:
        raise ValueError("Video file is empty.")

    # TikTok FILE_UPLOAD chunk rules:
    # - Single chunk if <= 64MB (or use min(chunk_size, video_size))
    # - For files <= 5MB, total_chunk_count = 1 and chunk_size = video_size
    if video_size <= chunk_size:
        effective_chunk_size = video_size
        total_chunks = 1
    else:
        effective_chunk_size = max(5 * 1024 * 1024, min(chunk_size, 64 * 1024 * 1024))
        total_chunks = math.ceil(video_size / effective_chunk_size)

    init_headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    init_payload = {
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": video_size,
            "chunk_size": effective_chunk_size,
            "total_chunk_count": total_chunks,
        }
    }

    try:
        init_resp = requests.post(
            TIKTOK_INBOX_INIT_URL,
            headers=init_headers,
            json=init_payload,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise RuntimeError(
            f"TikTok inbox init request failed: {_redact_secrets(str(exc), [access_token])}"
        ) from None

    status_code = init_resp.status_code if isinstance(init_resp.status_code, int) else None
    init_data: Any = None
    try:
        init_data = init_resp.json()
    except ValueError:
        init_data = None

    err_code, err_msg, log_id = _extract_tiktok_error(init_data)
    err_code_norm = err_code.lower()

    if status_code == 401 or err_code_norm in TIKTOK_TOKEN_ERROR_CODES:
        raise TikTokAuthError(
            _format_sanitized_tiktok_error(
                "TikTok inbox auth error",
                status_code=status_code,
                error_code=err_code or "http_401",
                error_message=err_msg,
                log_id=log_id,
                secrets_to_mask=[access_token],
            ),
            status_code=status_code,
            error_code=err_code_norm or "http_401",
        )

    try:
        init_resp.raise_for_status()
    except requests.HTTPError as exc:
        resp_obj = exc.response
        resp_status = getattr(resp_obj, "status_code", status_code)
        resp_json: Any = None
        if resp_obj is not None:
            try:
                resp_json = resp_obj.json()
            except Exception:
                resp_json = None
        r_code, r_msg, r_log = _extract_tiktok_error(resp_json)
        r_code_norm = r_code.lower()
        if resp_status == 401 or r_code_norm in TIKTOK_TOKEN_ERROR_CODES:
            raise TikTokAuthError(
                _format_sanitized_tiktok_error(
                    "TikTok inbox auth error",
                    status_code=resp_status if isinstance(resp_status, int) else None,
                    error_code=r_code or "http_401",
                    error_message=r_msg,
                    log_id=r_log,
                    secrets_to_mask=[access_token],
                ),
                status_code=resp_status if isinstance(resp_status, int) else None,
                error_code=r_code_norm or "http_401",
            ) from None
        raise RuntimeError(
            _format_sanitized_tiktok_error(
                "TikTok inbox init HTTP error",
                status_code=resp_status if isinstance(resp_status, int) else None,
                error_code=r_code or err_code,
                error_message=r_msg or err_msg or str(exc),
                log_id=r_log or log_id,
                secrets_to_mask=[access_token],
            )
        ) from None

    if status_code is not None and status_code >= 400:
        raise RuntimeError(
            _format_sanitized_tiktok_error(
                "TikTok inbox init HTTP error",
                status_code=status_code,
                error_code=err_code,
                error_message=err_msg,
                log_id=log_id,
                secrets_to_mask=[access_token],
            )
        )

    if not isinstance(init_data, dict):
        raise RuntimeError("TikTok inbox init returned invalid JSON response.")

    if err_code and err_code_norm != "ok":
        raise RuntimeError(
            _format_sanitized_tiktok_error(
                "TikTok inbox init error",
                status_code=status_code,
                error_code=err_code,
                error_message=err_msg,
                log_id=log_id,
                secrets_to_mask=[access_token],
            )
        )

    data = init_data.get("data") or {}
    publish_id = data.get("publish_id")
    upload_url = data.get("upload_url")
    if not publish_id or not upload_url:
        raise RuntimeError("TikTok inbox init missing publish_id/upload_url.")

    # Stream chunks via HTTP PUT with Content-Range
    with mp4.open("rb") as fh:
        for chunk_idx in range(total_chunks):
            start_byte = chunk_idx * effective_chunk_size
            chunk_bytes = fh.read(effective_chunk_size)
            if not chunk_bytes:
                break
            end_byte = start_byte + len(chunk_bytes) - 1
            put_headers = {
                "Content-Type": "video/mp4",
                "Content-Length": str(len(chunk_bytes)),
                "Content-Range": f"bytes {start_byte}-{end_byte}/{video_size}",
            }
            try:
                put_resp = requests.put(
                    upload_url,
                    headers=put_headers,
                    data=chunk_bytes,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                raise RuntimeError(
                    f"TikTok chunk {chunk_idx + 1}/{total_chunks} upload request failed: "
                    f"{_redact_secrets(str(exc), [access_token])}"
                ) from None

            if put_resp.status_code == 401:
                raise TikTokAuthError(
                    f"TikTok chunk {chunk_idx + 1}/{total_chunks} upload unauthorized (HTTP 401).",
                    status_code=401,
                    error_code="http_401",
                )
            if put_resp.status_code not in (200, 201, 206):
                raise RuntimeError(
                    _redact_secrets(
                        f"TikTok chunk {chunk_idx + 1}/{total_chunks} upload failed "
                        f"(HTTP {put_resp.status_code}): {put_resp.text}",
                        [access_token],
                    )
                )

    return {
        "mode": "tiktok_inbox_api",
        "publish_id": publish_id,
        "video_size": video_size,
        "total_chunks": total_chunks,
    }


def upload_video_to_tiktok_inbox(
    video_path: str | Path,
    access_token: str,
    chunk_size: int = 10 * 1024 * 1024,
    timeout: int = 120,
    *,
    auto_refresh: bool = False,
    refresh_before_upload: bool = False,
    env_path: str | Path | None = None,
) -> dict[str, Any]:
    """Upload MP4 video to TikTok Creator Inbox/Drafts via Content Posting API FILE_UPLOAD.

    When auto_refresh=True, automatically calls refresh_tiktok_access_token(env_path=env_path)
    once on HTTP 401 / access_token_invalid / token_expired and retries the upload cleanly.
    """
    token = access_token
    refreshed = False
    target_env = Path(env_path) if env_path is not None else resolve_project_path(".env")

    if refresh_before_upload:
        refresh_tiktok_access_token(env_path=target_env, timeout=min(timeout, 30))
        token = _reload_access_token(target_env)
        if not token:
            raise RuntimeError("TikTok access token unavailable after refresh.")
        refreshed = True

    try:
        res = _upload_video_to_tiktok_inbox_once(
            video_path=video_path,
            access_token=token,
            chunk_size=chunk_size,
            timeout=timeout,
        )
    except TikTokAuthError:
        if not auto_refresh or refreshed:
            raise
        refresh_tiktok_access_token(env_path=target_env, timeout=min(timeout, 30))
        token = _reload_access_token(target_env)
        if not token:
            raise RuntimeError("TikTok access token unavailable after refresh.")
        refreshed = True
        res = _upload_video_to_tiktok_inbox_once(
            video_path=video_path,
            access_token=token,
            chunk_size=chunk_size,
            timeout=timeout,
        )

    if refreshed:
        res["token_refreshed"] = True
    return res


def publish_due_jobs(
    queue_path: str | Path | None = None,
    now: datetime | None = None,
    config: dict[str, Any] | None = None,
    env_file: str | Path | None = None,
    refresh_before_upload: bool = False,
) -> dict[str, Any]:
    """Process all due scheduled jobs via TikTok Inbox API or graceful ready_to_post.txt fallback."""
    cfg = config or load_config()
    tz = ZoneInfo(str(cfg.get("timezone", "Asia/Ho_Chi_Minh")))
    current = now.astimezone(tz) if now else datetime.now(tz)

    resolved_env, file_env = _read_env_map(env_file)
    prefer_file = env_file is not None

    access_token = _get_env_setting("TIKTOK_ACCESS_TOKEN", file_env, prefer_file=prefer_file)
    publish_mode = _get_env_setting("TIKTOK_PUBLISH_MODE", file_env, prefer_file=prefer_file).lower() or "inbox"

    queue = load_queue(queue_path=queue_path, config=cfg)
    results: list[dict[str, Any]] = []
    modified = False
    refreshed_in_run = False
    last_refresh_meta: dict[str, Any] | None = None

    for item in queue:
        if item.get("status") != "scheduled":
            continue
        sched_raw = item.get("scheduled_at")
        if not sched_raw:
            continue
        try:
            sched_dt = datetime.fromisoformat(str(sched_raw))
            if sched_dt.tzinfo is None:
                sched_dt = sched_dt.replace(tzinfo=tz)
        except ValueError:
            continue

        if sched_dt > current:
            continue

        modified = True
        now_iso = current.isoformat()
        video_path = Path(item["video_path"])

        if not video_path.exists():
            item["status"] = "failed"
            item["updated_at"] = now_iso
            item["publish_result"] = {
                "mode": "error",
                "error": f"Video file missing: {video_path}",
            }
            results.append(
                {
                    "job_id": item["job_id"],
                    "status": item["status"],
                    "publish_result": item["publish_result"],
                }
            )
            continue

        if access_token or refresh_before_upload:
            token_refreshed_for_item = False
            try:
                if refresh_before_upload and not refreshed_in_run:
                    last_refresh_meta = refresh_tiktok_access_token(env_path=resolved_env)
                    refreshed_in_run = True
                    token_refreshed_for_item = True
                    access_token = _reload_access_token(resolved_env)
                    if not access_token:
                        raise RuntimeError("TikTok access token unavailable after refresh.")

                try:
                    api_res = _upload_video_to_tiktok_inbox_once(
                        video_path=video_path,
                        access_token=access_token,
                    )
                except TikTokAuthError:
                    if refreshed_in_run:
                        raise
                    last_refresh_meta = refresh_tiktok_access_token(env_path=resolved_env)
                    refreshed_in_run = True
                    token_refreshed_for_item = True
                    access_token = _reload_access_token(resolved_env)
                    if not access_token:
                        raise RuntimeError("TikTok access token unavailable after refresh.")
                    api_res = _upload_video_to_tiktok_inbox_once(
                        video_path=video_path,
                        access_token=access_token,
                    )

                api_res["publish_mode"] = publish_mode
                if token_refreshed_for_item:
                    api_res["token_refreshed"] = True
                item["status"] = "published_to_inbox"
                item["updated_at"] = now_iso
                item["publish_result"] = api_res
            except Exception as exc:
                # Graceful fallback so owner still receives a ready-to-post package; never leak secrets
                known_secrets = _collect_known_secrets(resolved_env, extra=[access_token])
                safe_err = _redact_secrets(str(exc), known_secrets)
                reason = f"TikTok API upload failed ({safe_err}); generated manual ready_to_post package."
                pkg_path = write_ready_to_post_package(item, reason=reason)
                item["status"] = "ready_for_manual_upload"
                item["updated_at"] = now_iso
                item["publish_result"] = {
                    "mode": "manual_fallback_after_api_error",
                    "error": safe_err,
                    "ready_to_post_path": str(pkg_path),
                }
        else:
            reason = "TIKTOK_ACCESS_TOKEN chưa được cấu hình trong .env"
            pkg_path = write_ready_to_post_package(item, reason=reason)
            item["status"] = "ready_for_manual_upload"
            item["updated_at"] = now_iso
            item["publish_result"] = {
                "mode": "manual_fallback",
                "reason": reason,
                "ready_to_post_path": str(pkg_path),
            }

        results.append(
            {
                "job_id": item["job_id"],
                "product_name": item.get("product_name", ""),
                "scheduled_at": item.get("scheduled_at", ""),
                "status": item["status"],
                "publish_result": item["publish_result"],
            }
        )

    if modified:
        save_queue(queue, queue_path=queue_path, config=cfg)

    summary: dict[str, Any] = {
        "checked_at": current.isoformat(),
        "due_count": len(results),
        "processed_count": len(results),
        "tiktok_api_configured": bool(access_token),
        "token_refreshed": refreshed_in_run,
        "results": results,
    }
    if last_refresh_meta is not None:
        summary["token_refresh"] = last_refresh_meta
    return summary


def build_tiktok_auth_url(
    client_key: str | None = None,
    redirect_uri: str | None = None,
    scopes: list[str] | None = None,
    state: str | None = None,
) -> dict[str, str]:
    """Generate TikTok OAuth v2 authorization URL for owner onboarding."""
    _, file_env = _read_env_map(None)

    ck = _get_env_setting("TIKTOK_CLIENT_KEY", file_env, explicit=client_key)
    ru = (
        _get_env_setting("TIKTOK_REDIRECT_URI", file_env, explicit=redirect_uri)
        or "http://localhost:8765/callback"
    )
    if not ck:
        raise ValueError("TIKTOK_CLIENT_KEY is required (pass --client-key or set in .env).")

    scope_str = ",".join(scopes or ["video.upload", "video.publish"])
    csrf_state = state or secrets.token_urlsafe(16)
    params = {
        "client_key": ck,
        "response_type": "code",
        "scope": scope_str,
        "redirect_uri": ru,
        "state": csrf_state,
    }
    return {
        "auth_url": f"{TIKTOK_AUTH_BASE_URL}?{urlencode(params)}",
        "state": csrf_state,
        "redirect_uri": ru,
        "scope": scope_str,
    }


def exchange_tiktok_code(
    code: str,
    client_key: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Exchange TikTok OAuth authorization code for access_token and refresh_token."""
    _, file_env = _read_env_map(None)

    ck = _get_env_setting("TIKTOK_CLIENT_KEY", file_env, explicit=client_key)
    cs = _get_env_setting("TIKTOK_CLIENT_SECRET", file_env, explicit=client_secret)
    ru = (
        _get_env_setting("TIKTOK_REDIRECT_URI", file_env, explicit=redirect_uri)
        or "http://localhost:8765/callback"
    )

    if not ck or not cs:
        raise ValueError("Both TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET are required.")
    if not code or not code.strip():
        raise ValueError("Authorization code is required.")

    resp = requests.post(
        TIKTOK_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": ck,
            "client_secret": cs,
            "code": code.strip(),
            "grant_type": "authorization_code",
            "redirect_uri": ru,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()
