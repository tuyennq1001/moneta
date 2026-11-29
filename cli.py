#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

import uvicorn

if len(sys.argv) > 1 and sys.argv[1] == "ui" and "--dev" in sys.argv[2:]:
    os.environ["MONETA_ENV"] = "dev"

from kindle_export.autopilot_web import (
    open_amazon_login,
    parse_kindle_target,
    run_web_autopilot_capture,
)
from kindle_export.capture_mac import run_mac_capture
from kindle_export.config import APP_ENV, DEFAULT_HOST, DEFAULT_PORT, load_settings
from kindle_export.epub_builder import build_epub_file
from kindle_export.ocr_pipeline import run_ocr_pipeline
from kindle_export.storage import BookWorkspace, get_or_create_book
from kindle_export.translator import run_translation_pipeline


def _print_progress(ev: dict) -> None:
    msg = ev.get("message", "")
    in_tok = ev.get("input_tokens")
    out_tok = ev.get("output_tokens")
    if in_tok or out_tok:
        print(f"[{ev.get('phase', 'info')}] {msg} | tokens: in={in_tok}, out={out_tok}")
    else:
        print(f"[{ev.get('phase', 'info')}] {msg}")


def _resolve_workspace(book_dir: str, title: str = "", author: str = "Unknown") -> BookWorkspace:
    p = Path(book_dir).expanduser().resolve()
    return get_or_create_book(
        title=title or p.name,
        author=author,
        custom_dir=p,
    )


def cmd_ui(args: argparse.Namespace) -> int:
    port = args.port or DEFAULT_PORT
    host = args.host or DEFAULT_HOST
    url = f"http://{host}:{port}"
    label = " [DEV]" if APP_ENV == "dev" else ""
    print(f"🚀 Mở Moneta{label} tại: {url}")
    if not args.no_browser:
        webbrowser.open(url)
    uvicorn.run("kindle_export.server:app", host=host, port=port, reload=False)
    return 0


def cmd_capture(args: argparse.Namespace) -> int:
    ws = _resolve_workspace(args.book_dir)
    res = run_mac_capture(
        workspace=ws,
        direction=args.direction,
        delay=args.delay,
        max_pages=args.max_pages,
        same_limit=args.same_limit,
        display=args.display,
        countdown=args.countdown,
        resume=not args.fresh,
        progress_cb=_print_progress,
    )
    print(f"✅ Đã lưu thêm {res['saved_pages']} trang (Tổng: {res['total_pages']} trang).")
    return 0


def cmd_ocr(args: argparse.Namespace) -> int:
    ws = _resolve_workspace(args.book_dir)
    settings = load_settings()
    doc = run_ocr_pipeline(
        workspace=ws,
        settings=settings,
        provider_override=args.provider,
        model_override=args.model,
        workers=args.workers,
        force=args.force,
        limit_pages=args.limit_pages,
        progress_cb=_print_progress,
    )
    print(
        f"✅ OCR & hợp nhất hoàn tất: {len(doc.blocks)} khối, "
        f"đã nối {doc.merged_sentence_count} câu gãy liên trang."
    )
    return 0


def cmd_translate(args: argparse.Namespace) -> int:
    ws = _resolve_workspace(args.book_dir)
    settings = load_settings()
    if not ws.merged_path.exists():
        run_ocr_pipeline(
            workspace=ws,
            settings=settings,
            provider_override=args.provider,
            model_override=args.ocr_model,
            workers=args.workers,
            progress_cb=_print_progress,
        )
    tr_doc = run_translation_pipeline(
        workspace=ws,
        settings=settings,
        target_lang=args.target_lang,
        provider_override=args.provider,
        model_override=args.model,
        workers=args.workers,
        force=args.force,
        progress_cb=_print_progress,
    )
    print(f"✅ Dịch xong sang '{tr_doc.target_language}' ({len(tr_doc.blocks)} khối).")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    ws = _resolve_workspace(args.book_dir, title=args.title, author=args.author)
    out = Path(args.output).expanduser().resolve() if args.output else None
    epub_path = build_epub_file(
        workspace=ws,
        mode=args.mode,
        target_lang=args.target_lang,
        title_override=args.title or None,
        author_override=args.author or None,
        output_path=out,
    )
    print(f"📗 Đã xuất EPUB thành công: {epub_path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    ws = _resolve_workspace(args.book_dir, title=args.title, author=args.author)
    if not args.skip_capture:
        run_mac_capture(
            workspace=ws,
            direction=args.direction,
            delay=args.delay,
            max_pages=args.max_pages,
            same_limit=args.same_limit,
            display=args.display,
            progress_cb=_print_progress,
        )
    settings = load_settings()
    run_ocr_pipeline(
        workspace=ws,
        settings=settings,
        provider_override=args.provider,
        model_override=args.model,
        workers=args.workers,
        limit_pages=args.limit_pages,
        progress_cb=_print_progress,
    )
    if args.mode == "translated":
        run_translation_pipeline(
            workspace=ws,
            settings=settings,
            target_lang=args.target_lang,
            provider_override=args.provider,
            model_override=args.model,
            workers=args.workers,
            progress_cb=_print_progress,
        )
    epub_path = build_epub_file(
        workspace=ws,
        mode=args.mode,
        target_lang=args.target_lang,
        title_override=args.title or None,
        author_override=args.author or None,
    )
    print(f"🎉 Hoàn tất trọn gói! File EPUB: {epub_path}")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    res = open_amazon_login(domain=args.domain, progress_cb=_print_progress)
    if res.get("authenticated"):
        print(f"✅ Đã lưu phiên đăng nhập Amazon ({res['domain']}).")
        return 0
    print("⚠️ Phiên đăng nhập chưa hoàn tất.")
    return 1


def cmd_autopilot(args: argparse.Namespace) -> int:
    domain, asin = parse_kindle_target(args.url_or_asin, args.domain)
    book_id = f"asin-{asin.lower()}"
    ws = get_or_create_book(
        title=book_id,
        author="Unknown",
        reading_direction="left" if "amazon.co.jp" in domain else "right",
        source_type="autopilot",
        book_id=book_id,
    )
    run_web_autopilot_capture(
        workspace=ws,
        asin=asin,
        domain=domain,
        direction=args.direction,
        max_pages=args.max_pages,
        delay=args.delay,
        headless=args.headless,
        resume=args.resume,
        progress_cb=_print_progress,
    )
    settings = load_settings()
    run_ocr_pipeline(
        workspace=ws,
        settings=settings,
        provider_override=args.provider,
        workers=args.workers,
        limit_pages=args.max_pages,
        progress_cb=_print_progress,
    )
    if args.mode == "translated":
        run_translation_pipeline(
            workspace=ws,
            settings=settings,
            target_lang=args.target_lang,
            provider_override=args.provider,
            progress_cb=_print_progress,
        )
    epub_path = build_epub_file(
        workspace=ws,
        mode=args.mode,
        target_lang=args.target_lang,
    )
    print(f"⚡ Autopilot hoàn tất! File EPUB: {epub_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="moneta",
        description="Xuất sách Kindle (Mac & Web) sang EPUB 3 bằng Moneta.",
    )
    sub = parser.add_subparsers(dest="command")

    p_ui = sub.add_parser("ui", help="Khởi chạy giao diện Web UI trực quan (Mặc định)")
    p_ui.add_argument("--host", default=None)
    p_ui.add_argument("--port", type=int, default=None)
    p_ui.add_argument("--dev", action="store_true", help="Dùng cấu hình và dữ liệu phát triển riêng")
    p_ui.add_argument("--no-browser", action="store_true")
    p_ui.set_defaults(func=cmd_ui)

    p_cap = sub.add_parser("capture", help="Tự động chụp trang sách từ Amazon Kindle Mac")
    p_cap.add_argument("--book-dir", required=True)
    p_cap.add_argument("--direction", choices=["left", "right"], default="left")
    p_cap.add_argument("--delay", type=float, default=1.2)
    p_cap.add_argument("--max-pages", type=int, default=1000)
    p_cap.add_argument("--same-limit", type=int, default=3)
    p_cap.add_argument("--display", type=int, default=1)
    p_cap.add_argument("--countdown", type=int, default=5)
    p_cap.add_argument("--fresh", action="store_true", help="Xóa trang cũ và chụp lại từ đầu")
    p_cap.set_defaults(func=cmd_capture)

    p_ocr = sub.add_parser("ocr", help="Chạy AI Vision OCR và ghép câu gãy liên trang")
    p_ocr.add_argument("--book-dir", required=True)
    p_ocr.add_argument(
        "--provider",
        choices=["gemini_sub", "chatgpt_sub", "openai", "gemini"],
        default=None,
    )
    p_ocr.add_argument("--model", default=None)
    p_ocr.add_argument("--workers", type=int, default=6)
    p_ocr.add_argument("--limit-pages", type=int, default=None)
    p_ocr.add_argument("--force", action="store_true")
    p_ocr.set_defaults(func=cmd_ocr)

    p_tr = sub.add_parser("translate", help="Dịch nội dung đã ghép sang Tiếng Việt / Tiếng Anh...")
    p_tr.add_argument("--book-dir", required=True)
    p_tr.add_argument("--target-lang", default="vi", help="Mã ngôn ngữ đích: vi, en, ja, zh...")
    p_tr.add_argument(
        "--provider",
        choices=["gemini_sub", "chatgpt_sub", "openai", "gemini"],
        default=None,
    )
    p_tr.add_argument("--ocr-model", default=None)
    p_tr.add_argument("--model", default=None)
    p_tr.add_argument("--workers", type=int, default=4)
    p_tr.add_argument("--force", action="store_true")
    p_tr.set_defaults(func=cmd_translate)

    p_build = sub.add_parser("build", help="Đóng gói thành file .epub chuẩn EPUB 3")
    p_build.add_argument("--book-dir", required=True)
    p_build.add_argument("--mode", choices=["original", "translated"], default="original")
    p_build.add_argument("--target-lang", default="vi")
    p_build.add_argument("--title", default="")
    p_build.add_argument("--author", default="Unknown")
    p_build.add_argument("--output", default="")
    p_build.set_defaults(func=cmd_build)

    p_run = sub.add_parser("run", help="Chạy nối tiếp Capture -> OCR -> (Translate) -> Build EPUB")
    p_run.add_argument("--book-dir", required=True)
    p_run.add_argument("--title", default="")
    p_run.add_argument("--author", default="Unknown")
    p_run.add_argument("--skip-capture", action="store_true")
    p_run.add_argument("--direction", choices=["left", "right"], default="left")
    p_run.add_argument("--delay", type=float, default=1.2)
    p_run.add_argument("--max-pages", type=int, default=1000)
    p_run.add_argument("--same-limit", type=int, default=3)
    p_run.add_argument("--display", type=int, default=1)
    p_run.add_argument("--mode", choices=["original", "translated"], default="original")
    p_run.add_argument("--target-lang", default="vi")
    p_run.add_argument(
        "--provider",
        choices=["gemini_sub", "chatgpt_sub", "openai", "gemini"],
        default=None,
    )
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--workers", type=int, default=6)
    p_run.add_argument("--limit-pages", type=int, default=None)
    p_run.set_defaults(func=cmd_run)

    p_login = sub.add_parser("login", help="Mở Chrome để đăng nhập Amazon 1 lần cho Autopilot")
    p_login.add_argument("--domain", default="read.amazon.co.jp")
    p_login.set_defaults(func=cmd_login)

    p_auto = sub.add_parser("autopilot", help="1-Click Autopilot từ URL/ASIN Kindle Web ra thẳng .EPUB")
    p_auto.add_argument("--url-or-asin", required=True, help="Link đọc sách Kindle hoặc mã ASIN 10 ký tự")
    p_auto.add_argument("--domain", default="read.amazon.co.jp")
    p_auto.add_argument("--direction", choices=["auto", "left", "right"], default="auto")
    p_auto.add_argument("--mode", choices=["original", "translated"], default="original")
    p_auto.add_argument("--target-lang", default="vi")
    p_auto.add_argument(
        "--provider",
        choices=["gemini_sub", "chatgpt_sub", "openai", "gemini"],
        default=None,
    )
    p_auto.add_argument("--max-pages", type=int, default=1000)
    p_auto.add_argument("--delay", type=float, default=0.8)
    p_auto.add_argument("--workers", type=int, default=6)
    p_auto.add_argument("--headless", action="store_true")
    p_auto.add_argument("--resume", action="store_true")
    p_auto.set_defaults(func=cmd_autopilot)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "command", None):
        # Default to launching the Web UI when run with no arguments
        args = parser.parse_args(["ui"])
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n⏹ Đã hủy bởi người dùng.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"\n❌ Lỗi: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
