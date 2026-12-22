"""CLI integration tests for cli.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import cli
from src.config import write_json_atomic


def _create_sample_job(job_dir: Path, bad: bool = False) -> Path:
    job_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "job_id": "cli_test_01",
        "product_name": "Bình Giữ Nhiệt Inox 316",
        "category": "home_living",
        "hook_banner": "BÌNH GIỮ NHIỆT GỌN NHẸ",
        "caption": "Đặt mua trên Shopee ngay" if bad else "Bình giữ nhiệt inox 316 gọn nhẹ tiện mang đi làm.",
        "hashtags": ["#binhgiunhiet", "#inox316", "#tiktokshop"],
        "cart_url": "https://shop.tiktok.com/view/product/1001",
        "scenes": [
            {
                "id": "s1",
                "image": "scenes/s1.png",
                "narration": "Nắng nóng mà nước đá tan nhanh quá? Xem ngay mẫu bình giữ nhiệt gọn nhẹ này nhé!",
            },
            {
                "id": "s2",
                "image": "scenes/s2.png",
                "narration": "Lõi inox 316 dày dặn giữ lạnh suốt nhiều giờ, nắp bật một chạm có khóa chống tràn cực kỳ tiện lợi.",
            },
            {
                "id": "s3",
                "image": "scenes/s3.png",
                "narration": "Bấm ngay giỏ hàng góc trái màn hình để chọn màu bạn yêu thích với mức giá ưu đãi hôm nay nhé!",
                "cta_arrow": True,
            },
        ],
    }
    jpath = job_dir / "job.json"
    write_json_atomic(jpath, payload)
    return jpath


def test_cli_check_policy_pass_and_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good_job = _create_sample_job(tmp_path / "good", bad=False)
    rc = cli.main(["check-policy", str(good_job), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "PASS"

    bad_job = _create_sample_job(tmp_path / "bad", bad=True)
    rc2 = cli.main(["check-policy", str(bad_job), "--json"])
    assert rc2 == 2
    out2 = json.loads(capsys.readouterr().out)
    assert out2["status"] == "FAIL"
    assert any(e["code"] == "RIVAL_PLATFORM" for e in out2["errors"])


def test_cli_schedule_queue_and_publish_due(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TIKTOK_ACCESS_TOKEN", raising=False)
    jdir = tmp_path / "job_ready"
    _create_sample_job(jdir, bad=False)
    write_json_atomic(jdir / "policy_report.json", {"status": "PASS"})
    write_json_atomic(jdir / "qc_report.json", {"status": "PASS"})
    (jdir / "final.mp4").write_bytes(b"MP4DATA")

    qpath = tmp_path / "queue.json"
    rc = cli.main(["schedule", str(jdir), "--queue", str(qpath), "--json"])
    assert rc == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["status"] == "scheduled"

    rc_q = cli.main(["queue", "--queue", str(qpath), "--json"])
    assert rc_q == 0
    items = json.loads(capsys.readouterr().out)
    assert len(items) == 1

    rc_due = cli.main(["queue", "--due-only", "--queue", str(qpath), "--json"])
    assert rc_due == 0
    due_items = json.loads(capsys.readouterr().out)
    assert due_items == []

    # Force scheduled_at into the past so publish-due triggers fallback package
    items[0]["scheduled_at"] = "2020-01-01T11:30:00+07:00"
    write_json_atomic(qpath, items)

    rc_pub = cli.main(["publish-due", "--queue", str(qpath), "--env-file", str(tmp_path / "no.env"), "--json"])
    assert rc_pub == 0
    pub_out = json.loads(capsys.readouterr().out)
    assert pub_out["processed_count"] == 1
    assert pub_out["results"][0]["status"] == "ready_for_manual_upload"
    assert (jdir / "ready_to_post.txt").exists()


def test_cli_tiktok_auth_url(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(
        [
            "tiktok-auth-url",
            "--client-key",
            "demo_key_123",
            "--redirect-uri",
            "http://localhost:8765/callback",
            "--json",
        ]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "demo_key_123" in data["auth_url"]
