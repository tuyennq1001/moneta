from __future__ import annotations

import base64
import json
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai_providers import AIError, trigger_subscription_login
from .autopilot_web import (
    CHROME_PROFILE_DIR,
    KINDLE_LIBRARY_CACHE,
    get_today_capture_stats,
    get_browser_session_status,
    open_amazon_login,
    parse_kindle_target,
    request_browser_session_stop,
    run_web_autopilot_capture,
    sync_kindle_library,
)
from .capture_mac import PageIngestTracker, run_mac_capture
from .config import (
    APP_ENV,
    APP_VERSION,
    BOOKS_DIR,
    ProviderType,
    SpeedProfile,
    load_settings,
    public_settings_dict,
    save_settings,
)
from .epub_builder import build_epub_file, sanitize_bcp47
from .jobs import JobRecord, job_manager
from .models import (
    DirectionType,
    DocumentBlock,
    MergedDocument,
    OutputMode,
    TranslatedDocument,
)
from .ocr_pipeline import (
    BackgroundPageOCRStreamer,
    join_broken_text,
    load_valid_cached_ocr,
    run_ocr_pipeline,
    should_merge_paragraphs,
)
from .storage import (
    BookWorkspace,
    atomic_write_bytes,
    document_fingerprint,
    get_or_create_book,
    list_all_books,
    save_cover_image,
)
from .toc_utils import group_blocks_into_chapters, load_book_toc_context
from .translator import LANGUAGE_NAMES, run_translation_pipeline

VI_LANG_LABELS = {
    "ja": "Tiếng Nhật",
    "vi": "Tiếng Việt",
    "en": "Tiếng Anh",
}

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Moneta", version=APP_VERSION)

# Allow Chrome Extension & localhost requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_web_trackers_lock = threading.Lock()
_web_trackers: dict[str, PageIngestTracker] = {}


def _resolve_book(book_id: str) -> BookWorkspace:
    safe_id = Path(book_id).name
    target = BOOKS_DIR / safe_id
    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Không tìm thấy sách '{book_id}'")
    return BookWorkspace(target)


class CreateBookRequest(BaseModel):
    title: str
    author: str = "Unknown"
    reading_direction: DirectionType = "left"
    source_type: str = "mac"


class UpdateBookRequest(BaseModel):
    title: str | None = None
    author: str | None = None
    reading_direction: DirectionType | None = None


class MacCaptureRequest(BaseModel):
    direction: DirectionType = "left"
    delay: float = Field(default=1.2, ge=0.3, le=15.0)
    max_pages: int = Field(default=1000, ge=1, le=5000)
    same_limit: int = Field(default=3, ge=2, le=10)
    display: int = Field(default=1, ge=1, le=6)
    countdown: int = Field(default=5, ge=1, le=20)
    resume: bool = True


class WebCaptureStartRequest(BaseModel):
    same_limit: int = Field(default=3, ge=2, le=10)
    resume: bool = True


class WebCaptureIngestRequest(BaseModel):
    image_base64: str


class ProcessExportRequest(BaseModel):
    mode: OutputMode = "original"
    target_lang: str = "vi"
    provider: ProviderType | None = None
    ocr_model: str | None = None
    translate_model: str | None = None
    limit_pages: int | None = None
    force_ocr: bool = False
    force_translate: bool = False


class AmazonDomainRequest(BaseModel):
    domain: str = "read.amazon.co.jp"


class ProviderLoginRequest(BaseModel):
    provider: Literal["gemini_sub", "chatgpt_sub"]


class AutopilotRunRequest(BaseModel):
    kindle_input: str
    domain: str = "read.amazon.co.jp"
    direction: Literal["auto", "left", "right"] = "auto"
    mode: OutputMode = "original"
    target_lang: str = "vi"
    provider: ProviderType | None = None
    max_pages: int = Field(default=1000, ge=1, le=5000)
    delay: float = Field(default=0.8, ge=0.3, le=10.0)
    speed_profile: SpeedProfile = "safe"
    headless: bool = False
    resume: bool = False
    capture_only: bool = False
    open_in_books: bool = False


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    return {"ok": True, "service": "moneta", "env": APP_ENV, "version": APP_VERSION}


@app.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    return public_settings_dict()


@app.put("/api/settings")
def api_update_settings(payload: dict[str, Any]) -> dict[str, Any]:
    updated = save_settings(payload)
    return public_settings_dict(updated)


@app.post("/api/providers/login")
def api_provider_login(req: ProviderLoginRequest) -> dict[str, Any]:
    try:
        return trigger_subscription_login(req.provider)
    except AIError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/books")
def api_list_books() -> dict[str, Any]:
    books = list_all_books()
    for b in books:
        job = job_manager.get_latest_for_book(b["book_id"])
        b["latest_job"] = job.to_dict() if job else None
    return {"books": books}


@app.post("/api/books")
def api_create_book(req: CreateBookRequest) -> dict[str, Any]:
    ws = get_or_create_book(
        title=req.title.strip() or "Sách Kindle mới",
        author=req.author.strip() or "Unknown",
        reading_direction=req.reading_direction,
        source_type=req.source_type,
    )
    return ws.status_summary()


@app.get("/api/books/{book_id}")
def api_get_book(book_id: str) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    summary = ws.status_summary()
    pages = [p.name for p in ws.list_pages()]
    summary["pages"] = pages
    job = job_manager.get_latest_for_book(ws.book_id)
    summary["latest_job"] = job.to_dict() if job else None
    return summary


@app.patch("/api/books/{book_id}")
def api_update_book(book_id: str, req: UpdateBookRequest) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    meta = ws.load_metadata()
    if req.title is not None and req.title.strip():
        meta.title = req.title.strip()
    if req.author is not None and req.author.strip():
        meta.author = req.author.strip()
    if req.reading_direction is not None:
        meta.reading_direction = req.reading_direction
    ws.save_metadata(meta)
    return ws.status_summary()


@app.post("/api/books/{book_id}/cover")
async def api_upload_book_cover(book_id: str, file: UploadFile = File(...)) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    raw = await file.read(20 * 1024 * 1024 + 1)
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Ảnh bìa vượt quá 20 MB.")
    try:
        cover_path = save_cover_image(ws, raw)
    except Exception as exc:
        raise HTTPException(status_code=422, detail="File không phải ảnh bìa hợp lệ.") from exc
    return {
        "cover_url": f"/api/books/{ws.book_id}/assets/{cover_path.name}",
        "filename": cover_path.name,
    }


@app.delete("/api/books/{book_id}")
def api_delete_book(book_id: str) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    if job_manager.get_active_for_book(ws.book_id):
        raise HTTPException(status_code=409, detail="Hãy dừng tiến trình đang chạy trước khi xóa sách.")
    shutil.rmtree(ws.root, ignore_errors=True)
    return {"deleted": True, "book_id": book_id}


@app.post("/api/books/{book_id}/upload-pages")
async def api_upload_pages(book_id: str, files: list[UploadFile] = File(...)) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    ws.ensure_dirs()
    saved = 0
    next_idx = ws.next_page_index()
    for uf in files:
        ext = Path(uf.filename or "page.png").suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        raw = await uf.read()
        if not raw:
            continue
        fname = f"page_{next_idx:04d}{ext}"
        atomic_write_bytes(ws.pages_dir / fname, raw)
        next_idx += 1
        saved += 1
    return {"saved": saved, "total_pages": len(ws.list_pages())}


@app.get("/api/books/{book_id}/pages/{page_name}")
def api_serve_page_image(book_id: str, page_name: str):
    ws = _resolve_book(book_id)
    safe_name = Path(page_name).name
    img_path = ws.pages_dir / safe_name
    if not img_path.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy trang ảnh")
    return FileResponse(img_path)


@app.get("/api/books/{book_id}/assets/{asset_name}")
def api_serve_book_asset(book_id: str, asset_name: str):
    ws = _resolve_book(book_id)
    safe_name = Path(asset_name).name
    asset_path = ws.assets_dir / safe_name
    if not asset_path.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy hình minh họa")
    return FileResponse(asset_path)


def _load_live_original_blocks(ws: BookWorkspace) -> tuple[list[DocumentBlock], int, bool]:
    """Return (blocks, processed_pages, is_partial) even while OCR is still running."""
    summary = ws.status_summary()
    if ws.merged_path.is_file():
        try:
            doc = MergedDocument.model_validate(
                json.loads(ws.merged_path.read_text(encoding="utf-8"))
            )
            is_partial = summary["capture_state"] == "partial" or doc.total_pages < summary["page_count"]
            return doc.blocks, doc.total_pages, is_partial
        except Exception:
            pass

    pages = ws.list_pages()
    blocks: list[DocumentBlock] = []
    processed = 0
    last_prose_idx: int | None = None
    seq = 1
    for p in pages:
        cached = load_valid_cached_ocr(ws.ocr_cache_path(p))
        if cached is None:
            continue
        processed += 1
        lang = cached.detected_language or "ja"
        checked_first = False
        ill_idx = 1
        for raw_blk in cached.blocks:
            txt = (raw_blk.text or "").strip().lstrip("\u3000")
            if raw_blk.type == "illustration":
                img_name = f"img_{p.stem}_{ill_idx:02d}.jpg"
                ill_idx += 1
                img_file = ws.assets_dir / img_name
                if img_file.is_file():
                    blocks.append(
                        DocumentBlock(
                            id=f"live{seq:05d}",
                            type="illustration",
                            text=txt,
                            image_rel_path=f"assets/{img_name}",
                            source_pages=[p.name],
                        )
                    )
                    seq += 1
                continue
            if raw_blk.type == "heading":
                if not txt:
                    continue
                checked_first = True
                last_prose_idx = None
                blocks.append(
                    DocumentBlock(
                        id=f"live{seq:05d}",
                        type="heading",
                        level=raw_blk.level if raw_blk.level in (1, 2, 3) else 1,
                        text=txt,
                        source_pages=[p.name],
                    )
                )
                seq += 1
                continue
            if raw_blk.type == "table":
                if not raw_blk.table_rows:
                    continue
                checked_first = True
                last_prose_idx = None
                blocks.append(
                    DocumentBlock(
                        id=f"live{seq:05d}",
                        type="table",
                        text=txt,
                        table_rows=raw_blk.table_rows,
                        source_pages=[p.name],
                    )
                )
                seq += 1
                continue
            if not txt:
                continue
            if not checked_first:
                checked_first = True
                if last_prose_idx is not None and should_merge_paragraphs(blocks[last_prose_idx].text, txt, lang):
                    blocks[last_prose_idx].text = join_broken_text(blocks[last_prose_idx].text, txt, lang)
                    continue
            blocks.append(
                DocumentBlock(
                    id=f"live{seq:05d}",
                    type="paragraph",
                    text=txt,
                    source_pages=[p.name],
                )
            )
            last_prose_idx = len(blocks) - 1
            seq += 1

    return blocks, processed, True


def _load_live_translated_blocks(
    ws: BookWorkspace, target_lang: str
) -> tuple[list[DocumentBlock], int, bool] | None:
    tr_path = ws.translated_doc_path(target_lang)
    summary = ws.status_summary()
    if tr_path.is_file():
        try:
            doc = TranslatedDocument.model_validate(
                json.loads(tr_path.read_text(encoding="utf-8"))
            )
            if not ws.merged_path.is_file():
                return None
            if doc.source_fingerprint and ws.merged_path.is_file():
                source_doc = MergedDocument.model_validate(
                    json.loads(ws.merged_path.read_text(encoding="utf-8"))
                )
                current_fingerprint = document_fingerprint(source_doc.blocks)
                if (
                    source_doc.content_fingerprint
                    and source_doc.content_fingerprint != current_fingerprint
                ):
                    return None
                if doc.source_fingerprint != current_fingerprint:
                    return None
            elif ws.merged_path.is_file():
                source_doc = MergedDocument.model_validate(
                    json.loads(ws.merged_path.read_text(encoding="utf-8"))
                )
                if source_doc.content_fingerprint:
                    return None
            is_partial = summary["capture_state"] == "partial"
            return doc.blocks, summary["page_count"], is_partial
        except Exception:
            pass

    if not ws.merged_path.is_file():
        return None

    tr_dir = ws.cache_dir / f"translate_{target_lang.lower()}"
    if not tr_dir.is_dir():
        return None

    tr_map: dict[str, tuple[str, list[list[str]]]] = {}
    for bf in tr_dir.glob("batch_*.json"):
        try:
            data = json.loads(bf.read_text(encoding="utf-8"))
            for it in data.get("items", []):
                bid = str(it.get("id", ""))
                if bid:
                    tr_map[bid] = (
                        str(it.get("text", "") or "").strip(),
                        it.get("table_rows") or [],
                    )
        except Exception:
            continue

    if not tr_map:
        return None

    merged = MergedDocument.model_validate(
        json.loads(ws.merged_path.read_text(encoding="utf-8"))
    )
    last_tr_idx = -1
    for i, blk in enumerate(merged.blocks):
        if blk.id in tr_map:
            last_tr_idx = i
    if last_tr_idx < 0:
        return None

    partial_blocks: list[DocumentBlock] = []
    for blk in merged.blocks[: last_tr_idx + 1]:
        if blk.id in tr_map:
            txt, rows = tr_map[blk.id]
            partial_blocks.append(
                blk.model_copy(
                    update={
                        "text": txt if txt else blk.text,
                        "table_rows": rows if blk.type == "table" and rows else blk.table_rows,
                    }
                )
            )
        elif blk.type == "illustration":
            partial_blocks.append(blk)

    return partial_blocks, merged.total_pages, True


def _blocks_to_preview_chapters(
    book_id: str,
    blocks: list[DocumentBlock],
    fallback_title: str,
    book_author: str = "",
    toc_ctx: dict[str, Any] | None = None,
    use_source_toc: bool = False,
) -> list[dict[str, Any]]:
    if not blocks:
        return []
    ctx = toc_ctx or {}
    grouped = group_blocks_into_chapters(
        blocks=blocks,
        fallback_title=fallback_title,
        book_title=fallback_title,
        pub_title=str(ctx.get("pub_title") or ""),
        book_author=book_author or str(ctx.get("pub_author") or ""),
        publisher_toc=ctx.get("publisher_toc") or [],
        source_blocks=ctx.get("source_blocks") if use_source_toc else None,
    )

    chapters: list[dict[str, Any]] = []
    for ch_title, ch_blocks in grouped:
        cur_items: list[dict[str, Any]] = []
        for blk in ch_blocks:
            cur_items.append(
                {
                    "id": blk.id,
                    "type": blk.type,
                    "level": blk.level,
                    "text": blk.text,
                    "table_rows": blk.table_rows,
                    "image_url": (
                        f"/api/books/{book_id}/assets/{Path(blk.image_rel_path).name}"
                        if blk.image_rel_path
                        else ""
                    ),
                }
            )
        if cur_items:
            chapters.append({"title": ch_title, "blocks": cur_items})
    return chapters


@app.get("/api/books/{book_id}/preview")
def api_preview_book(book_id: str, mode: str = "auto") -> dict[str, Any]:
    ws = _resolve_book(book_id)
    summary = ws.status_summary()
    pages = [p.name for p in ws.list_pages()]

    orig_blocks, orig_pages_done, orig_partial = _load_live_original_blocks(ws)
    vi_data = _load_live_translated_blocks(ws, "vi")
    en_data = _load_live_translated_blocks(ws, "en")
    src_lang = summary.get("source_lang", "")
    ja_data = (
        _load_live_translated_blocks(ws, "ja")
        if (src_lang != "ja" or ws.translated_doc_path("ja").is_file())
        else None
    )

    available_modes: list[str] = []
    if pages:
        available_modes.append("images")
    if orig_blocks:
        available_modes.append("original")
    if vi_data and vi_data[0]:
        available_modes.append("vi")
    if en_data and en_data[0]:
        available_modes.append("en")
    if ja_data and ja_data[0]:
        available_modes.append("ja")

    chosen = (mode or "auto").lower().strip()
    if chosen == "auto":
        for cand in ("vi", "en", "ja", "original", "images"):
            if cand in available_modes:
                chosen = cand
                break
        else:
            chosen = "images"

    toc_ctx = load_book_toc_context(ws)
    chapters: list[dict[str, Any]] = []
    is_partial_preview = False
    processed_pages = summary["page_count"]

    if chosen == "vi" and vi_data:
        chapters = _blocks_to_preview_chapters(
            ws.book_id, vi_data[0], summary["title"], summary["author"], toc_ctx, use_source_toc=True
        )
        processed_pages = vi_data[1]
        is_partial_preview = vi_data[2]
    elif chosen == "en" and en_data:
        chapters = _blocks_to_preview_chapters(
            ws.book_id, en_data[0], summary["title"], summary["author"], toc_ctx, use_source_toc=True
        )
        processed_pages = en_data[1]
        is_partial_preview = en_data[2]
    elif chosen == "ja" and ja_data:
        chapters = _blocks_to_preview_chapters(
            ws.book_id, ja_data[0], summary["title"], summary["author"], toc_ctx, use_source_toc=True
        )
        processed_pages = ja_data[1]
        is_partial_preview = ja_data[2]
    elif chosen == "original" and orig_blocks:
        chapters = _blocks_to_preview_chapters(
            ws.book_id, orig_blocks, summary["title"], summary["author"], toc_ctx, use_source_toc=False
        )
        processed_pages = orig_pages_done
        is_partial_preview = orig_partial
    else:
        chosen = "images"
        is_partial_preview = summary["capture_state"] == "partial"

    cover_path = ws.cover_path()

    return {
        "book_id": ws.book_id,
        "title": summary["title"],
        "author": summary["author"],
        "capture_state": summary["capture_state"],
        "page_count": summary["page_count"],
        "pages": pages,
        "available_modes": available_modes,
        "active_mode": chosen,
        "is_partial_preview": is_partial_preview,
        "processed_pages": processed_pages,
        "editions": summary["editions"],
        "cover_url": f"/api/books/{ws.book_id}/assets/{cover_path.name}" if cover_path else "",
        "chapters": chapters,
    }


@app.get("/api/books/{book_id}/exports/{filename}")
def api_download_export(book_id: str, filename: str):
    ws = _resolve_book(book_id)
    safe_name = Path(filename).name
    epub_path = ws.exports_dir / safe_name
    if not epub_path.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy file EPUB")
    return FileResponse(
        epub_path,
        media_type="application/epub+zip",
        filename=safe_name,
    )


@app.post("/api/books/{book_id}/mac-capture")
def api_start_mac_capture(book_id: str, req: MacCaptureRequest) -> dict[str, Any]:
    ws = _resolve_book(book_id)

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        res = run_mac_capture(
            workspace=ws,
            direction=req.direction,
            delay=req.delay,
            max_pages=req.max_pages,
            same_limit=req.same_limit,
            display=req.display,
            countdown=req.countdown,
            resume=req.resume,
            stop_event=rec.stop_event,
            progress_cb=progress_cb,
        )
        return {
            "stopped": res.get("stopped", False),
            "message": f"Hoàn tất chụp Kindle Mac: thêm {res.get('saved_pages', 0)} trang (tổng {res.get('total_pages', 0)} trang).",
        }

    try:
        job = job_manager.start_job(ws.book_id, "mac_capture", _runner)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/books/{book_id}/web-capture/start")
def api_web_capture_start(book_id: str, req: WebCaptureStartRequest) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    with _web_trackers_lock:
        _web_trackers[ws.book_id] = PageIngestTracker(
            ws, same_limit=req.same_limit, resume=req.resume
        )
    return {"ok": True, "book_id": ws.book_id, "total_pages": len(ws.list_pages())}


@app.post("/api/books/{book_id}/web-capture/ingest")
def api_web_capture_ingest(book_id: str, req: WebCaptureIngestRequest) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    try:
        raw_b64 = req.image_base64.split(",")[-1]
        img_bytes = base64.b64decode(raw_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Ảnh base64 không hợp lệ: {exc}") from exc

    with _web_trackers_lock:
        tracker = _web_trackers.get(ws.book_id)
        if tracker is None:
            tracker = PageIngestTracker(ws, same_limit=3, resume=True)
            _web_trackers[ws.book_id] = tracker

    try:
        return tracker.ingest(img_bytes, ext=".png")
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/books/{book_id}/process")
def api_process_and_export(book_id: str, req: ProcessExportRequest) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    if not ws.list_pages():
        raise HTTPException(
            status_code=400,
            detail="Chưa có trang sách nào được chụp hoặc tải lên trong cuốn sách này.",
        )

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        settings = load_settings()
        total_in = 0
        total_out = 0

        def _ocr_cb(ev: dict[str, Any]) -> None:
            nonlocal total_in, total_out
            if "input_tokens" in ev:
                total_in = int(ev["input_tokens"])
            if "output_tokens" in ev:
                total_out = int(ev["output_tokens"])
            progress_cb({**ev, "input_tokens": total_in, "output_tokens": total_out})

        run_ocr_pipeline(
            workspace=ws,
            settings=settings,
            provider_override=req.provider,
            model_override=req.ocr_model or None,
            force=req.force_ocr,
            limit_pages=req.limit_pages,
            stop_event=rec.stop_event,
            progress_cb=_ocr_cb,
        )

        progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản gốc..."})
        orig_epub = build_epub_file(
            workspace=ws,
            mode="original",
        )
        final_epub = orig_epub

        ocr_in_snapshot = total_in
        ocr_out_snapshot = total_out

        if req.mode == "translated":
            src_lang = sanitize_bcp47(ws.detect_source_language() or "ja")
            dst_lang = sanitize_bcp47(req.target_lang)
            if src_lang == dst_lang:
                lang_label = VI_LANG_LABELS.get(src_lang, LANGUAGE_NAMES.get(src_lang, src_lang))
                return {
                    "output_epub": orig_epub.name,
                    "skipped_same_language": True,
                    "message": f"Ngôn ngữ gốc của sách đã là {lang_label} — đã giữ nguyên Bản gốc ({orig_epub.name}), không cần dịch lại!",
                }

            def _tr_cb(ev: dict[str, Any]) -> None:
                in_t = ocr_in_snapshot + int(ev.get("input_tokens", 0))
                out_t = ocr_out_snapshot + int(ev.get("output_tokens", 0))
                progress_cb({**ev, "input_tokens": in_t, "output_tokens": out_t})

            run_translation_pipeline(
                workspace=ws,
                settings=settings,
                target_lang=req.target_lang,
                provider_override=req.provider,
                model_override=req.translate_model or None,
                force=req.force_translate,
                stop_event=rec.stop_event,
                progress_cb=_tr_cb,
            )
            progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản dịch..."})
            final_epub = build_epub_file(
                workspace=ws,
                mode="translated",
                target_lang=req.target_lang,
            )

        return {
            "output_epub": final_epub.name,
            "message": f"Đã xuất thành công {final_epub.name}!",
        }

    try:
        job = job_manager.start_job(
            ws.book_id,
            "process_export",
            _runner,
            request={**req.model_dump(), "force_ocr": False, "force_translate": False},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/books/{book_id}/stop")
def api_stop_job(book_id: str) -> dict[str, Any]:
    stopped = job_manager.stop_book_job(book_id)
    return {"stopped": stopped}


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str) -> dict[str, Any]:
    rec = job_manager.get_job(job_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình")
    return rec.to_dict()


@app.get("/api/amazon/status")
def api_amazon_status() -> dict[str, Any]:
    has_profile = CHROME_PROFILE_DIR.exists() and any(CHROME_PROFILE_DIR.iterdir())
    library_data: dict[str, Any] = {"domain": "read.amazon.co.jp", "books": []}
    if KINDLE_LIBRARY_CACHE.is_file():
        try:
            library_data = json.loads(KINDLE_LIBRARY_CACHE.read_text(encoding="utf-8"))
        except Exception:
            pass
    auth_job = job_manager.get_latest_for_book("__amazon_auth__")
    library_job = job_manager.get_latest_for_book("__amazon_library__")
    return {
        "has_profile": has_profile,
        "library": library_data,
        "auth_job": auth_job.to_dict() if auth_job else None,
        "library_job": library_job.to_dict() if library_job else None,
        "browser_session": get_browser_session_status(),
        "today_captured_books": get_today_capture_stats(),
    }


@app.post("/api/amazon/login")
def api_amazon_login(req: AmazonDomainRequest) -> dict[str, Any]:
    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        res = open_amazon_login(
            domain=req.domain.strip() or "read.amazon.co.jp",
            stop_event=rec.stop_event,
            progress_cb=progress_cb,
            job_id=rec.job_id,
        )
        return {
            "stopped": bool(res.get("stopped")),
            "message": (
                f"Đã lưu phiên đăng nhập Amazon ({res.get('domain')}) thành công!"
                if res.get("authenticated")
                else "Đã đóng cửa sổ đăng nhập Amazon."
            ),
        }

    try:
        job = job_manager.start_job(
            "__amazon_auth__",
            "amazon_login",
            _runner,
            request={"domain": req.domain.strip() or "read.amazon.co.jp"},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/amazon/library")
def api_amazon_library(req: AmazonDomainRequest) -> dict[str, Any]:
    domain = req.domain.strip() or "read.amazon.co.jp"

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        books = sync_kindle_library(
            domain=domain,
            headless=False,
            stop_event=rec.stop_event,
            progress_cb=progress_cb,
            job_id=rec.job_id,
        )
        return {"message": f"Đã tìm thấy {len(books)} sách trên {domain}."}

    try:
        job = job_manager.start_job(
            "__amazon_library__",
            "amazon_library_sync",
            _runner,
            request={"domain": domain},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/kindle-browser/stop")
def api_stop_kindle_browser() -> dict[str, Any]:
    result = request_browser_session_stop()
    owner = result.get("owner") or {}
    if result.get("stopping") and owner.get("book_id"):
        job_manager.stop_book_job(str(owner["book_id"]))
    return {
        "stop_requested": bool(result.get("stopping")),
        "owner": owner,
        "browser_session": get_browser_session_status(),
    }


@app.post("/api/autopilot/run")
def api_autopilot_run(req: AutopilotRunRequest) -> dict[str, Any]:
    try:
        domain, asin = parse_kindle_target(req.kindle_input, req.domain)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    book_id = f"asin-{asin.lower()}"
    default_dir: DirectionType = "left" if "amazon.co.jp" in domain.lower() else "right"
    if req.direction in ("left", "right"):
        default_dir = req.direction

    ws = get_or_create_book(
        title=book_id,
        author="Unknown",
        reading_direction=default_dir,
        source_type="autopilot",
        book_id=book_id,
    )
    meta = ws.load_metadata()
    previous_request = dict(meta.last_autopilot_request or {})
    previous_asin = meta.asin
    previous_domain = meta.domain
    meta.asin = asin
    meta.domain = domain
    meta.last_autopilot_request = req.model_dump()
    ws.save_metadata(meta)

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        settings = load_settings()
        stream_in_tok = 0
        stream_out_tok = 0
        streamer: BackgroundPageOCRStreamer | None = None

        if not req.capture_only:
            def _on_stream_ocr(ev: dict[str, Any]) -> None:
                nonlocal stream_in_tok, stream_out_tok
                stream_in_tok = int(ev.get("input_tokens", stream_in_tok))
                stream_out_tok = int(ev.get("output_tokens", stream_out_tok))
                progress_cb(
                    {
                        "input_tokens": stream_in_tok,
                        "output_tokens": stream_out_tok,
                    }
                )

            streamer = BackgroundPageOCRStreamer(
                workspace=ws,
                settings=settings,
                provider_override=req.provider,
                stop_event=rec.stop_event,
                on_progress=_on_stream_ocr,
            )

        try:
            cap_res = run_web_autopilot_capture(
                workspace=ws,
                asin=asin,
                domain=domain,
                direction=req.direction,
                max_pages=req.max_pages,
                same_limit=3,
                delay=req.delay,
                speed_profile=req.speed_profile,
                headless=req.headless,
                resume=req.resume,
                stop_event=rec.stop_event,
                progress_cb=progress_cb,
                on_page_saved=streamer.enqueue if streamer is not None else None,
                job_id=rec.job_id,
            )
        finally:
            if streamer is not None:
                stream_stats = streamer.drain_and_join_current()
                stream_in_tok = int(stream_stats.get("input_tokens", stream_in_tok))
                stream_out_tok = int(stream_stats.get("output_tokens", stream_out_tok))

        if cap_res.get("stopped"):
            return {"stopped": True, "message": "Đã dừng trong lúc lấy trang sách."}

        if req.capture_only:
            return {
                "message": f"Đã lấy xong {cap_res.get('total_pages', 0)} trang sách về máy!",
            }

        total_in = stream_in_tok
        total_out = stream_out_tok

        def _ocr_cb(ev: dict[str, Any]) -> None:
            nonlocal total_in, total_out
            if "input_tokens" in ev:
                total_in = stream_in_tok + int(ev["input_tokens"])
            if "output_tokens" in ev:
                total_out = stream_out_tok + int(ev["output_tokens"])
            progress_cb({**ev, "input_tokens": total_in, "output_tokens": total_out})

        run_ocr_pipeline(
            workspace=ws,
            settings=settings,
            provider_override=req.provider,
            limit_pages=None if req.resume else req.max_pages,
            stop_event=rec.stop_event,
            progress_cb=_ocr_cb,
        )

        progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản gốc..."})
        orig_epub = build_epub_file(
            workspace=ws,
            mode="original",
        )
        final_epub = orig_epub

        ocr_in_snapshot = total_in
        ocr_out_snapshot = total_out

        if req.mode == "translated":
            src_lang = sanitize_bcp47(ws.detect_source_language() or "ja")
            dst_lang = sanitize_bcp47(req.target_lang)
            if src_lang == dst_lang:
                lang_label = VI_LANG_LABELS.get(src_lang, LANGUAGE_NAMES.get(src_lang, src_lang))
                return {
                    "output_epub": orig_epub.name,
                    "skipped_same_language": True,
                    "message": f"Ngôn ngữ gốc của sách đã là {lang_label} — đã giữ nguyên Bản gốc ({orig_epub.name}), không cần dịch lại!",
                }

            def _tr_cb(ev: dict[str, Any]) -> None:
                in_t = ocr_in_snapshot + int(ev.get("input_tokens", 0))
                out_t = ocr_out_snapshot + int(ev.get("output_tokens", 0))
                progress_cb({**ev, "input_tokens": in_t, "output_tokens": out_t})

            run_translation_pipeline(
                workspace=ws,
                settings=settings,
                target_lang=req.target_lang,
                provider_override=req.provider,
                stop_event=rec.stop_event,
                progress_cb=_tr_cb,
            )
            progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản dịch..."})
            final_epub = build_epub_file(
                workspace=ws,
                mode="translated",
                target_lang=req.target_lang,
            )

        return {
            "output_epub": final_epub.name,
            "message": f"⚡ Hoàn tất! Đã xuất {final_epub.name}",
        }

    try:
        job = job_manager.start_job(
            ws.book_id,
            "autopilot",
            _runner,
            request=req.model_dump(),
        )
    except RuntimeError as exc:
        meta = ws.load_metadata()
        meta.last_autopilot_request = previous_request
        meta.asin = previous_asin
        meta.domain = previous_domain
        ws.save_metadata(meta)
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {
        "book_id": ws.book_id,
        "book": ws.status_summary(),
        "job": job.to_dict(),
    }


STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
