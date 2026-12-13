"""Atomic queue.json golden-hour scheduler, TikTok Content Posting API publisher, and OAuth helper.

Features:
- schedule(): refuses unless policy_report.json and qc_report.json both PASS; assigns next
  available golden-hour slot (default 11:30 & 19:30 Asia/Ho_Chi_Minh, >= 10 min lead, zero collisions).
- list_queue(): supports --due-only filtering for automated prechecks.
- publish_due(): uploads due videos to TikTok Inbox Drafts (/v2/post/publish/inbox/video/init/
  FILE_UPLOAD chunked PUT) when TIKTOK_ACCESS_TOKEN is configured, or automatically falls back
  to generating ready_to_post.txt + marking status 'ready_for_manual_upload'.
- TikTok OAuth v2 URL builder and authorization code exchange helper.
"""

from __future__ import annotations

import math
import os
import secrets
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from src.config import load_config, read_json, resolve_project_path, write_json_atomic

TIKTOK_AUTH_BASE_URL = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TIKTOK_INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"

ACTIVE_QUEUE_STATUSES = {"scheduled", "publishing"}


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


def upload_video_to_tiktok_inbox(
    video_path: str | Path,
    access_token: str,
    chunk_size: int = 10 * 1024 * 1024,
    timeout: int = 120,
) -> dict[str, Any]:
    """Upload MP4 video to TikTok Creator Inbox/Drafts via Content Posting API FILE_UPLOAD."""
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

    init_resp = requests.post(
        TIKTOK_INBOX_INIT_URL,
        headers=init_headers,
        json=init_payload,
        timeout=timeout,
    )
    init_resp.raise_for_status()
    init_data = init_resp.json()

    err = init_data.get("error") or {}
    if err.get("code") and err.get("code") != "ok":
        raise RuntimeError(f"TikTok inbox init error: {err}")

    data = init_data.get("data") or {}
    publish_id = data.get("publish_id")
    upload_url = data.get("upload_url")
    if not publish_id or not upload_url:
        raise RuntimeError(f"TikTok inbox init missing publish_id/upload_url: {init_data}")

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
            put_resp = requests.put(
                upload_url,
                headers=put_headers,
                data=chunk_bytes,
                timeout=timeout,
            )
            if put_resp.status_code not in (200, 201, 206):
                raise RuntimeError(
                    f"TikTok chunk {chunk_idx + 1}/{total_chunks} upload failed "
                    f"(HTTP {put_resp.status_code}): {put_resp.text}"
                )

    return {
        "mode": "tiktok_inbox_api",
        "publish_id": publish_id,
        "video_size": video_size,
        "total_chunks": total_chunks,
    }


def publish_due_jobs(
    queue_path: str | Path | None = None,
    now: datetime | None = None,
    config: dict[str, Any] | None = None,
    env_file: str | Path | None = None,
) -> dict[str, Any]:
    """Process all due scheduled jobs via TikTok Inbox API or graceful ready_to_post.txt fallback."""
    cfg = config or load_config()
    tz = ZoneInfo(str(cfg.get("timezone", "Asia/Ho_Chi_Minh")))
    current = now.astimezone(tz) if now else datetime.now(tz)

    if env_file:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        default_env = resolve_project_path(".env")
        if default_env.exists():
            load_dotenv(dotenv_path=default_env, override=False)

    access_token = os.environ.get("TIKTOK_ACCESS_TOKEN", "").strip()
    publish_mode = os.environ.get("TIKTOK_PUBLISH_MODE", "inbox").strip().lower() or "inbox"

    queue = load_queue(queue_path=queue_path, config=cfg)
    results: list[dict[str, Any]] = []
    modified = False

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

        if access_token:
            try:
                api_res = upload_video_to_tiktok_inbox(
                    video_path=video_path,
                    access_token=access_token,
                )
                api_res["publish_mode"] = publish_mode
                item["status"] = "published_to_inbox"
                item["updated_at"] = now_iso
                item["publish_result"] = api_res
            except Exception as exc:
                # Graceful fallback so owner still receives a ready-to-post package
                reason = f"TikTok API upload failed ({exc}); generated manual ready_to_post package."
                pkg_path = write_ready_to_post_package(item, reason=reason)
                item["status"] = "ready_for_manual_upload"
                item["updated_at"] = now_iso
                item["publish_result"] = {
                    "mode": "manual_fallback_after_api_error",
                    "error": str(exc),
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

    return {
        "checked_at": current.isoformat(),
        "due_count": len(results),
        "processed_count": len(results),
        "tiktok_api_configured": bool(access_token),
        "results": results,
    }


def build_tiktok_auth_url(
    client_key: str | None = None,
    redirect_uri: str | None = None,
    scopes: list[str] | None = None,
    state: str | None = None,
) -> dict[str, str]:
    """Generate TikTok OAuth v2 authorization URL for owner onboarding."""
    default_env = resolve_project_path(".env")
    if default_env.exists():
        load_dotenv(dotenv_path=default_env, override=False)

    ck = (client_key or os.environ.get("TIKTOK_CLIENT_KEY", "")).strip()
    ru = (redirect_uri or os.environ.get("TIKTOK_REDIRECT_URI", "http://localhost:8765/callback")).strip()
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
    default_env = resolve_project_path(".env")
    if default_env.exists():
        load_dotenv(dotenv_path=default_env, override=False)

    ck = (client_key or os.environ.get("TIKTOK_CLIENT_KEY", "")).strip()
    cs = (client_secret or os.environ.get("TIKTOK_CLIENT_SECRET", "")).strip()
    ru = (redirect_uri or os.environ.get("TIKTOK_REDIRECT_URI", "http://localhost:8765/callback")).strip()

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
