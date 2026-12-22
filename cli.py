"""TikTokAutoStudio CLI.

Commands:
  check-policy         Run Vietnamese TikTok Shop policy compliance audit -> policy_report.json
  build                Full pipeline: policy -> edge-tts + ASS -> FFmpeg 9:16 render -> QC
  schedule             Schedule a PASSed job into the next golden-hour slot in queue.json
  queue                Inspect queue.json (supports --json and --due-only)
  publish-due          Publish due jobs via TikTok Inbox API or ready_to_post.txt fallback
  tiktok-auth-url      Generate TikTok OAuth v2 authorization URL
  tiktok-exchange-code Exchange OAuth authorization code for access/refresh tokens
  tiktok-refresh-token Refresh TikTok OAuth access_token using refresh_token and update .env
  smoke-test           Run real end-to-end Vietnamese TTS + FFmpeg 1080x1920 render + QC test
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from src.config import (
    ensure_utf8_console,
    find_vietnamese_font,
    load_config,
    resolve_project_path,
    write_json_atomic,
)
from src.policy_guard import check_job_file
from src.render_tiktok import build_tiktok_video
from src.scheduler_publish import (
    build_tiktok_auth_url,
    exchange_tiktok_code,
    list_queue,
    publish_due_jobs,
    refresh_tiktok_access_token,
    schedule_job,
)


def _resolve_job_json(path_str: str) -> Path:
    p = Path(path_str).resolve()
    if p.is_dir():
        cand = p / "job.json"
        if not cand.exists():
            raise FileNotFoundError(f"job.json not found inside directory: {p}")
        return cand
    if not p.exists():
        raise FileNotFoundError(f"Job file not found: {p}")
    return p


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _create_smoke_scene_image(
    output_path: Path,
    palette: tuple[tuple[int, int, int], tuple[int, int, int]],
    badge_title: str,
    accent_color: tuple[int, int, int],
    scene_num: int,
    config: dict[str, Any],
) -> Path:
    """Generate a clean 1080x1920 product-studio style vertical scene image for smoke-test."""
    from PIL import ImageFont

    w, h = 1080, 1920
    img = Image.new("RGB", (w, h), palette[0])
    draw = ImageDraw.Draw(img)

    # Smooth vertical studio gradient
    c1, c2 = palette
    for y in range(h):
        ratio = y / (h - 1)
        r = int(c1[0] + (c2[0] - c1[0]) * ratio)
        g = int(c1[1] + (c2[1] - c1[1]) * ratio)
        b = int(c1[2] + (c2[2] - c1[2]) * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    # Subtle studio spotlight circle in center focal zone
    cx, cy = 500, 860
    for radius, alpha_mix in ((390, 0.12), (280, 0.18), (180, 0.25)):
        col = tuple(min(255, int(c1[i] * (1 - alpha_mix) + 255 * alpha_mix)) for i in range(3))
        draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=col)

    # Stylized insulated thermos bottle illustration in focal center (y ~ 520..1120)
    bx0, by0, bx1, by1 = 365, 585, 635, 1110
    # Bottle shadow
    draw.ellipse([340, 1085, 660, 1140], fill=(12, 16, 28))
    # Bottle cap
    draw.rounded_rectangle([420, 520, 580, 595], radius=24, fill=(32, 38, 48), outline=(220, 226, 235), width=4)
    # Bottle body
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=48, fill=accent_color, outline=(245, 248, 255), width=5)
    # Gloss highlight stripe
    draw.rounded_rectangle([bx0 + 36, by0 + 34, bx0 + 68, by1 - 44], radius=16, fill=(255, 255, 255))

    # Subtle scene label on the bottle (inside central product focal area)
    font_path = find_vietnamese_font(bold=True, config=config)
    font_big = ImageFont.truetype(str(font_path), 40)
    font_small = ImageFont.truetype(str(font_path), 28)

    label_top = f"INOX 316 • CẢNH {scene_num}"
    bb1 = draw.textbbox((0, 0), label_top, font=font_small)
    draw.text(
        (500 - (bb1[2] - bb1[0]) // 2, 790),
        label_top,
        font=font_small,
        fill=(18, 22, 32),
    )

    bb2 = draw.textbbox((0, 0), badge_title, font=font_big)
    draw.text(
        (500 - (bb2[2] - bb2[0]) // 2, 855),
        badge_title,
        font=font_big,
        fill=(18, 22, 32),
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, "PNG")
    return output_path


def _extract_frame(video_path: Path, timestamp_sec: float, output_png: Path) -> Path:
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{timestamp_sec:.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        str(output_png),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to extract frame at {timestamp_sec}s: {proc.stderr.strip()}")
    return output_png


def cmd_check_policy(args: argparse.Namespace) -> int:
    job_path = _resolve_job_json(args.job)
    strict = True if args.strict else None
    report = check_job_file(job_path, strict=strict, write_report=True)
    if args.json:
        _print_json(report)
    else:
        print(f"Policy Guard: {report['status']} (errors={report['summary']['error_count']}, warnings={report['summary']['warning_count']})")
        print(f"Metrics: {json.dumps(report['metrics'], ensure_ascii=False)}")
        for err in report["errors"]:
            print(f"  [ERROR] {err['code']} ({err['field']}): {err['message']} -> '{err['match']}'")
        for warn in report["warnings"]:
            print(f"  [WARN]  {warn['code']} ({warn['field']}): {warn['message']}")
    return 0 if report["status"] == "PASS" else 2


def cmd_build(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    job_path = _resolve_job_json(args.job)
    strict = True if args.strict else None
    result = build_tiktok_video(job_path, config=cfg, strict_policy=strict)

    scheduled_entry = None
    if result["status"] == "PASS" and args.auto_schedule:
        scheduled_entry = schedule_job(
            job_dir=job_path.parent,
            config=cfg,
            queue_path=args.queue,
        )
        result["scheduled_entry"] = scheduled_entry

    if args.json:
        _print_json(result)
    else:
        print(f"Build status: {result['status']}")
        if result["status"] == "POLICY_FAIL":
            for err in result["policy_report"]["errors"]:
                print(f"  [POLICY ERROR] {err['code']} ({err['field']}): {err['message']}")
        else:
            qc = result["qc_report"]
            print(f"Video : {result['video_path']}")
            print(f"Cover : {result['cover_path']}")
            print(f"QC    : {qc['status']} | {json.dumps(qc['metrics'], ensure_ascii=False)}")
            if qc["errors"]:
                for err in qc["errors"]:
                    print(f"  [QC ERROR] {err}")
            if scheduled_entry:
                print(f"Scheduled: {scheduled_entry['scheduled_at']} ({scheduled_entry['timezone']})")

    return 0 if result["status"] == "PASS" else 1


def cmd_schedule(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    job_path = _resolve_job_json(args.job)
    entry = schedule_job(job_dir=job_path.parent, config=cfg, queue_path=args.queue)
    if args.json:
        _print_json(entry)
    else:
        print(f"Scheduled job '{entry['job_id']}' at {entry['scheduled_at']} ({entry['timezone']})")
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    items = list_queue(queue_path=args.queue, due_only=args.due_only, config=cfg)
    if args.json:
        _print_json(items)
    else:
        if not items:
            print("Queue is empty." if not args.due_only else "No due jobs in queue.")
        else:
            for idx, item in enumerate(items, 1):
                print(
                    f"{idx}. [{item.get('status')}] {item.get('job_id')} | "
                    f"{item.get('scheduled_at')} | {item.get('product_name', '')}"
                )
    return 0


def cmd_publish_due(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    summary = publish_due_jobs(
        queue_path=args.queue,
        config=cfg,
        env_file=args.env_file,
        refresh_before_upload=args.refresh_token,
    )
    if args.json:
        _print_json(summary)
    else:
        print(
            f"Publish-due checked at {summary['checked_at']}: "
            f"processed={summary['processed_count']}, api_configured={summary['tiktok_api_configured']}"
        )
        for res in summary["results"]:
            print(f"  - {res['job_id']}: {res['status']} ({res['publish_result'].get('mode')})")
    return 0


def cmd_tiktok_auth_url(args: argparse.Namespace) -> int:
    scopes = [s.strip() for s in args.scope.split(",") if s.strip()] if args.scope else None
    info = build_tiktok_auth_url(
        client_key=args.client_key,
        redirect_uri=args.redirect_uri,
        scopes=scopes,
    )
    if args.json:
        _print_json(info)
    else:
        print("TikTok OAuth Authorization URL:")
        print(info["auth_url"])
        print(f"State: {info['state']}")
    return 0


def cmd_tiktok_exchange_code(args: argparse.Namespace) -> int:
    token_data = exchange_tiktok_code(
        code=args.code,
        client_key=args.client_key,
        client_secret=args.client_secret,
        redirect_uri=args.redirect_uri,
    )
    _print_json(token_data)
    return 0


def cmd_tiktok_refresh_token(args: argparse.Namespace) -> int:
    meta = refresh_tiktok_access_token(env_path=args.env_file)
    safe_output = {
        "ok": bool(meta.get("ok")),
        "expires_in": meta.get("expires_in"),
        "refresh_expires_in": meta.get("refresh_expires_in"),
        "scope": meta.get("scope"),
    }
    if args.json:
        _print_json(safe_output)
    else:
        print(
            f"TikTok access token refreshed: ok={safe_output['ok']}, "
            f"expires_in={safe_output['expires_in']}, "
            f"refresh_expires_in={safe_output['refresh_expires_in']}, "
            f"scope={safe_output['scope']}"
        )
    return 0


def cmd_smoke_test(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.job_dir:
        smoke_dir = Path(args.job_dir).resolve()
    else:
        smoke_dir = resolve_project_path("jobs/smoke_test_demo")
    scenes_dir = smoke_dir / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)

    scene_specs = [
        (
            "scene_01.png",
            ((24, 42, 74), (14, 24, 44)),
            "GIỮ NHIỆT 12H",
            (242, 200, 91),
            "Nắng nóng mà nước đá tan nhanh quá? Xem ngay bình giữ nhiệt inox 316 siêu gọn này!",
            False,
            "",
        ),
        (
            "scene_02.png",
            ((26, 62, 68), (15, 34, 40)),
            "LÕI INOX 316",
            (130, 212, 204),
            "Ruột bình bằng inox 316 dày dặn, giúp giữ lạnh tới mười hai tiếng và giữ ấm suốt cả buổi làm việc.",
            False,
            "",
        ),
        (
            "scene_03.png",
            ((52, 36, 78), (24, 18, 42)),
            "NẮP CHỐNG TRÀN",
            (255, 178, 122),
            "Nắp bật một chạm có khóa gài an toàn và gioăng silicon kín khít, bỏ ba lô di chuyển thoải mái không lo rò nước.",
            False,
            "",
        ),
        (
            "scene_04.png",
            ((34, 52, 42), (18, 28, 24)),
            "QUAI XÁCH TIỆN",
            (176, 224, 168),
            "Dung tích sáu trăm mi-li-lít vừa vặn hộc xe, kèm ống hút mềm dễ vệ sinh và quai xách tiện lợi mang đi học đi làm.",
            False,
            "",
        ),
        (
            "scene_05.png",
            ((66, 28, 44), (28, 14, 26)),
            "ƯU ĐÃI HÔM NAY",
            (255, 212, 76),
            "Đủ bốn màu tối giản cực sang, đang có ưu đãi hấp dẫn ngay hôm nay. Bấm vào giỏ hàng góc trái màn hình để chọn màu bạn thích nhé!",
            True,
            "BẤM GIỎ HÀNG GÓC TRÁI",
        ),
    ]

    scenes_payload = []
    for idx, (fname, palette, title, accent, narration, cta_arrow, cta_text) in enumerate(scene_specs, 1):
        img_path = scenes_dir / fname
        _create_smoke_scene_image(img_path, palette, title, accent, idx, cfg)
        scene_obj: dict[str, Any] = {
            "id": f"scene_{idx:02d}",
            "image": f"scenes/{fname}",
            "narration": narration,
            "cta_arrow": cta_arrow,
        }
        if cta_text:
            scene_obj["cta_text"] = cta_text
        scenes_payload.append(scene_obj)

    job_payload = {
        "job_id": "smoke_test_demo",
        "product_name": "Bình Giữ Nhiệt Inox 316 600ml",
        "category": "home_living",
        "hook_banner": "BÌNH GIỮ NHIỆT INOX 316 ĐÁNG MUA NHẤT?",
        "cta_text": "BẤM GIỎ HÀNG GÓC TRÁI",
        "caption": "Bình giữ nhiệt inox 316 dung tích 600ml, nắp bật một chạm chống tràn, gọn nhẹ mang đi làm và đi học mỗi ngày.",
        "hashtags": [
            "#binhgiunhiet",
            "#inox316",
            "#dogiadung",
            "#tiktokshop",
            "#reviewdodung",
        ],
        "cart_url": "https://shop.tiktok.com/view/product/1729485739201",
        "voice": cfg["tts"]["default_voice"],
        "voice_rate": cfg["tts"]["voice_rate"],
        "scenes": scenes_payload,
    }

    job_json_path = smoke_dir / "job.json"
    write_json_atomic(job_json_path, job_payload)

    result = build_tiktok_video(job_json_path, config=cfg)

    extracted_frames: dict[str, str] = {}
    if result["status"] == "PASS" and args.extract_frames:
        frames_dir = smoke_dir / "preview_frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        tl_scenes = result["timeline"]["scenes"]
        # Frame 1: Hook banner + Scene 1 Vietnamese subtitle (~1.8s)
        hook_t = min(1.8, max(0.6, tl_scenes[0]["speech_start"] + 1.2))
        hook_frame = _extract_frame(Path(result["video_path"]), hook_t, frames_dir / "frame_hook.png")
        extracted_frames["hook_frame"] = str(hook_frame)

        # Frame 2: CTA scene with Yellow-Cart Pointer Badge + Vietnamese subtitle
        cta_scene = next((s for s in tl_scenes if s.get("cta_arrow")), tl_scenes[-1])
        cta_t = cta_scene["speech_start"] + min(2.0, cta_scene["speech_duration"] * 0.5)
        cta_frame = _extract_frame(Path(result["video_path"]), cta_t, frames_dir / "frame_cta.png")
        extracted_frames["cta_frame"] = str(cta_frame)

    result["extracted_frames"] = extracted_frames

    if args.json:
        _print_json(result)
    else:
        print(f"Smoke-test status: {result['status']}")
        print(f"Job dir : {smoke_dir}")
        if result.get("video_path"):
            print(f"Video   : {result['video_path']}")
        if result.get("qc_report"):
            qc = result["qc_report"]
            print(f"QC      : {qc['status']} | {json.dumps(qc['metrics'], ensure_ascii=False)}")
        if extracted_frames:
            for k, v in extracted_frames.items():
                print(f"Frame   : {k} -> {v}")

    return 0 if result["status"] == "PASS" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="TikTokAutoStudio - Local TikTok product video production & auto-scheduling CLI",
    )
    parser.add_argument("--config", default=None, help="Optional path to config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pol = sub.add_parser("check-policy", help="Run TikTok Shop policy compliance check")
    p_pol.add_argument("job", help="Path to job.json or job directory")
    p_pol.add_argument("--strict", action="store_true", help="Force strict mode (cosmetics/health/food)")
    p_pol.add_argument("--json", action="store_true", help="Print JSON output")
    p_pol.set_defaults(func=cmd_check_policy)

    p_build = sub.add_parser("build", help="Render 9:16 TikTok MP4, cover.png, and run QC")
    p_build.add_argument("job", help="Path to job.json or job directory")
    p_build.add_argument("--strict", action="store_true", help="Force strict policy mode")
    p_build.add_argument("--auto-schedule", action="store_true", help="Immediately schedule into next golden-hour slot if PASS")
    p_build.add_argument("--queue", default=None, help="Optional path to queue.json")
    p_build.add_argument("--json", action="store_true", help="Print JSON output")
    p_build.set_defaults(func=cmd_build)

    p_sched = sub.add_parser("schedule", help="Schedule a PASSed job into queue.json")
    p_sched.add_argument("job", help="Path to job directory or job.json")
    p_sched.add_argument("--queue", default=None, help="Optional path to queue.json")
    p_sched.add_argument("--json", action="store_true", help="Print JSON output")
    p_sched.set_defaults(func=cmd_schedule)

    p_queue = sub.add_parser("queue", help="List scheduled jobs in queue.json")
    p_queue.add_argument("--due-only", action="store_true", help="Show only jobs due for publishing now")
    p_queue.add_argument("--queue", default=None, help="Optional path to queue.json")
    p_queue.add_argument("--json", action="store_true", help="Print JSON output")
    p_queue.set_defaults(func=cmd_queue)

    p_pub = sub.add_parser("publish-due", help="Publish due scheduled jobs (TikTok Inbox API or ready_to_post.txt)")
    p_pub.add_argument("--queue", default=None, help="Optional path to queue.json")
    p_pub.add_argument("--env-file", default=None, help="Optional path to .env file (defaults to project .env)")
    p_pub.add_argument(
        "--refresh-token",
        action="store_true",
        help="Proactively refresh TikTok access token before uploading due jobs",
    )
    p_pub.add_argument("--json", action="store_true", help="Print JSON output")
    p_pub.set_defaults(func=cmd_publish_due)

    p_auth = sub.add_parser("tiktok-auth-url", help="Generate TikTok OAuth v2 authorization URL")
    p_auth.add_argument("--client-key", default=None, help="TikTok Client Key (defaults to .env)")
    p_auth.add_argument("--redirect-uri", default=None, help="Redirect URI (defaults to .env)")
    p_auth.add_argument("--scope", default="video.upload,video.publish", help="Comma-separated OAuth scopes")
    p_auth.add_argument("--json", action="store_true", help="Print JSON output")
    p_auth.set_defaults(func=cmd_tiktok_auth_url)

    p_exch = sub.add_parser("tiktok-exchange-code", help="Exchange TikTok OAuth code for tokens")
    p_exch.add_argument("--code", required=True, help="Authorization code from redirect callback")
    p_exch.add_argument("--client-key", default=None, help="TikTok Client Key (defaults to .env)")
    p_exch.add_argument("--client-secret", default=None, help="TikTok Client Secret (defaults to .env)")
    p_exch.add_argument("--redirect-uri", default=None, help="Redirect URI (defaults to .env)")
    p_exch.add_argument("--json", action="store_true", help="Print JSON output")
    p_exch.set_defaults(func=cmd_tiktok_exchange_code)

    p_ref = sub.add_parser(
        "tiktok-refresh-token",
        help="Refresh TikTok OAuth access_token via refresh_token and atomically update .env",
    )
    p_ref.add_argument("--env-file", default=None, help="Optional path to .env file (defaults to project .env)")
    p_ref.add_argument("--json", action="store_true", help="Print JSON output")
    p_ref.set_defaults(func=cmd_tiktok_refresh_token)

    p_smoke = sub.add_parser("smoke-test", help="Run real end-to-end TTS + FFmpeg render + QC smoke test")
    p_smoke.add_argument("--job-dir", default=None, help="Optional output directory (default jobs/smoke_test_demo)")
    p_smoke.add_argument("--extract-frames", action="store_true", help="Extract Hook and CTA PNG preview frames")
    p_smoke.add_argument("--json", action="store_true", help="Print JSON output")
    p_smoke.set_defaults(func=cmd_smoke_test)

    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        if getattr(args, "json", False):
            _print_json({"status": "ERROR", "error": str(exc)})
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
