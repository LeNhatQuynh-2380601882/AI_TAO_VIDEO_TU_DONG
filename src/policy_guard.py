"""Vietnamese TikTok Shop policy compliance checker.

Scans scene narration, hook_banner, caption, and hashtags for prohibited medical
or absolute overclaims, rival platform mentions, phone numbers, external non-TikTok
URLs, counterfeit terminology, strict-mode category claims, and metadata limits.
Writes policy_report.json into the job directory.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.config import read_json, write_json_atomic

STRICT_CATEGORIES = {
    "cosmetics",
    "cosmetic",
    "skincare",
    "beauty",
    "health",
    "healthcare",
    "supplement",
    "supplements",
    "food",
    "beverage",
    "functional_food",
    "my_pham",
    "mỹ phẩm",
    "suc_khoe",
    "sức khỏe",
    "thuc_pham",
    "thực phẩm",
    "thực phẩm chức năng",
}

ALLOWED_TIKTOK_DOMAINS = (
    "tiktok.com",
    "www.tiktok.com",
    "shop.tiktok.com",
    "vt.tiktok.com",
    "vm.tiktok.com",
    "m.tiktok.com",
)

# (code, regex_pattern, human_message)
MEDICAL_AND_OVERCLAIM_RULES: list[tuple[str, str, str]] = [
    ("MEDICAL_CLAIM", r"\bchữa\s+khỏi\b", "Cấm cam kết y tế 'chữa khỏi' trên TikTok Shop."),
    ("MEDICAL_CLAIM", r"\btrị\s+dứt\s+điểm\b", "Cấm cam kết y tế 'trị dứt điểm'."),
    ("MEDICAL_CLAIM", r"\bđặc\s+trị\b", "Cấm từ ngữ y tế 'đặc trị'."),
    ("MEDICAL_CLAIM", r"\bchữa\s+dứt\s+điểm\b", "Cấm cam kết y tế 'chữa dứt điểm'."),
    ("MEDICAL_CLAIM", r"\bđiều\s+trị\s+tận\s+gốc\b", "Cấm cam kết y tế 'điều trị tận gốc'."),
    ("MEDICAL_CLAIM", r"\bchữa\s+bách\s+bệnh\b", "Cấm phóng đại y tế 'chữa bách bệnh'."),
    ("MEDICAL_CLAIM", r"\bthần\s+dược\b", "Cấm phóng đại 'thần dược'."),
    ("MEDICAL_CLAIM", r"\bthuốc\s+tiên\b", "Cấm phóng đại 'thuốc tiên'."),
    ("MEDICAL_CLAIM", r"\bkhỏi\s+hẳn\b", "Cấm cam kết y tế tuyệt đối 'khỏi hẳn'."),
    ("MEDICAL_CLAIM", r"\bhết\s+hẳn\s+sau\b", "Cấm cam kết tuyệt đối 'hết hẳn sau...'."),
    ("MEDICAL_CLAIM", r"\b(?:chữa|trị)\s+(?:ung\s+thư|tiểu\s+đường|huyết\s+áp|đột\s+quỵ)\b", "Cấm quảng cáo chữa bệnh lý nghiêm trọng."),
    ("ABSOLUTE_OVERCLAIM", r"\b100%\s*hiệu\s+quả\b", "Cấm cam kết tuyệt đối '100% hiệu quả'."),
    ("ABSOLUTE_OVERCLAIM", r"\bhiệu\s+quả\s*100%\b", "Cấm cam kết tuyệt đối 'hiệu quả 100%'."),
    ("ABSOLUTE_OVERCLAIM", r"\bcam\s+kết\s+hoàn\s+tiền\b", "Cấm lời hứa ngoài nền tảng 'cam kết hoàn tiền'."),
    ("ABSOLUTE_OVERCLAIM", r"\bhoàn\s+tiền\s*(?:100|200|300)%\b", "Cấm lời hứa phóng đại 'hoàn tiền 100%'."),
    ("ABSOLUTE_OVERCLAIM", r"\bgiảm\s+cân\s+(?:thần\s+tốc|cấp\s+tốc)\b", "Cấm phóng đại 'giảm cân thần tốc/cấp tốc'."),
    ("ABSOLUTE_OVERCLAIM", r"\btrắng\s+da\s+(?:cấp\s+tốc|thần\s+tốc)\b", "Cấm phóng đại 'trắng da cấp tốc/thần tốc'."),
    ("ABSOLUTE_OVERCLAIM", r"\btrắng\s+(?:bật\s+tông\s+ngay|ngay\s+lần\s+đầu)\b", "Cấm cam kết trắng da tức thì."),
    ("ABSOLUTE_OVERCLAIM", r"\brẻ\s+nhất\s+(?:thị\s+trường|việt\s+nam|hệ\s+mặt\s+trời)\b", "Cấm so sánh nhất 'rẻ nhất thị trường'."),
    ("ABSOLUTE_OVERCLAIM", r"\btốt\s+nhất\s+(?:thị\s+trường|thế\s+giới|việt\s+nam)\b", "Cấm khẳng định tuyệt đối 'tốt nhất thị trường/thế giới'."),
    ("ABSOLUTE_OVERCLAIM", r"\bsố\s*1\s+(?:thị\s+trường|thế\s+giới|việt\s+nam)\b", "Cấm khẳng định 'số 1' không chứng minh."),
    ("ABSOLUTE_OVERCLAIM", r"\btuyệt\s+đối\s+an\s+toàn\b", "Cấm khẳng định 'tuyệt đối an toàn'."),
    ("ABSOLUTE_OVERCLAIM", r"\bkhông\s+tác\s+dụng\s+phụ\s*100%\b", "Cấm khẳng định 'không tác dụng phụ 100%'."),
    ("ABSOLUTE_OVERCLAIM", r"\bcam\s+kết\s+khỏi\b", "Cấm cam kết tuyệt đối 'cam kết khỏi'."),
    ("COUNTERFEIT_CLAIM", r"\bhàng\s+fake\b", "Cấm từ khóa hàng giả 'hàng fake'."),
    ("COUNTERFEIT_CLAIM", r"\bsuper\s*fake\b", "Cấm từ khóa hàng giả 'super fake'."),
    ("COUNTERFEIT_CLAIM", r"\bfake\s+loại\s*\d\b", "Cấm từ khóa hàng giả 'fake loại 1'."),
    ("COUNTERFEIT_CLAIM", r"\bhàng\s+rep\b", "Cấm từ khóa hàng nhái 'hàng rep'."),
    ("COUNTERFEIT_CLAIM", r"\brep\s*1[:\-]1\b", "Cấm từ khóa hàng nhái 'rep 1:1'."),
    ("COUNTERFEIT_CLAIM", r"\breplica\b", "Cấm từ khóa hàng nhái 'replica'."),
    ("COUNTERFEIT_CLAIM", r"\blike\s+auth\b", "Cấm từ khóa hàng nhái 'like auth'."),
    ("COUNTERFEIT_CLAIM", r"\bhàng\s+nhái\b", "Cấm từ khóa 'hàng nhái'."),
]

RIVAL_PLATFORM_RULES: list[tuple[str, str, str]] = [
    ("RIVAL_PLATFORM", r"\bshopee\b", "Cấm nhắc nền tảng đối thủ 'Shopee'."),
    ("RIVAL_PLATFORM", r"\blazada\b", "Cấm nhắc nền tảng đối thủ 'Lazada'."),
    ("RIVAL_PLATFORM", r"\btiki\b", "Cấm nhắc nền tảng đối thủ 'Tiki'."),
    ("RIVAL_PLATFORM", r"\bsendo\b", "Cấm nhắc nền tảng đối thủ 'Sendo'."),
    ("RIVAL_PLATFORM", r"\bfacebook\b", "Cấm điều hướng sang 'Facebook'."),
    ("RIVAL_PLATFORM", r"\bfb\.com\b", "Cấm điều hướng sang 'fb.com'."),
    ("RIVAL_PLATFORM", r"\bzalo\b", "Cấm điều hướng sang 'Zalo'."),
    ("RIVAL_PLATFORM", r"\btelegram\b", "Cấm điều hướng sang 'Telegram'."),
    ("RIVAL_PLATFORM", r"\bwhatsapp\b", "Cấm điều hướng sang 'WhatsApp'."),
    ("RIVAL_PLATFORM", r"\bmessenger\b", "Cấm điều hướng sang 'Messenger'."),
    ("RIVAL_PLATFORM", r"\binstagram\b", "Cấm điều hướng sang 'Instagram'."),
    ("OFF_PLATFORM_TX", r"\bchuyển\s+khoản\s+trực\s+tiếp\b", "Cấm điều hướng giao dịch ngoài TikTok Shop."),
]

STRICT_CATEGORY_RULES: list[tuple[str, str, str]] = [
    ("STRICT_MEDICAL_BEAUTY", r"\btrị\s+(?:mụn|nám|tàn\s+nhang|thâm|sẹo|gàu|rụng\s+tóc)\b", "Strict mode (mỹ phẩm/sức khỏe/thực phẩm): thay 'trị ...' bằng 'hỗ trợ cải thiện / chăm sóc'."),
    ("STRICT_MEDICAL_BEAUTY", r"\bxóa\s+(?:nhăn|nám|sẹo|thâm)\s*(?:vĩnh\s+viễn|tận\s+gốc|hoàn\s+toàn)?\b", "Strict mode: tránh cam kết 'xóa nhăn/nám/sẹo'."),
    ("STRICT_MEDICAL_BEAUTY", r"\b(?:đốt|tan)\s+mỡ\b", "Strict mode: cấm tuyên bố 'đốt mỡ / tan mỡ'."),
    ("STRICT_MEDICAL_BEAUTY", r"\bgiảm\s+\d+\s*kg\b", "Strict mode: cấm cam kết số kg giảm cân cụ thể."),
    ("STRICT_MEDICAL_BEAUTY", r"\bthải\s+độc\s+(?:gan|thận|cơ\s+thể)\b", "Strict mode: cấm tuyên bố y tế 'thải độc'."),
    ("STRICT_MEDICAL_BEAUTY", r"\bkích\s+trắng\b", "Strict mode: cấm từ khóa 'kích trắng'."),
    ("STRICT_MEDICAL_BEAUTY", r"\blột\s+trắng\b", "Strict mode: cấm từ khóa 'lột trắng'."),
    ("STRICT_MEDICAL_BEAUTY", r"\bdiệt\s+khuẩn\s*100%\b", "Strict mode: cấm tuyên bố 'diệt khuẩn 100%'."),
    ("STRICT_MEDICAL_BEAUTY", r"\bkhông\s+cần\s+ăn\s+kiêng\b", "Strict mode: cấm phóng đại giảm cân 'không cần ăn kiêng'."),
    ("STRICT_MEDICAL_BEAUTY", r"\btăng\s+chiều\s+cao\b", "Strict mode: cấm cam kết 'tăng chiều cao'."),
    ("STRICT_MEDICAL_BEAUTY", r"\bsau\s+(?:1\s+đêm|1\s+lần\s+dùng|3\s+ngày)\s+(?:hết|khỏi|trắng)\b", "Strict mode: cấm cam kết hiệu quả tức thì theo thời gian ngắn."),
]

# Vietnamese phone number patterns: 03/05/07/08/09/02 + 8-9 digits, or +84 + 9 digits
PHONE_PATTERN = re.compile(
    r"(?<!\d)(?:\+?84|0)(?:3|5|7|8|9|2\d)(?:[\s.\-]?\d){7,8}(?!\d)"
)

# URLs with scheme, www., or common link shorteners/domains
URL_PATTERN = re.compile(
    r"(?:https?://[^\s,;\)\"']+|www\.[^\s,;\)\"']+|(?<!@)\b(?:[a-z0-9-]+\.)+(?:com|vn|net|org|io|co|me|ly|ee|gg|shop|store|xyz)(?:/[^\s,;\)\"']*)?)",
    re.IGNORECASE,
)

# 3-Second Rule (Quy tắc 3 giây đầu): weak greeting/filler openers blocked at start of Scene 1
WEAK_HOOK_OPENER_PATTERNS: list[str] = [
    r"xin\s+chào",
    r"chào\s+các\s+bạn",
    r"chào\s+mọi\s+người",
    r"hello\s+mọi\s+người",
    r"hello\s+các\s+bạn",
    r"hi\s+mọi\s+người",
    r"hôm\s+nay\s+mình\s+sẽ",
    r"hôm\s+nay\s+em\s+sẽ",
    r"lại\s+là\s+mình\s+đây",
]

WEAK_HOOK_OPENER_REGEX = re.compile(
    r"^\s*[\"'“”‘’(\[\-—–…]*\s*(" + "|".join(WEAK_HOOK_OPENER_PATTERNS) + r")\b",
    re.IGNORECASE,
)

FIRST_CLAUSE_SPLIT_REGEX = re.compile(r"[.!?—,]")
HOOK_FIRST_CLAUSE_WARN_WORDS = 16


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def extract_first_clause(text: str) -> str:
    """Return text before the first sentence/clause delimiter (., !, ?, —, or ,)."""
    cleaned = _normalize(text).strip()
    if not cleaned:
        return ""
    return FIRST_CLAUSE_SPLIT_REGEX.split(cleaned, maxsplit=1)[0].strip()


def count_words(text: str) -> int:
    """Count Vietnamese/Latin words accurately."""
    cleaned = _normalize(text).strip()
    if not cleaned:
        return 0
    tokens = re.findall(r"[0-9A-Za-zÀ-ỹà-ỹ]+", cleaned)
    return len(tokens)


def is_valid_tiktok_url(url: str | None) -> bool:
    """Check whether URL is a valid https TikTok / TikTok Shop URL."""
    if not url or not isinstance(url, str):
        return False
    raw = url.strip()
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return host in ALLOWED_TIKTOK_DOMAINS or host.endswith(".tiktok.com")


def _extract_non_tiktok_urls(text: str) -> list[str]:
    bad: list[str] = []
    for match in URL_PATTERN.finditer(text):
        candidate = match.group(0).rstrip(".,!?;:")
        # Skip hashtag or version numbers like 2.0
        if re.fullmatch(r"\d+(?:\.\d+)+", candidate):
            continue
        url_for_parse = candidate if re.match(r"^https?://", candidate, re.I) else f"https://{candidate}"
        if not is_valid_tiktok_url(url_for_parse):
            bad.append(candidate)
    return bad


def _has_positive_duration(scene: dict[str, Any]) -> bool:
    """Return True when scene specifies a positive numeric duration_sec."""
    raw = scene.get("duration_sec")
    if raw is None or isinstance(raw, bool):
        return False
    try:
        return float(raw) > 0
    except (TypeError, ValueError):
        return False


def _scan_text_field(
    field_name: str,
    text: str,
    strict_mode: bool,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
    allow_tiktok_urls: bool = False,
) -> None:
    norm = _normalize(text)
    if not norm.strip():
        return

    for code, pattern, msg in MEDICAL_AND_OVERCLAIM_RULES:
        for m in re.finditer(pattern, norm, re.IGNORECASE):
            errors.append(
                {
                    "code": code,
                    "field": field_name,
                    "match": m.group(0),
                    "message": msg,
                }
            )

    for code, pattern, msg in RIVAL_PLATFORM_RULES:
        for m in re.finditer(pattern, norm, re.IGNORECASE):
            errors.append(
                {
                    "code": code,
                    "field": field_name,
                    "match": m.group(0),
                    "message": msg,
                }
            )

    if strict_mode:
        for code, pattern, msg in STRICT_CATEGORY_RULES:
            for m in re.finditer(pattern, norm, re.IGNORECASE):
                errors.append(
                    {
                        "code": code,
                        "field": field_name,
                        "match": m.group(0),
                        "message": msg,
                    }
                )

    for m in PHONE_PATTERN.finditer(norm):
        digits = re.sub(r"\D", "", m.group(0))
        if 9 <= len(digits) <= 11:
            errors.append(
                {
                    "code": "PHONE_NUMBER",
                    "field": field_name,
                    "match": m.group(0),
                    "message": "Cấm chèn số điện thoại cá nhân để điều hướng ngoài TikTok.",
                }
            )

    for bad_url in _extract_non_tiktok_urls(norm):
        errors.append(
            {
                "code": "EXTERNAL_URL",
                "field": field_name,
                "match": bad_url,
                "message": "Cấm chèn liên kết ngoài TikTok trong nội dung/caption/hashtag.",
            }
        )

    if not allow_tiktok_urls:
        for m in URL_PATTERN.finditer(norm):
            cand = m.group(0).rstrip(".,!?;:")
            url_for_parse = cand if re.match(r"^https?://", cand, re.I) else f"https://{cand}"
            if is_valid_tiktok_url(url_for_parse):
                warnings.append(
                    {
                        "code": "URL_IN_SPOKEN_TEXT",
                        "field": field_name,
                        "match": cand,
                        "message": "Không nên đọc URL trực tiếp trong lời thoại/banner.",
                    }
                )


def check_job_policy(
    job: dict[str, Any],
    strict: bool | None = None,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run TikTok Shop policy compliance audit on a job dict and optionally save policy_report.json."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    category = _normalize(str(job.get("category", "general"))).strip().lower()
    style = _normalize(str(job.get("style") or "standard")).strip().lower()
    is_red_split = style == "red_split_beatdrop"
    is_gradient_hero = style == "gradient_hero_beatdrop"
    is_beatdrop_preset = is_red_split or is_gradient_hero
    if strict is None:
        strict_mode = bool(job.get("strict_mode", False)) or (category in STRICT_CATEGORIES)
    else:
        strict_mode = bool(strict)

    scenes = job.get("scenes") or []
    if not isinstance(scenes, list) or len(scenes) == 0:
        errors.append(
            {
                "code": "NO_SCENES",
                "field": "scenes",
                "match": "",
                "message": "job.json phải có ít nhất 1 scene (khuyến nghị 5–6 scenes).",
            }
        )
    elif len(scenes) < 3 or len(scenes) > 8:
        warnings.append(
            {
                "code": "SCENE_COUNT_RANGE",
                "field": "scenes",
                "match": str(len(scenes)),
                "message": f"Số lượng scene hiện tại là {len(scenes)} (khuyến nghị 5–6 scenes cho video TikTok sản phẩm).",
            }
        )

    hook_banner = _normalize(str(job.get("hook_banner", "")))
    caption = _normalize(str(job.get("caption", "")))
    raw_hashtags = job.get("hashtags") or []
    hashtags = [_normalize(str(h)).strip() for h in raw_hashtags if str(h).strip()]
    cart_url = job.get("cart_url")

    # Scan fields
    if hook_banner:
        _scan_text_field("hook_banner", hook_banner, strict_mode, errors, warnings)
    else:
        warnings.append(
            {
                "code": "MISSING_HOOK_BANNER",
                "field": "hook_banner",
                "match": "",
                "message": "Thiếu hook_banner cho 5 giây đầu.",
            }
        )

    style_opts = job.get("style_options") if isinstance(job.get("style_options"), dict) else {}
    kicker_text = _normalize(str(style_opts.get("kicker_text", ""))).strip()
    if kicker_text:
        _scan_text_field("style_options.kicker_text", kicker_text, strict_mode, errors, warnings)

    _scan_text_field("caption", caption, strict_mode, errors, warnings, allow_tiktok_urls=True)

    for idx, tag in enumerate(hashtags):
        _scan_text_field(f"hashtags[{idx}]", tag, strict_mode, errors, warnings)
        if not tag.startswith("#"):
            warnings.append(
                {
                    "code": "HASHTAG_FORMAT",
                    "field": f"hashtags[{idx}]",
                    "match": tag,
                    "message": "Hashtag nên bắt đầu bằng ký tự '#'.",
                }
            )

    total_words = 0
    hook_word_count = 0
    hook_first_clause_word_count = 0
    is_music_showcase = (
        isinstance(scenes, list)
        and len(scenes) >= 2
        and all(
            not _normalize(str(sc.get("narration", ""))).strip()
            and (is_beatdrop_preset or _has_positive_duration(sc))
            for sc in scenes[1:]
        )
    )
    for idx, scene in enumerate(scenes):
        narration = _normalize(str(scene.get("narration", "")))
        field = f"scenes[{idx}].narration"
        if not narration.strip():
            # Scenes 2..N may be silent music-showcase / beat-drop visual cuts
            # (red_split_beatdrop & gradient_hero_beatdrop allow default duration; standard requires duration_sec > 0)
            if idx > 0 and (is_beatdrop_preset or _has_positive_duration(scene)):
                pass
            else:
                errors.append(
                    {
                        "code": "EMPTY_NARRATION",
                        "field": field,
                        "match": "",
                        "message": (
                            f"Scene {idx + 1} không có lời thoại (narration)."
                            if idx == 0 or is_beatdrop_preset
                            else f"Scene {idx + 1} không có lời thoại (narration) và thiếu duration_sec > 0 cho chế độ nhạc beat-drop."
                        ),
                    }
                )
        else:
            _scan_text_field(field, narration, strict_mode, errors, warnings)
            wc = count_words(narration)
            total_words += wc
            if idx == 0:
                hook_word_count = wc
                # 3-Second Rule (Quy tắc 3 giây đầu) checks on Scene 1 opener
                weak_match = WEAK_HOOK_OPENER_REGEX.match(narration)
                if weak_match:
                    matched_opener = weak_match.group(1)
                    errors.append(
                        {
                            "code": "WEAK_HOOK_OPENER",
                            "field": field,
                            "match": matched_opener,
                            "message": (
                                f"Quy tắc 3 giây đầu: cấm mở đầu Scene 1 bằng câu chào/dẫn thừa '{matched_opener}'. "
                                "Hãy vào thẳng nỗi đau, câu hỏi hoặc điểm gây tò mò ngay từ giây 0.0."
                            ),
                        }
                    )
                first_clause = extract_first_clause(narration)
                hook_first_clause_word_count = count_words(first_clause)
                if hook_first_clause_word_count > HOOK_FIRST_CLAUSE_WARN_WORDS:
                    warnings.append(
                        {
                            "code": "HOOK_FIRST_CLAUSE_LONG",
                            "field": field,
                            "match": str(hook_first_clause_word_count),
                            "message": (
                                f"Quy tắc 3 giây đầu: vế mở đầu Scene 1 có {hook_first_clause_word_count} từ (> {HOOK_FIRST_CLAUSE_WARN_WORDS} từ). "
                                "Nên rút gọn hook 0–3s còn 10–14 từ ngắn gọn, dứt khoát để giữ người xem."
                            ),
                        }
                    )

        # Optional on-screen text fields (always scanned even on silent visual scenes)
        for extra_key in ("cta_text", "overlay_text", "subtitle_override", "label"):
            if scene.get(extra_key):
                _scan_text_field(
                    f"scenes[{idx}].{extra_key}",
                    str(scene[extra_key]),
                    strict_mode,
                    errors,
                    warnings,
                )

    # Hook word count target
    if is_red_split:
        hook_word_limit = 50
        if scenes and hook_word_count > hook_word_limit:
            errors.append(
                {
                    "code": "HOOK_TOO_LONG",
                    "field": "scenes[0].narration",
                    "match": str(hook_word_count),
                    "message": f"Lời thoại Scene 1 (red_split_beatdrop) quá dài ({hook_word_count} từ > {hook_word_limit} từ).",
                }
            )
    else:
        hook_word_limit = 22
        if scenes and hook_word_count > hook_word_limit:
            warnings.append(
                {
                    "code": "HOOK_WORD_COUNT",
                    "field": "scenes[0].narration",
                    "match": str(hook_word_count),
                    "message": f"Lời thoại Scene 1 (Hook 5s) có {hook_word_count} từ (mục tiêu <= {hook_word_limit} từ để đọc gọn trong 5 giây).",
                }
            )
            if hook_word_count > 32:
                errors.append(
                    {
                        "code": "HOOK_TOO_LONG",
                        "field": "scenes[0].narration",
                        "match": str(hook_word_count),
                        "message": f"Lời thoại Hook quá dài ({hook_word_count} từ > 32 từ), không vừa khung 5 giây đầu.",
                    }
                )

    hook_banner_wc = count_words(hook_banner)
    if hook_banner_wc > (18 if is_beatdrop_preset else 14):
        warnings.append(
            {
                "code": "HOOK_BANNER_LONG",
                "field": "hook_banner",
                "match": str(hook_banner_wc),
                "message": f"hook_banner có {hook_banner_wc} từ (nên <= 12 từ để hiển thị đẹp trong 1–2 dòng).",
            }
        )

    # Total word count check
    if is_red_split:
        if total_words < 5:
            errors.append(
                {
                    "code": "TOTAL_WORDS_TOO_SHORT",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại quá ít ({total_words} từ) cho mở đầu hook.",
                }
            )
        elif total_words > 220:
            errors.append(
                {
                    "code": "TOTAL_WORDS_TOO_LONG",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại quá dài ({total_words} từ), dễ vượt quá 60 giây.",
                }
            )
    elif is_music_showcase:
        # 3-second-only voice hook (Scenes 2..N are pure music showcase): allow >= 6 words with no short-word warning
        if total_words < 6:
            errors.append(
                {
                    "code": "TOTAL_WORDS_TOO_SHORT",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại quá ít ({total_words} từ; tối thiểu 6 từ cho hook 3 giây đầu).",
                }
            )
        elif total_words > 220:
            errors.append(
                {
                    "code": "TOTAL_WORDS_TOO_LONG",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại quá dài ({total_words} từ), dễ vượt quá 60 giây.",
                }
            )
    else:
        # 15-60s Vietnamese narration at +10% ~ 45-195 words
        if total_words < 25:
            errors.append(
                {
                    "code": "TOTAL_WORDS_TOO_SHORT",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại quá ít ({total_words} từ), video dễ dưới 15 giây.",
                }
            )
        elif total_words < 45:
            warnings.append(
                {
                    "code": "TOTAL_WORDS_SHORT",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại hơi ngắn ({total_words} từ; khuyến nghị 55–165 từ cho video 20–50s).",
                }
            )
        elif total_words > 220:
            errors.append(
                {
                    "code": "TOTAL_WORDS_TOO_LONG",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại quá dài ({total_words} từ), dễ vượt quá 60 giây.",
                }
            )
        elif total_words > 175:
            warnings.append(
                {
                    "code": "TOTAL_WORDS_LONG",
                    "field": "scenes",
                    "match": str(total_words),
                    "message": f"Tổng số từ lời thoại khá dài ({total_words} từ; khuyến nghị <= 175 từ).",
                }
            )

    # Hashtag count check
    hashtag_count = len(hashtags)
    if hashtag_count == 0:
        warnings.append(
            {
                "code": "NO_HASHTAGS",
                "field": "hashtags",
                "match": "0",
                "message": "Chưa có hashtag (khuyến nghị 3–6 hashtag liên quan sản phẩm).",
            }
        )
    elif hashtag_count > 10:
        errors.append(
            {
                "code": "TOO_MANY_HASHTAGS",
                "field": "hashtags",
                "match": str(hashtag_count),
                "message": f"Quá nhiều hashtag ({hashtag_count} > 10), dễ bị TikTok giảm phân phối.",
            }
        )
    elif hashtag_count < 3 or hashtag_count > 8:
        warnings.append(
            {
                "code": "HASHTAG_COUNT_RANGE",
                "field": "hashtags",
                "match": str(hashtag_count),
                "message": f"Số lượng hashtag là {hashtag_count} (khuyến nghị 3–8 hashtag).",
            }
        )

    # Valid cart_url check
    cart_url_valid = is_valid_tiktok_url(cart_url)
    if not cart_url or not str(cart_url).strip():
        errors.append(
            {
                "code": "MISSING_CART_URL",
                "field": "cart_url",
                "match": "",
                "message": "Thiếu cart_url (link sản phẩm TikTok Shop hợp lệ bắt đầu bằng https://...tiktok.com).",
            }
        )
    elif not cart_url_valid:
        errors.append(
            {
                "code": "INVALID_CART_URL",
                "field": "cart_url",
                "match": str(cart_url),
                "message": "cart_url không hợp lệ hoặc không thuộc tên miền tiktok.com (phải dùng https://).",
            }
        )

    status = "PASS" if len(errors) == 0 else "FAIL"
    report: dict[str, Any] = {
        "status": status,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "job_id": job.get("job_id", ""),
        "style": style,
        "category": category or "general",
        "strict_mode": strict_mode,
        "summary": {
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
        "metrics": {
            "scene_count": len(scenes),
            "hook_word_count": hook_word_count,
            "hook_first_clause_word_count": hook_first_clause_word_count,
            "hook_word_limit": hook_word_limit,
            "hook_banner_word_count": hook_banner_wc,
            "total_word_count": total_words,
            "music_showcase_mode": is_music_showcase,
            "hashtag_count": hashtag_count,
            "cart_url_valid": cart_url_valid,
        },
        "errors": errors,
        "warnings": warnings,
    }

    if output_path is not None:
        write_json_atomic(output_path, report)

    return report


def check_job_file(
    job_json_path: str | Path,
    strict: bool | None = None,
    write_report: bool = True,
) -> dict[str, Any]:
    """Load a job.json file, run policy check, and write policy_report.json next to it."""
    path = Path(job_json_path)
    job = read_json(path)
    output_path = path.parent / "policy_report.json" if write_report else None
    return check_job_policy(job, strict=strict, output_path=output_path)
