"""Unit tests for src/scheduler_publish.py."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

import cli
from src.config import load_config, read_json, write_json_atomic
from src.scheduler_publish import (
    TIKTOK_INBOX_INIT_URL,
    TIKTOK_TOKEN_URL,
    build_tiktok_auth_url,
    exchange_tiktok_code,
    find_next_golden_slot,
    list_queue,
    publish_due_jobs,
    refresh_tiktok_access_token,
    schedule_job,
    upload_video_to_tiktok_inbox,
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


def _write_sample_env(env_path: Path, access_token: str, refresh_token: str) -> None:
    content = (
        "# TikTok Open API credentials\n"
        "# Keep comments intact\n"
        "TIKTOK_CLIENT_KEY=ck_live_key_123\n"
        "TIKTOK_CLIENT_SECRET=cs_super_secret_999\n"
        f"TIKTOK_ACCESS_TOKEN={access_token}\n"
        f"TIKTOK_REFRESH_TOKEN={refresh_token}\n"
        "TIKTOK_REDIRECT_URI=http://localhost:8765/callback\n"
        "\n"
        "# Other unrelated config\n"
        "TIKTOK_PUBLISH_MODE=inbox\n"
        "CUSTOM_NOTE=hello_world\n"
    )
    env_path.write_text(content, encoding="utf-8")


def _make_response(status_code: int, payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.text = json.dumps(payload)
    if status_code >= 400:
        import requests

        resp.raise_for_status.side_effect = requests.HTTPError(
            f"{status_code} Client Error", response=resp
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


def test_refresh_tiktok_access_token_atomic_env_update_and_preserves_comments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    old_access = "act.old_expired_token_111"
    old_refresh = "rft.old_refresh_token_222"
    new_access = "act.fresh_access_token_333"
    new_refresh = "rft.rotated_refresh_token_444"
    _write_sample_env(env_file, access_token=old_access, refresh_token=old_refresh)

    mock_refresh_resp = _make_response(
        200,
        {
            "open_id": "open_user_1",
            "scope": "video.upload,video.publish",
            "access_token": new_access,
            "expires_in": 7200,
            "refresh_token": new_refresh,
            "refresh_expires_in": 15552000,
            "token_type": "Bearer",
        },
    )

    with patch("src.scheduler_publish.requests.post", return_value=mock_refresh_resp) as m_post:
        meta = refresh_tiktok_access_token(env_path=env_file)

    assert meta == {
        "ok": True,
        "expires_in": 7200,
        "refresh_expires_in": 15552000,
        "scope": "video.upload,video.publish",
        "refresh_token_updated": True,
    }
    meta_serialized = json.dumps(meta)
    for secret in (old_access, old_refresh, new_access, new_refresh, "cs_super_secret_999"):
        assert secret not in meta_serialized

    # Verify exact OAuth refresh request payload
    m_post.assert_called_once()
    assert m_post.call_args.args[0] == TIKTOK_TOKEN_URL
    assert m_post.call_args.kwargs["data"] == {
        "client_key": "ck_live_key_123",
        "client_secret": "cs_super_secret_999",
        "grant_type": "refresh_token",
        "refresh_token": old_refresh,
    }

    # Verify atomic .env update preserved comments, blank lines, and other keys
    updated_text = env_file.read_text(encoding="utf-8")
    assert "# TikTok Open API credentials" in updated_text
    assert "# Keep comments intact" in updated_text
    assert "# Other unrelated config" in updated_text
    assert "TIKTOK_CLIENT_KEY=ck_live_key_123" in updated_text
    assert "TIKTOK_CLIENT_SECRET=cs_super_secret_999" in updated_text
    assert f"TIKTOK_ACCESS_TOKEN={new_access}" in updated_text
    assert f"TIKTOK_REFRESH_TOKEN={new_refresh}" in updated_text
    assert "TIKTOK_REDIRECT_URI=http://localhost:8765/callback" in updated_text
    assert "TIKTOK_PUBLISH_MODE=inbox" in updated_text
    assert "CUSTOM_NOTE=hello_world" in updated_text
    assert old_access not in updated_text
    assert old_refresh not in updated_text
    # No leftover temporary files
    assert list(tmp_path.glob("*.tmp")) == []

    # When TikTok omits refresh_token in response, existing refresh_token stays untouched
    second_access = "act.second_access_token_555"
    mock_refresh_no_rot = _make_response(
        200,
        {
            "scope": "video.upload",
            "access_token": second_access,
            "expires_in": 7200,
            "refresh_expires_in": 15550000,
        },
    )
    with patch("src.scheduler_publish.requests.post", return_value=mock_refresh_no_rot):
        meta2 = refresh_tiktok_access_token(env_path=env_file)

    assert meta2["ok"] is True
    assert meta2["refresh_token_updated"] is False
    updated_text2 = env_file.read_text(encoding="utf-8")
    assert f"TIKTOK_ACCESS_TOKEN={second_access}" in updated_text2
    assert f"TIKTOK_REFRESH_TOKEN={new_refresh}" in updated_text2


def test_publish_due_auto_refresh_on_401_and_retry_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    cfg = load_config()
    qpath = tmp_path / "queue.json"
    env_file = tmp_path / ".env"
    old_access = "act.expired_access_token_aaa"
    old_refresh = "rft.initial_refresh_token_bbb"
    new_access = "act.refreshed_access_token_ccc"
    new_refresh = "rft.rotated_refresh_token_ddd"
    _write_sample_env(env_file, access_token=old_access, refresh_token=old_refresh)

    j1 = _prepare_job_dir(tmp_path, "job_auto_refresh_401")
    sched_now = datetime(2026, 12, 13, 10, 0, tzinfo=VN_TZ)
    schedule_job(j1, config=cfg, queue_path=qpath, now=sched_now)

    resp_401 = _make_response(
        401,
        {
            "error": {
                "code": "access_token_invalid",
                "message": "The access token is invalid or expired.",
                "log_id": "log_401_test",
            }
        },
    )
    resp_refresh = _make_response(
        200,
        {
            "access_token": new_access,
            "refresh_token": new_refresh,
            "expires_in": 7200,
            "refresh_expires_in": 15552000,
            "scope": "video.upload,video.publish",
        },
    )
    resp_init_ok = _make_response(
        200,
        {
            "data": {
                "publish_id": "v_inbox_refreshed_999",
                "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=retry1",
            },
            "error": {"code": "ok", "message": ""},
        },
    )
    mock_put_resp = MagicMock()
    mock_put_resp.status_code = 201
    mock_put_resp.text = "Created"

    pub_now = datetime(2026, 12, 13, 11, 35, tzinfo=VN_TZ)
    with (
        patch(
            "src.scheduler_publish.requests.post",
            side_effect=[resp_401, resp_refresh, resp_init_ok],
        ) as m_post,
        patch("src.scheduler_publish.requests.put", return_value=mock_put_resp) as m_put,
    ):
        summary = publish_due_jobs(queue_path=qpath, now=pub_now, config=cfg, env_file=env_file)

    assert summary["processed_count"] == 1
    assert summary["tiktok_api_configured"] is True
    assert summary["token_refreshed"] is True
    res0 = summary["results"][0]
    assert res0["status"] == "published_to_inbox"
    assert res0["publish_result"]["publish_id"] == "v_inbox_refreshed_999"
    assert res0["publish_result"]["token_refreshed"] is True

    # Verify call sequence: init (old token) -> oauth refresh -> init (new token) -> PUT
    assert m_post.call_count == 3
    assert m_post.call_args_list[0].args[0] == TIKTOK_INBOX_INIT_URL
    assert m_post.call_args_list[0].kwargs["headers"]["Authorization"] == f"Bearer {old_access}"
    assert m_post.call_args_list[1].args[0] == TIKTOK_TOKEN_URL
    assert m_post.call_args_list[2].args[0] == TIKTOK_INBOX_INIT_URL
    assert m_post.call_args_list[2].kwargs["headers"]["Authorization"] == f"Bearer {new_access}"
    m_put.assert_called_once()

    # Verify .env was atomically updated while preserving comments & unrelated keys
    env_text = env_file.read_text(encoding="utf-8")
    assert f"TIKTOK_ACCESS_TOKEN={new_access}" in env_text
    assert f"TIKTOK_REFRESH_TOKEN={new_refresh}" in env_text
    assert "# TikTok Open API credentials" in env_text
    assert "CUSTOM_NOTE=hello_world" in env_text

    # Verify raw tokens & client_secret NEVER leak into summary, publish_result, or queue.json
    summary_json = json.dumps(summary)
    queue_json = json.dumps(read_json(qpath))
    for secret in (old_access, old_refresh, new_access, new_refresh, "cs_super_secret_999"):
        assert secret not in summary_json
        assert secret not in queue_json


def test_publish_due_auto_refresh_on_token_expired_and_only_retries_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    cfg = load_config()
    qpath = tmp_path / "queue.json"
    env_file = tmp_path / ".env"
    old_access = "act.expired_200_tok_111"
    old_refresh = "rft.refresh_200_tok_222"
    new_access = "act.still_rejected_tok_333"
    _write_sample_env(env_file, access_token=old_access, refresh_token=old_refresh)

    j1 = _prepare_job_dir(tmp_path, "job_retry_once_limit")
    sched_now = datetime(2026, 12, 13, 10, 0, tzinfo=VN_TZ)
    schedule_job(j1, config=cfg, queue_path=qpath, now=sched_now)

    # First attempt returns HTTP 200 with TikTok error code token_expired; retry returns 401 echoing secret
    resp_expired = _make_response(
        200,
        {
            "error": {
                "code": "token_expired",
                "message": f"Expired token {old_access}",
                "log_id": "log_exp_1",
            }
        },
    )
    resp_refresh = _make_response(
        200,
        {
            "access_token": new_access,
            "expires_in": 7200,
            "scope": "video.upload",
        },
    )
    resp_retry_401 = _make_response(
        401,
        {
            "error": {
                "code": "access_token_invalid",
                "message": f"Rejected Bearer {new_access} and secret cs_super_secret_999",
                "log_id": "log_401_2",
            }
        },
    )

    pub_now = datetime(2026, 12, 13, 11, 35, tzinfo=VN_TZ)
    with patch(
        "src.scheduler_publish.requests.post",
        side_effect=[resp_expired, resp_refresh, resp_retry_401],
    ) as m_post:
        summary = publish_due_jobs(queue_path=qpath, now=pub_now, config=cfg, env_file=env_file)

    # Refresh must have been attempted exactly ONCE (3 POST calls total: init -> refresh -> init)
    assert m_post.call_count == 3
    res0 = summary["results"][0]
    assert res0["status"] == "ready_for_manual_upload"
    assert res0["publish_result"]["mode"] == "manual_fallback_after_api_error"

    # Secrets must be scrubbed from publish_result AND ready_to_post.txt
    summary_json = json.dumps(summary)
    pkg_text = (j1 / "ready_to_post.txt").read_text(encoding="utf-8")
    for secret in (old_access, old_refresh, new_access, "cs_super_secret_999"):
        assert secret not in summary_json
        assert secret not in pkg_text
    assert "[REDACTED]" in res0["publish_result"]["error"]


def test_publish_due_proactive_refresh_before_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    cfg = load_config()
    qpath = tmp_path / "queue.json"
    env_file = tmp_path / ".env"
    old_access = "act.stale_pre_refresh_111"
    old_refresh = "rft.pre_refresh_222"
    new_access = "act.proactive_fresh_333"
    _write_sample_env(env_file, access_token=old_access, refresh_token=old_refresh)

    j1 = _prepare_job_dir(tmp_path, "job_proactive_refresh")
    schedule_job(j1, config=cfg, queue_path=qpath, now=datetime(2026, 12, 13, 10, 0, tzinfo=VN_TZ))

    resp_refresh = _make_response(
        200,
        {
            "access_token": new_access,
            "expires_in": 7200,
            "refresh_expires_in": 15552000,
            "scope": "video.upload,video.publish",
        },
    )
    resp_init_ok = _make_response(
        200,
        {
            "data": {
                "publish_id": "v_inbox_proactive_1",
                "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=p1",
            },
            "error": {"code": "ok", "message": ""},
        },
    )
    mock_put = MagicMock()
    mock_put.status_code = 201
    mock_put.text = "Created"

    with (
        patch("src.scheduler_publish.requests.post", side_effect=[resp_refresh, resp_init_ok]) as m_post,
        patch("src.scheduler_publish.requests.put", return_value=mock_put),
    ):
        summary = publish_due_jobs(
            queue_path=qpath,
            now=datetime(2026, 12, 13, 11, 35, tzinfo=VN_TZ),
            config=cfg,
            env_file=env_file,
            refresh_before_upload=True,
        )

    assert m_post.call_count == 2
    assert m_post.call_args_list[0].args[0] == TIKTOK_TOKEN_URL
    assert m_post.call_args_list[1].args[0] == TIKTOK_INBOX_INIT_URL
    assert m_post.call_args_list[1].kwargs["headers"]["Authorization"] == f"Bearer {new_access}"
    assert summary["results"][0]["status"] == "published_to_inbox"
    assert summary["token_refreshed"] is True
    assert new_access not in json.dumps(summary)


def test_upload_video_to_tiktok_inbox_direct_auto_refresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    old_access = "act.direct_old_111"
    old_refresh = "rft.direct_ref_222"
    new_access = "act.direct_new_333"
    _write_sample_env(env_file, access_token=old_access, refresh_token=old_refresh)
    video_file = tmp_path / "sample.mp4"
    video_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"1" * 512)

    resp_401 = _make_response(401, {"error": {"code": "access_token_invalid", "message": "expired"}})
    resp_refresh = _make_response(200, {"access_token": new_access, "expires_in": 7200})
    resp_ok = _make_response(
        200,
        {
            "data": {"publish_id": "v_direct_ok", "upload_url": "https://open-upload.tiktokapis.com/u"},
            "error": {"code": "ok"},
        },
    )
    mock_put = MagicMock()
    mock_put.status_code = 201
    mock_put.text = "Created"

    with (
        patch("src.scheduler_publish.requests.post", side_effect=[resp_401, resp_refresh, resp_ok]),
        patch("src.scheduler_publish.requests.put", return_value=mock_put),
    ):
        res = upload_video_to_tiktok_inbox(
            video_file,
            access_token=old_access,
            auto_refresh=True,
            env_path=env_file,
        )

    assert res["publish_id"] == "v_direct_ok"
    assert res["token_refreshed"] is True
    assert new_access not in json.dumps(res)


def test_cli_tiktok_refresh_token_outputs_only_non_secret_metadata(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    old_access = "act.cli_old_secret_111"
    old_refresh = "rft.cli_old_refresh_222"
    new_access = "act.cli_new_secret_333"
    new_refresh = "rft.cli_new_refresh_444"
    _write_sample_env(env_file, access_token=old_access, refresh_token=old_refresh)

    mock_refresh_resp = _make_response(
        200,
        {
            "access_token": new_access,
            "refresh_token": new_refresh,
            "expires_in": 7200,
            "refresh_expires_in": 15552000,
            "scope": "video.upload,video.publish",
        },
    )

    with patch("src.scheduler_publish.requests.post", return_value=mock_refresh_resp):
        rc = cli.main(["tiktok-refresh-token", "--env-file", str(env_file), "--json"])

    assert rc == 0
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert set(parsed.keys()) == {"ok", "expires_in", "refresh_expires_in", "scope"}
    assert parsed == {
        "ok": True,
        "expires_in": 7200,
        "refresh_expires_in": 15552000,
        "scope": "video.upload,video.publish",
    }
    combined_output = captured.out + captured.err
    for secret in (old_access, old_refresh, new_access, new_refresh, "cs_super_secret_999"):
        assert secret not in combined_output

    # Verify CLI error path also scrubs raw secrets
    err_resp = _make_response(
        400,
        {
            "error": "invalid_grant",
            "error_description": f"Bad refresh_token={new_refresh} client_secret=cs_super_secret_999",
            "log_id": "log_err_9",
        },
    )
    with patch("src.scheduler_publish.requests.post", return_value=err_resp):
        rc_err = cli.main(["tiktok-refresh-token", "--env-file", str(env_file), "--json"])

    assert rc_err == 1
    captured_err = capsys.readouterr()
    err_payload = json.loads(captured_err.out)
    assert err_payload["status"] == "ERROR"
    for secret in (old_access, old_refresh, new_access, new_refresh, "cs_super_secret_999"):
        assert secret not in captured_err.out
        assert secret not in captured_err.err
