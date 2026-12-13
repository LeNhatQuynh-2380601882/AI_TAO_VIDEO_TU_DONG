"""Unit tests for src/scheduler_publish.py."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from src.config import load_config, write_json_atomic
from src.scheduler_publish import (
    build_tiktok_auth_url,
    exchange_tiktok_code,
    find_next_golden_slot,
    list_queue,
    publish_due_jobs,
    schedule_job,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _prepare_job_dir(
    base_dir: Path,
    job_id: str,
    policy_status: str = "PASS",
    qc_status: str = "PASS",
    create_video: bool = True,
) -> Path:
    jdir = base_dir / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        jdir / "job.json",
        {
            "job_id": job_id,
            "product_name": f"Sản phẩm {job_id}",
            "caption": "Caption sản phẩm tiếng Việt gọn gàng.",
            "hashtags": ["#tiktokshop", "#review"],
            "cart_url": "https://shop.tiktok.com/view/product/999",
            "scenes": [],
        },
    )
    if policy_status is not None:
        write_json_atomic(jdir / "policy_report.json", {"status": policy_status})
    if qc_status is not None:
        write_json_atomic(jdir / "qc_report.json", {"status": qc_status})
    if create_video:
        (jdir / "final.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1024)
        (jdir / "cover.png").write_bytes(b"PNGDATA")
    return jdir


def test_schedule_refuses_when_policy_or_qc_not_pass(tmp_path: Path) -> None:
    qpath = tmp_path / "queue.json"
    j_pol_fail = _prepare_job_dir(tmp_path, "job_pol_fail", policy_status="FAIL", qc_status="PASS")
    with pytest.raises(ValueError, match="policy_report.json"):
        schedule_job(j_pol_fail, queue_path=qpath)

    j_qc_fail = _prepare_job_dir(tmp_path, "job_qc_fail", policy_status="PASS", qc_status="FAIL")
    with pytest.raises(ValueError, match="qc_report.json"):
        schedule_job(j_qc_fail, queue_path=qpath)


def test_golden_hour_slot_lead_time_and_no_collisions(tmp_path: Path) -> None:
    cfg = load_config()
    qpath = tmp_path / "queue.json"

    # At 11:25 VN time, 11:30 is only 5 min ahead (< 10 min lead), so first slot must be 19:30 today
    now = datetime(2026, 12, 13, 11, 25, tzinfo=VN_TZ)
    j1 = _prepare_job_dir(tmp_path, "job_01")
    e1 = schedule_job(j1, config=cfg, queue_path=qpath, now=now)
    assert e1["scheduled_at"] == "2026-12-13T19:30:00+07:00"

    # Second job must not collide -> next day 11:30
    j2 = _prepare_job_dir(tmp_path, "job_02")
    e2 = schedule_job(j2, config=cfg, queue_path=qpath, now=now)
    assert e2["scheduled_at"] == "2026-12-14T11:30:00+07:00"

    # Third job -> next day 19:30
    j3 = _prepare_job_dir(tmp_path, "job_03")
    e3 = schedule_job(j3, config=cfg, queue_path=qpath, now=now)
    assert e3["scheduled_at"] == "2026-12-14T19:30:00+07:00"

    # Duplicate active job_id rejected
    with pytest.raises(ValueError, match="already scheduled"):
        schedule_job(j1, config=cfg, queue_path=qpath, now=now)

    # Check due_only filtering
    assert len(list_queue(queue_path=qpath, due_only=False, config=cfg)) == 3
    assert len(list_queue(queue_path=qpath, due_only=True, now=now, config=cfg)) == 0
    later = datetime(2026, 12, 13, 19, 31, tzinfo=VN_TZ)
    due = list_queue(queue_path=qpath, due_only=True, now=later, config=cfg)
    assert [d["job_id"] for d in due] == ["job_01"]


def test_publish_due_fallback_manual_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TIKTOK_ACCESS_TOKEN", raising=False)
    cfg = load_config()
    qpath = tmp_path / "queue.json"
    j1 = _prepare_job_dir(tmp_path, "job_fallback")

    sched_now = datetime(2026, 12, 13, 10, 0, tzinfo=VN_TZ)
    schedule_job(j1, config=cfg, queue_path=qpath, now=sched_now)

    pub_now = datetime(2026, 12, 13, 11, 35, tzinfo=VN_TZ)
    summary = publish_due_jobs(queue_path=qpath, now=pub_now, config=cfg, env_file=tmp_path / "nonexistent.env")

    assert summary["due_count"] == 1
    assert summary["tiktok_api_configured"] is False
    assert summary["results"][0]["status"] == "ready_for_manual_upload"

    pkg = j1 / "ready_to_post.txt"
    assert pkg.exists()
    txt = pkg.read_text(encoding="utf-8")
    assert "Caption sản phẩm tiếng Việt gọn gàng." in txt
    assert "#tiktokshop" in txt
    assert "https://shop.tiktok.com/view/product/999" in txt


def test_publish_due_with_tiktok_inbox_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "test_access_token_xyz")
    cfg = load_config()
    qpath = tmp_path / "queue.json"
    j1 = _prepare_job_dir(tmp_path, "job_api_ok")

    sched_now = datetime(2026, 12, 13, 10, 0, tzinfo=VN_TZ)
    schedule_job(j1, config=cfg, queue_path=qpath, now=sched_now)

    mock_post_resp = MagicMock()
    mock_post_resp.raise_for_status.return_value = None
    mock_post_resp.json.return_value = {
        "data": {
            "publish_id": "v_inbox_pub_12345",
            "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=abc",
        },
        "error": {"code": "ok", "message": ""},
    }

    mock_put_resp = MagicMock()
    mock_put_resp.status_code = 201
    mock_put_resp.text = "Created"

    pub_now = datetime(2026, 12, 13, 11, 35, tzinfo=VN_TZ)
    with (
        patch("src.scheduler_publish.requests.post", return_value=mock_post_resp) as m_post,
        patch("src.scheduler_publish.requests.put", return_value=mock_put_resp) as m_put,
    ):
        summary = publish_due_jobs(queue_path=qpath, now=pub_now, config=cfg, env_file=tmp_path / "no.env")

    assert summary["processed_count"] == 1
    assert summary["tiktok_api_configured"] is True
    assert summary["results"][0]["status"] == "published_to_inbox"
    assert summary["results"][0]["publish_result"]["publish_id"] == "v_inbox_pub_12345"
    m_post.assert_called_once()
    m_put.assert_called_once()
    assert "/v2/post/publish/inbox/video/init/" in m_post.call_args.args[0]
    assert m_put.call_args.kwargs["headers"]["Content-Range"].startswith("bytes 0-")


def test_oauth_helpers() -> None:
    info = build_tiktok_auth_url(
        client_key="ck_demo",
        redirect_uri="http://localhost:8765/callback",
        scopes=["video.upload", "video.publish"],
        state="fixed_state",
    )
    assert "https://www.tiktok.com/v2/auth/authorize/" in info["auth_url"]
    assert "client_key=ck_demo" in info["auth_url"]
    assert "state=fixed_state" in info["auth_url"]

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"access_token": "tok_123", "refresh_token": "ref_456"}
    with patch("src.scheduler_publish.requests.post", return_value=mock_resp) as m_post:
        tok = exchange_tiktok_code(
            code="auth_code_1",
            client_key="ck_demo",
            client_secret="cs_demo",
            redirect_uri="http://localhost:8765/callback",
        )
    assert tok["access_token"] == "tok_123"
    m_post.assert_called_once()


def test_find_next_golden_slot_next_day_after_last_slot() -> None:
    cfg = load_config()
    now = datetime(2026, 12, 13, 19, 25, tzinfo=VN_TZ)
    slot = find_next_golden_slot([], config=cfg, now=now)
    assert slot.isoformat() == "2026-12-14T11:30:00+07:00"
