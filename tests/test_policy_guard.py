"""Unit tests for src/policy_guard.py."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from src.config import read_json
from src.policy_guard import check_job_file, check_job_policy, count_words, is_valid_tiktok_url


def _make_clean_job() -> dict:
    return {
        "job_id": "test_clean_01",
        "product_name": "Bình Giữ Nhiệt Inox 316",
        "category": "home_living",
        "hook_banner": "BÌNH GIỮ NHIỆT INOX 316 GỌN NHẸ",
        "caption": "Bình giữ nhiệt inox 316 giá chỉ 199.000đ, giữ lạnh lâu, mang đi làm cực tiện.",
        "hashtags": ["#binhgiunhiet", "#inox316", "#dogiadung", "#tiktokshop"],
        "cart_url": "https://shop.tiktok.com/view/product/1234567890",
        "scenes": [
            {
                "id": "scene_01",
                "image": "scenes/s1.png",
                "narration": "Nắng nóng mà nước đá tan nhanh quá? Xem ngay bình giữ nhiệt inox 316 gọn nhẹ này!",
            },
            {
                "id": "scene_02",
                "image": "scenes/s2.png",
                "narration": "Lõi inox 316 dày dặn giúp giữ lạnh suốt nhiều giờ liên tục mà không bị đọng sương ngoài thân bình.",
            },
            {
                "id": "scene_03",
                "image": "scenes/s3.png",
                "narration": "Nắp bật một chạm có khóa gài an toàn và gioăng silicon kín khít giúp chống tràn khi bỏ trong ba lô.",
            },
            {
                "id": "scene_04",
                "image": "scenes/s4.png",
                "narration": "Thiết kế tối giản nhẹ tay, dễ dàng vệ sinh và phù hợp cho cả học sinh, sinh viên lẫn dân văn phòng.",
            },
            {
                "id": "scene_05",
                "image": "scenes/s5.png",
                "narration": "Bấm ngay vào giỏ hàng góc trái màn hình để chọn màu bạn yêu thích với mức giá ưu đãi hôm nay nhé!",
                "cta_arrow": True,
            },
        ],
    }


def test_clean_job_passes_and_writes_report(tmp_path: Path) -> None:
    job = _make_clean_job()
    report_path = tmp_path / "policy_report.json"
    report = check_job_policy(job, output_path=report_path)

    assert report["status"] == "PASS"
    assert report["summary"]["error_count"] == 0
    assert report["metrics"]["cart_url_valid"] is True
    assert report["metrics"]["hook_word_count"] <= 22
    assert report["metrics"]["hashtag_count"] == 4
    assert report_path.exists()
    saved = read_json(report_path)
    assert saved["status"] == "PASS"


@pytest.mark.parametrize(
    "bad_phrase",
    [
        "Sản phẩm chữa khỏi đau dạ dày ngay lập tức.",
        "Kem này trị dứt điểm mọi vấn đề về da.",
        "Tinh chất đặc trị chuyên sâu tại nhà.",
        "Cam kết 100% hiệu quả cho mọi người dùng.",
        "Mua ngay, cam kết hoàn tiền nếu không thích.",
        "Trà giảm cân thần tốc chỉ trong một tuần.",
        "Kem trắng da cấp tốc bật tông siêu nhanh.",
        "Giá rẻ nhất thị trường không đâu bằng.",
        "Đây là hàng fake loại 1 nhưng rất bền.",
        "Mẫu giày hàng rep 1:1 chuẩn từng đường kim.",
    ],
)
def test_blocks_medical_overclaims_and_counterfeit(bad_phrase: str) -> None:
    job = _make_clean_job()
    job["scenes"][1]["narration"] = bad_phrase
    report = check_job_policy(job)
    assert report["status"] == "FAIL"
    assert any(
        e["code"] in ("MEDICAL_CLAIM", "ABSOLUTE_OVERCLAIM", "COUNTERFEIT_CLAIM")
        for e in report["errors"]
    )


@pytest.mark.parametrize(
    "rival",
    ["Shopee", "Lazada", "Tiki", "Sendo", "Facebook", "Zalo", "Telegram"],
)
def test_blocks_rival_platforms(rival: str) -> None:
    job = _make_clean_job()
    job["caption"] = f"Đặt hàng nhanh hơn qua {rival} nhé mọi người."
    report = check_job_policy(job)
    assert report["status"] == "FAIL"
    assert any(e["code"] == "RIVAL_PLATFORM" for e in report["errors"])


def test_blocks_phone_numbers_but_allows_vnd_prices() -> None:
    job = _make_clean_job()
    job["caption"] = "Giá ưu đãi 199.000đ hoặc combo 1.250.000đ cực hời."
    assert check_job_policy(job)["status"] == "PASS"

    job_phone = copy.deepcopy(job)
    job_phone["caption"] = "Gọi ngay 0912.345.678 để đặt mua trực tiếp."
    report = check_job_policy(job_phone)
    assert report["status"] == "FAIL"
    assert any(e["code"] == "PHONE_NUMBER" for e in report["errors"])


def test_blocks_external_urls_and_invalid_cart_url() -> None:
    job = _make_clean_job()
    job["caption"] = "Xem chi tiết tại https://example-shop.vn/san-pham"
    report = check_job_policy(job)
    assert report["status"] == "FAIL"
    assert any(e["code"] == "EXTERNAL_URL" for e in report["errors"])

    job2 = _make_clean_job()
    job2["cart_url"] = "https://shopee.vn/product/123"
    report2 = check_job_policy(job2)
    assert report2["status"] == "FAIL"
    assert report2["metrics"]["cart_url_valid"] is False
    assert any(e["code"] == "INVALID_CART_URL" for e in report2["errors"])


def test_strict_mode_for_cosmetics_health_food() -> None:
    job = _make_clean_job()
    job["category"] = "cosmetics"
    job["scenes"][1]["narration"] = "Sữa rửa mặt dịu nhẹ giúp hỗ trợ làm sạch bụi bẩn và giữ ẩm cho làn da mềm mịn."
    report_ok = check_job_policy(job)
    assert report_ok["strict_mode"] is True
    assert report_ok["status"] == "PASS"

    job_bad = copy.deepcopy(job)
    job_bad["scenes"][1]["narration"] = "Gel này trị mụn và kích trắng siêu tốc sau 3 ngày hết sạch."
    report_bad = check_job_policy(job_bad)
    assert report_bad["strict_mode"] is True
    assert report_bad["status"] == "FAIL"
    assert any(e["code"] == "STRICT_MEDICAL_BEAUTY" for e in report_bad["errors"])


def test_hook_word_count_warning_and_error() -> None:
    job = _make_clean_job()
    # 25 words -> warning (> 22)
    job["scenes"][0]["narration"] = (
        "Bạn có đang gặp tình trạng nước đá tan rất nhanh mỗi khi mang bình nước ra ngoài trời nắng nóng vào buổi trưa hôm nay không?"
    )
    assert 22 < count_words(job["scenes"][0]["narration"]) <= 32
    report = check_job_policy(job)
    assert any(w["code"] == "HOOK_WORD_COUNT" for w in report["warnings"])

    # > 32 words -> error
    job["scenes"][0]["narration"] += " Hãy dừng lại vài giây để xem chi tiết cấu tạo hai lớp chân không cách nhiệt cực kỳ bền bỉ của mẫu bình mới ra mắt này nhé."
    report2 = check_job_policy(job)
    assert report2["status"] == "FAIL"
    assert any(e["code"] == "HOOK_TOO_LONG" for e in report2["errors"])


def test_check_job_file_helper(tmp_path: Path) -> None:
    import json

    job_file = tmp_path / "job.json"
    job_file.write_text(json.dumps(_make_clean_job(), ensure_ascii=False), encoding="utf-8")
    report = check_job_file(job_file)
    assert report["status"] == "PASS"
    assert (tmp_path / "policy_report.json").exists()


def test_valid_tiktok_url_checker() -> None:
    assert is_valid_tiktok_url("https://shop.tiktok.com/view/product/123")
    assert is_valid_tiktok_url("https://vt.tiktok.com/ZSY12345/")
    assert is_valid_tiktok_url("https://www.tiktok.com/@brand/video/123")
    assert not is_valid_tiktok_url("http://shop.tiktok.com/view/product/123")
    assert not is_valid_tiktok_url("https://evil-tiktok.com/fake")
    assert not is_valid_tiktok_url("")
