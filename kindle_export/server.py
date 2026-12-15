from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from .ai_providers import AIError, build_ai_adapter, list_available_models, trigger_subscription_login
from .autopilot_web import (
    CHROME_PROFILE_DIR,
    KINDLE_LIBRARY_CACHE,
    _should_replace_placeholder_title,
    apply_library_book_flags,
    get_today_capture_stats,
    get_browser_session_status,
    open_amazon_login,
    parse_kindle_target,
    request_browser_session_stop,
    run_web_autopilot_capture,
    sync_kindle_library,
)
from .batch_queue import batch_queue
from .capture_mac import PageIngestTracker, run_mac_capture
from .capture_validation import validate_capture_files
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
from .markdown_builder import build_markdown_archive
from .models import (
    DirectionType,
    DocumentBlock,
    MergedDocument,
    OutputMode,
    TranslatedDocument,
    utc_now_iso,
)
from .ocr_pipeline import (
    BackgroundPageOCRStreamer,
    join_broken_text,
    load_valid_cached_ocr,
    run_ocr_pipeline,
    should_merge_paragraphs,
    should_reset_prose_after_page,
)
from .storage import (
    BookWorkspace,
    atomic_write_bytes,
    atomic_write_json,
    get_or_create_book,
    list_all_books,
    slugify,
    document_fingerprint,
    save_cover_image,
)
from .toc_utils import group_blocks_into_chapters, load_book_toc_context
from .translator import (
    LANGUAGE_NAMES,
    audit_and_repair_japanese_residuals,
    run_style_quick_test,
    run_translation_pipeline,
    run_translation_preview,
    translate_book_title,
)
from .translation_styles import (
    TranslationStyleDefinition,
    compile_translation_prompt,
    get_style_by_id,
    resolve_effective_style,
    validate_system_prompt_template,
)
from .updater import (
    check_for_updates,
    get_update_status,
    is_update_supported,
    prepare_and_launch_update,
    start_background_download,
    start_periodic_update_checks,
)

VI_LANG_LABELS = {
    "ja": "Tiếng Nhật",
    "vi": "Tiếng Việt",
    "en": "Tiếng Anh",
}


def _is_confirmed_incomplete_epub(
    ws: BookWorkspace, source_info: dict[str, Any] | None
) -> bool:
    if not source_info or source_info.get("source_format") != "epub":
        return False
    filename = str(source_info.get("artifact_filename") or "")
    if (
        not filename
        or Path(filename).name != filename
        or not filename.lower().endswith(".epub")
    ):
        return False
    epub_path = ws.exports_dir / filename
    try:
        manifest = json.loads(epub_path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        isinstance(manifest, dict)
        and manifest.get("capture_warning_accepted") is True
        and manifest.get("source_version_id") == source_info.get("source_version_id")
    )


def _require_verified_autopilot_capture(
    ws: BookWorkspace, allow_confirmed_incomplete_epub: bool = False
) -> None:
    if ws.load_metadata().source_type != "autopilot":
        return
    summary = ws.status_summary()
    if summary.get("capture_state") == "complete":
        return
    state = summary.get("capture_state")
    if state == "incomplete" and allow_confirmed_incomplete_epub:
        return
    if state == "incomplete":
        detail = "Mục lục cho thấy sách đang thiếu chương. Hãy lấy lại từ Trang bìa trước khi tạo EPUB hoặc dịch."
    elif state == "unverified":
        detail = "Chưa xác minh được sách bắt đầu từ Trang bìa. Hãy kiểm tra mục lục Kindle và lấy lại từ đầu."
    else:
        detail = "Sách chưa được lấy tới cuối. Hãy hoàn tất việc lấy trang trước khi tạo EPUB hoặc dịch."
    raise HTTPException(status_code=409, detail=detail)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    if "PYTEST_CURRENT_TEST" not in os.environ:
        start_periodic_update_checks(initial_delay_sec=8.0)
    yield


app = FastAPI(title="Moneta", version=APP_VERSION, lifespan=_app_lifespan)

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
AMAZON_AUTH_JOB_KEY = "__amazon_auth__"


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
    translation_style: str | None = None
    translation_notes: str | None = None


class EditTranslationRequest(BaseModel):
    target_lang: str
    replacements: dict[str, str] = Field(default_factory=dict)
    find_text: str = ""
    replace_text: str = ""
    instruction: str = ""
    chapter_block_ids: list[str] = Field(default_factory=list)
    provider: str | None = None
    model: str | None = None


class ForceCreateEpubRequest(BaseModel):
    confirm_incomplete: bool = False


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


class TranslationRequest(BaseModel):
    target_lang: str = "vi"
    provider: ProviderType | None = None
    translate_model: str | None = None
    translation_style: str = "auto"
    resolved_translation_style: str | None = None
    translation_notes: str = ""
    force_translate: bool = False
    translation_id: str | None = None
    source_version_id: str | None = None


class ResumeTranslationRequest(BaseModel):
    provider: ProviderType | None = None
    translate_model: str | None = None


class AmazonDomainRequest(BaseModel):
    domain: str = "read.amazon.co.jp"
    headless: bool = True


class ProviderLoginRequest(BaseModel):
    provider: Literal["gemini_sub", "chatgpt_sub"]


class StylePromptPreviewRequest(BaseModel):
    style_id: str = "natural"
    style_name: str = ""
    style_prompt: str = ""
    examples: str = ""
    system_prompt_template: str | None = None
    book_notes: str = ""
    source_lang: str = "ja"
    target_lang: str = "vi"
    sample_text: str = ""


class StyleQuickTestRequest(BaseModel):
    sample_text: str = ""
    target_lang: str = "vi"
    source_lang: str = "ja"
    style_id: str = "natural"
    style_name: str = ""
    style_prompt: str = ""
    examples: str = ""
    system_prompt_template: str | None = None
    book_notes: str = ""
    provider: ProviderType | None = None
    model: str | None = None


class AutopilotRunRequest(BaseModel):
    kindle_input: str
    domain: str = "read.amazon.co.jp"
    direction: Literal["auto", "left", "right"] = "auto"
    mode: OutputMode = "original"
    target_lang: str = "vi"
    provider: ProviderType | None = None
    translate_model: str | None = None
    translation_style: str = "auto"
    translation_notes: str = ""
    translation_preview_first: bool = False
    resolved_translation_style: str | None = None
    translation_id: str | None = None
    max_pages: int = Field(default=1000, ge=1, le=5000)
    delay: float = Field(default=0.8, ge=0.3, le=10.0)
    speed_profile: SpeedProfile = "safe"
    headless: bool = True
    resume: bool = False
    capture_only: bool = False
    open_in_books: bool = False


class BatchQueueBookInput(BaseModel):
    asin: str
    title: str = ""
    author: str = ""
    cover_url: str = ""
    domain: str = "read.amazon.co.jp"


class BatchQueueEnqueueRequest(BaseModel):
    books: list[BatchQueueBookInput]
    domain: str = "read.amazon.co.jp"
    direction: Literal["auto", "left", "right"] = "auto"
    mode: OutputMode = "original"
    target_lang: str = "vi"
    provider: ProviderType | None = None
    translate_model: str | None = None
    translation_style: str = "auto"
    translation_notes: str = ""
    max_pages: int = Field(default=1000, ge=1, le=5000)
    delay: float = Field(default=0.8, ge=0.3, le=10.0)
    speed_profile: SpeedProfile = "safe"
    headless: bool = True
    capture_only: bool = False


class BatchQueueResumeRequest(BaseModel):
    override_daily_quota: bool = False


class BatchQueueStopRequest(BaseModel):
    cancel_remaining: bool = False


class UpdateCheckRequest(BaseModel):
    auto_download: bool | None = None


class UpdateInstallRequest(BaseModel):
    quit_backend: bool = False


def _has_active_work_for_update() -> bool:
    if job_manager.has_running_jobs():
        return True
    if get_browser_session_status().get("active"):
        return True
    return batch_queue.get_state().get("status") == "running"


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    return {"ok": True, "service": "moneta", "env": APP_ENV, "version": APP_VERSION}


@app.get("/api/updates/status")
def api_updates_status() -> dict[str, Any]:
    return get_update_status()


@app.post("/api/updates/check")
def api_updates_check(req: UpdateCheckRequest | None = None) -> dict[str, Any]:
    if not is_update_supported():
        return get_update_status()
    settings = load_settings()
    auto_dl = (
        bool(req.auto_download)
        if req is not None and req.auto_download is not None
        else bool(settings.auto_download_updates)
    )
    return check_for_updates(auto_download=auto_dl)


@app.post("/api/updates/download")
def api_updates_download() -> dict[str, Any]:
    if not is_update_supported():
        raise HTTPException(status_code=400, detail="Bản Dev tắt tính năng tải cập nhật.")
    try:
        return start_background_download()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/updates/install")
def api_updates_install(req: UpdateInstallRequest | None = None) -> dict[str, Any]:
    if not is_update_supported():
        raise HTTPException(status_code=400, detail="Bản Dev tắt tính năng cài đặt cập nhật.")
    try:
        res = prepare_and_launch_update(
            has_active_work_fn=_has_active_work_for_update,
            server_pid=os.getpid(),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if req and req.quit_backend:
        timer = threading.Timer(0.4, lambda: os.kill(os.getpid(), signal.SIGTERM))
        timer.daemon = True
        timer.start()
    return res


@app.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    return public_settings_dict()


@app.put("/api/settings")
def api_update_settings(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        updated = save_settings(payload)
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return public_settings_dict(updated)


def _draft_style_from_request(
    settings: Any,
    style_id: str,
    style_name: str,
    style_prompt: str,
    examples: str,
) -> TranslationStyleDefinition:
    base = resolve_effective_style(style_id, settings)
    return TranslationStyleDefinition(
        id=(style_id or base.id).strip() or base.id,
        name=(style_name or "").strip() or base.name,
        description=base.description,
        style_prompt=style_prompt if style_prompt != "" or style_name != "" else base.style_prompt,
        examples=examples,
        is_builtin=base.is_builtin,
    )


@app.post("/api/settings/styles/preview-prompt")
def api_preview_style_prompt(req: StylePromptPreviewRequest) -> dict[str, Any]:
    settings = load_settings()
    style_def = _draft_style_from_request(
        settings,
        req.style_id,
        req.style_name,
        req.style_prompt,
        req.examples,
    )
    template = (
        req.system_prompt_template
        if req.system_prompt_template is not None
        else settings.system_prompt_template
    )
    sample_lines = [line.strip() for line in (req.sample_text or "").splitlines() if line.strip()][:4]
    if not sample_lines:
        sample_lines = ["<Nội dung đoạn sách>"]
    payload_items = [
        {"id": f"b{idx:05d}", "type": "paragraph", "text": line, "table_rows": []}
        for idx, line in enumerate(sample_lines, start=1)
    ]
    source_label = LANGUAGE_NAMES.get(req.source_lang.lower().strip(), req.source_lang)
    target_label = LANGUAGE_NAMES.get(req.target_lang.lower().strip(), req.target_lang)
    compiled_prompt, prompt_hash = compile_translation_prompt(
        payload_items=payload_items,
        target_lang_label=target_label,
        book_title="Tên sách mẫu",
        style=style_def,
        source_lang_label=source_label,
        book_notes=req.book_notes,
        system_prompt_template=template,
    )
    return {
        "compiled_prompt": compiled_prompt,
        "prompt_hash": prompt_hash,
        "warnings": validate_system_prompt_template(template),
    }


@app.post("/api/settings/styles/test")
def api_test_translation_style(req: StyleQuickTestRequest) -> dict[str, Any]:
    sample = (req.sample_text or "").strip()
    if not sample:
        raise HTTPException(status_code=422, detail="Hãy nhập ít nhất 1 đoạn văn mẫu để thử dịch.")
    if len(sample) > 4000:
        raise HTTPException(status_code=422, detail="Đoạn văn mẫu thử dịch tối đa 4.000 ký tự.")
    settings = load_settings()
    style_def = _draft_style_from_request(
        settings,
        req.style_id,
        req.style_name,
        req.style_prompt,
        req.examples,
    )
    template = (
        req.system_prompt_template
        if req.system_prompt_template is not None
        else settings.system_prompt_template
    )
    try:
        return run_style_quick_test(
            settings=settings,
            sample_text=sample,
            target_lang=req.target_lang,
            source_lang=req.source_lang,
            style_def=style_def,
            system_prompt_template=template,
            book_notes=req.book_notes,
            provider_override=req.provider,
            model_override=req.model,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/providers/models")
def api_provider_models(provider: str, refresh: bool = False) -> dict[str, Any]:
    try:
        return {"provider": provider, "models": list_available_models(provider, refresh)}
    except AIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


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
    summary["source_versions"] = ws.list_source_versions()
    pages = [p.name for p in ws.list_pages()]
    summary["pages"] = pages
    job = job_manager.get_latest_for_book(ws.book_id)
    summary["latest_job"] = job.to_dict() if job else None
    return summary


def _load_translation_runs(ws: BookWorkspace) -> list[dict[str, Any]]:
    if not ws.translation_runs_path.is_file():
        return []
    try:
        data = json.loads(ws.translation_runs_path.read_text(encoding="utf-8"))
        return data.get("runs", []) if isinstance(data, dict) else []
    except Exception:
        return []


def _save_translation_run(ws: BookWorkspace, update: dict[str, Any]) -> None:
    runs = _load_translation_runs(ws)
    run_id = str(update["translation_id"])
    existing = next((entry for entry in runs if entry.get("translation_id") == run_id), {})
    existing.update(update)
    runs = [entry for entry in runs if entry.get("translation_id") != run_id]
    runs.append(existing)
    atomic_write_json(ws.translation_runs_path, {"runs": runs})


def _publish_translation_version(
    ws: BookWorkspace, translated: TranslatedDocument
) -> str:
    target_lang = sanitize_bcp47(translated.target_language)
    translation_id = translated.translation_id
    run_document = ws.translation_run_document_path(translation_id)
    current_title = ws.load_metadata().title.strip()
    output_title = (
        translated.translated_title.strip()
        if translated.source_book_title.strip() == current_title
        else current_title
    )
    file_name = f"{slugify(output_title, fallback=ws.book_id)}_{target_lang}_{translation_id}.epub"
    final_epub = ws.exports_dir / file_name
    temp_epub = ws.exports_dir / f".{file_name}.tmp"
    try:
        build_epub_file(
            workspace=ws,
            mode="translated",
            target_lang=target_lang,
            output_path=temp_epub,
            translated_doc_override=run_document,
        )
        os.replace(temp_epub, final_epub)
        temp_manifest = temp_epub.with_suffix(".json")
        if temp_manifest.is_file():
            os.replace(temp_manifest, final_epub.with_suffix(".json"))
    finally:
        if temp_epub.exists():
            temp_epub.unlink()

    atomic_write_json(
        ws.translation_version_document_path(target_lang, translation_id),
        translated.model_dump(),
    )
    atomic_write_json(ws.translated_doc_path(target_lang), translated.model_dump())
    source_version_label = ""
    if translated.source_version_id:
        try:
            source_version_label = ws.load_source_version(
                translated.source_version_id
            ).source_label
        except (FileNotFoundError, ValueError):
            pass
    version = {
        "translation_id": translation_id,
        "target_lang": target_lang,
        "filename": file_name,
        "created_at": translated.created_at,
        "provider": translated.provider,
        "model": translated.model,
        "translation_style": translated.translation_style,
        "resolved_translation_style": translated.resolved_translation_style,
        "translation_style_name": translated.translation_style_name,
        "translation_notes": translated.translation_notes,
        "prompt_hash": translated.prompt_hash,
        "quality_scan": translated.quality_scan,
        "source_version_id": translated.source_version_id,
        "source_version_label": source_version_label,
    }
    try:
        history = json.loads(ws.translation_history_path.read_text(encoding="utf-8"))
    except Exception:
        history = {"versions": []}
    versions = [
        entry
        for entry in history.get("versions", [])
        if entry.get("translation_id") != translation_id
    ]
    versions.append(version)
    atomic_write_json(ws.translation_history_path, {"versions": versions})
    return file_name


def _validate_requested_translation_style(
    requested_style: str, settings: Any, *, fallback_if_missing: bool = False
) -> str:
    style_id = (requested_style or "auto").strip() or "auto"
    if style_id == "auto":
        return "auto"
    if get_style_by_id(style_id, settings) is not None:
        return style_id
    if fallback_if_missing:
        return "natural"
    raise HTTPException(status_code=422, detail="Không tìm thấy phong cách dịch đã chọn.")


def _start_translation_job(
    ws: BookWorkspace,
    req: TranslationRequest,
    preview_only: bool = False,
) -> dict[str, Any]:
    if job_manager.get_active_for_book(ws.book_id):
        raise HTTPException(
            status_code=409,
            detail="Cuốn sách này đang có một tiến trình chạy nền. Hãy đợi xong hoặc bấm Dừng trước.",
        )
    current_settings = load_settings()
    validated_style = _validate_requested_translation_style(
        req.translation_style, current_settings
    )
    if validated_style != req.translation_style:
        req = req.model_copy(update={"translation_style": validated_style})
    selected_source_info = None
    allow_confirmed_incomplete_epub = False
    if req.source_version_id:
        source_versions = {
            str(version.get("source_version_id") or ""): version
            for version in ws.list_source_versions()
        }
        selected_source_info = source_versions.get(req.source_version_id)
        if not selected_source_info:
            raise HTTPException(status_code=404, detail="Không tìm thấy phiên bản nguồn đã chọn.")
        allow_confirmed_incomplete_epub = _is_confirmed_incomplete_epub(
            ws, selected_source_info
        )
    _require_verified_autopilot_capture(
        ws, allow_confirmed_incomplete_epub=allow_confirmed_incomplete_epub
    )
    source_document = None
    if req.source_version_id:
        source_info = selected_source_info
        if not source_info.get("is_complete"):
            raise HTTPException(
                status_code=409,
                detail="Nguồn đã chọn chưa đủ nội dung. Hãy chọn nguồn hoàn chỉnh hoặc lấy đủ sách.",
            )
        try:
            source_document = ws.load_source_version(req.source_version_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="Không tìm thấy phiên bản nguồn đã chọn.") from exc
        if source_document.book_id != ws.book_id:
            raise HTTPException(status_code=409, detail="Phiên bản nguồn thuộc cuốn sách khác.")
        if not source_document.blocks:
            raise HTTPException(status_code=409, detail="Phiên bản nguồn không có nội dung để dịch.")
        source_fingerprint = document_fingerprint(source_document.blocks)
        if (
            source_document.content_fingerprint
            and source_document.content_fingerprint != source_fingerprint
        ) or (
            source_info.get("content_fingerprint")
            and source_info["content_fingerprint"] != source_fingerprint
        ):
            raise HTTPException(status_code=409, detail="Phiên bản nguồn bị sai fingerprint; hãy nhập lại nguồn.")
        if sanitize_bcp47(source_document.detected_language) == sanitize_bcp47(req.target_lang):
            raise HTTPException(status_code=409, detail="Ngôn ngữ đích trùng với nguồn đã chọn.")
    elif ws.merged_path.is_file():
        current_source = next(
            (
                version
                for version in ws.list_source_versions()
                if version.get("is_current") and version.get("source_format") == "ocr"
            ),
            None,
        )
        if not current_source or not current_source.get("is_complete"):
            raise HTTPException(
                status_code=409,
                detail="OCR hiện tại chưa đủ nội dung. Hãy chọn nguồn hoàn chỉnh hoặc lấy đủ sách.",
            )
    translation_id = req.translation_id or uuid.uuid4().hex[:12]
    req = req.model_copy(update={"translation_id": translation_id})
    meta_for_style = ws.load_metadata()
    meta_for_style.translation_style = req.translation_style
    meta_for_style.translation_notes = req.translation_notes
    ws.save_metadata(meta_for_style)
    now = utc_now_iso()
    _save_translation_run(
        ws,
        {
            "translation_id": translation_id,
            "target_lang": req.target_lang.lower().strip(),
            "status": "running",
            "request": req.model_dump(),
            "created_at": now,
            "updated_at": now,
        },
    )

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        try:
            settings = load_settings()
            if preview_only:
                progress_cb(
                    {
                        "phase": "translating",
                        "message": "Đang dịch thử một đoạn trong sách...",
                    }
                )
                preview = run_translation_preview(
                    workspace=ws,
                    settings=settings,
                    target_lang=req.target_lang,
                    provider_override=req.provider,
                    model_override=req.translate_model or None,
                    translation_style=req.translation_style,
                    source_document=source_document,
                    book_notes=req.translation_notes,
                )
                _save_translation_run(
                    ws,
                    {
                        "translation_id": translation_id,
                        "target_lang": req.target_lang.lower().strip(),
                        "status": "preview_ready",
                        "request": req.model_dump(),
                        "provider": preview["provider"],
                        "model": preview["model"],
                        "resolved_translation_style": preview[
                            "resolved_translation_style"
                        ],
                        "updated_at": utc_now_iso(),
                    },
                )
                return {
                    "translation_id": translation_id,
                    "translation_preview": preview,
                    "message": "Đã tạo bản dịch thử.",
                }

            if source_document is None:
                run_ocr_pipeline(
                    workspace=ws,
                    settings=settings,
                    provider_override=req.provider,
                    stop_event=rec.stop_event,
                    progress_cb=progress_cb,
                )
            source_lang = sanitize_bcp47(
                source_document.detected_language
                if source_document
                else ws.detect_source_language() or "ja"
            )
            target_lang = sanitize_bcp47(req.target_lang)
            if source_lang == target_lang:
                raise RuntimeError("Ngôn ngữ đích trùng với bản gốc của sách.")

            translated = run_translation_pipeline(
                workspace=ws,
                settings=settings,
                target_lang=target_lang,
                provider_override=req.provider,
                model_override=req.translate_model or None,
                translation_style=req.translation_style,
                resolved_translation_style=req.resolved_translation_style,
                translation_id=translation_id,
                force=req.force_translate,
                stop_event=rec.stop_event,
                progress_cb=progress_cb,
                source_document=source_document,
                book_notes=req.translation_notes,
            )
            file_name = _publish_translation_version(ws, translated)
            _save_translation_run(
                ws,
                {
                    "translation_id": translation_id,
                    "target_lang": target_lang,
                    "status": "completed",
                    "request": req.model_dump(),
                    "provider": translated.provider,
                    "model": translated.model,
                    "resolved_translation_style": translated.resolved_translation_style,
                    "quality_scan": translated.quality_scan,
                    "filename": file_name,
                    "updated_at": utc_now_iso(),
                },
            )
            quality = translated.quality_scan
            quality_message = ""
            if quality.get("status") == "failed":
                quality_message = " Bước tự rà chữ Nhật chưa chạy xong; có thể bấm ‘Rà & sửa’ trong trình đọc để thử lại."
            elif quality.get("repaired_blocks", 0):
                quality_message = f" Đã tự rà và sửa {quality['repaired_blocks']} đoạn còn sót tiếng Nhật."
            elif quality.get("candidate_blocks", 0):
                quality_message = f" Đã rà {quality['candidate_blocks']} đoạn có chữ Nhật; không phát hiện lỗi dịch cần sửa."
            return {
                "translation_id": translation_id,
                "output_epub": file_name,
                "message": f"Đã xuất thành công {file_name}.{quality_message}",
            }
        except Exception:
            _save_translation_run(
                ws,
                {
                    "translation_id": translation_id,
                    "target_lang": req.target_lang.lower().strip(),
                    "status": "stopped" if rec.stop_event.is_set() else "failed",
                    "request": req.model_dump(),
                    "updated_at": utc_now_iso(),
                },
            )
            raise

    try:
        job = job_manager.start_job(
            ws.book_id,
            "translation_preview" if preview_only else "translation",
            _runner,
            request={**req.model_dump(), "translation_preview": preview_only},
        )
    except RuntimeError as exc:
        _save_translation_run(
            ws,
            {
                "translation_id": translation_id,
                "target_lang": req.target_lang.lower().strip(),
                "status": "failed",
                "request": req.model_dump(),
                "updated_at": utc_now_iso(),
            },
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/books/{book_id}/translation-preview")
def api_translation_preview(book_id: str, req: TranslationRequest) -> dict[str, Any]:
    return _start_translation_job(_resolve_book(book_id), req, preview_only=True)


@app.post("/api/books/{book_id}/translations")
def api_start_translation(book_id: str, req: TranslationRequest) -> dict[str, Any]:
    return _start_translation_job(_resolve_book(book_id), req)


@app.post("/api/books/{book_id}/translations/{target_lang}/translate-title")
def api_translate_existing_book_title(book_id: str, target_lang: str) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    lang = sanitize_bcp47(target_lang)
    translated_path = ws.translated_doc_path(lang)
    if not translated_path.is_file():
        raise HTTPException(status_code=404, detail="Chưa có bản dịch để dịch tên sách.")
    try:
        current = TranslatedDocument.model_validate(
            json.loads(translated_path.read_text(encoding="utf-8"))
        )
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Không đọc được dữ liệu bản dịch.") from exc
    if current.target_language.lower() != lang.lower():
        raise HTTPException(status_code=409, detail="Ngôn ngữ bản dịch không khớp yêu cầu.")
    source_title = ws.load_metadata().title.strip()
    if (
        current.translated_title.strip()
        and current.source_book_title.strip() == source_title
    ):
        return {"translated_title": current.translated_title, "already_translated": True}

    translation_id = uuid.uuid4().hex[:12]
    now = utc_now_iso()
    _save_translation_run(
        ws,
        {
            "translation_id": translation_id,
            "target_lang": lang,
            "status": "running",
            "request": {"target_lang": lang, "operation": "translate_title_only"},
            "created_at": now,
            "updated_at": now,
        },
    )

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        try:
            latest = TranslatedDocument.model_validate(
                json.loads(translated_path.read_text(encoding="utf-8"))
            )
            if (
                latest.translated_title.strip()
                and latest.source_book_title.strip() == source_title
            ):
                return {"translated_title": latest.translated_title, "already_translated": True}
            settings = load_settings()
            supported_providers = {"gemini_sub", "chatgpt_sub", "openai", "gemini"}
            provider_override = latest.provider if latest.provider in supported_providers else None
            adapter, provider_name = build_ai_adapter(settings, provider_override)
            model_name = latest.model if provider_override else ""
            if not model_name:
                model_name = {
                    "gemini_sub": settings.gemini_sub_model,
                    "chatgpt_sub": settings.chatgpt_sub_model,
                    "gemini": settings.gemini_translate_model,
                    "openai": settings.openai_translate_model,
                }.get(provider_name, "")
            target_label = LANGUAGE_NAMES.get(lang.lower(), lang)
            progress_cb(
                {"phase": "translating", "message": f"Đang dịch tên sách sang {target_label}..."}
            )
            localized_title = translate_book_title(
                adapter=adapter,
                book_title=source_title,
                target_lang=lang,
                model=model_name,
                translation_style=(latest.resolved_translation_style or latest.translation_style),
                glossary=latest.glossary,
                settings=settings,
                book_notes=latest.translation_notes,
            )
            if rec.stop_event.is_set():
                raise RuntimeError("Đã dừng dịch tên sách theo yêu cầu.")

            updated = latest.model_copy(
                update={
                    "translation_id": translation_id,
                    "created_at": utc_now_iso(),
                    "translated_title": localized_title,
                    "source_book_title": source_title,
                }
            )
            atomic_write_json(
                ws.translation_run_document_path(translation_id), updated.model_dump()
            )
            file_name = _publish_translation_version(ws, updated)
            _save_translation_run(
                ws,
                {
                    "translation_id": translation_id,
                    "target_lang": lang,
                    "status": "completed",
                    "request": {"target_lang": lang, "operation": "translate_title_only"},
                    "provider": latest.provider,
                    "model": latest.model,
                    "filename": file_name,
                    "updated_at": utc_now_iso(),
                },
            )
            return {"translated_title": localized_title, "output_epub": file_name}
        except Exception:
            _save_translation_run(
                ws,
                {
                    "translation_id": translation_id,
                    "target_lang": lang,
                    "status": "stopped" if rec.stop_event.is_set() else "failed",
                    "request": {"target_lang": lang, "operation": "translate_title_only"},
                    "updated_at": utc_now_iso(),
                },
            )
            raise

    try:
        job = job_manager.start_job(
            ws.book_id,
            "translation_title",
            _runner,
            request={"target_lang": lang, "translation_id": translation_id},
        )
    except RuntimeError as exc:
        _save_translation_run(
            ws,
            {
                "translation_id": translation_id,
                "target_lang": lang,
                "status": "failed",
                "request": {"target_lang": lang, "operation": "translate_title_only"},
                "updated_at": utc_now_iso(),
            },
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"book_id": ws.book_id, "job": job.to_dict()}


@app.post("/api/books/{book_id}/translations/{target_lang}/audit-repair")
def api_audit_repair_translation(book_id: str, target_lang: str) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    lang = sanitize_bcp47(target_lang)
    source_path = ws.translated_doc_path(lang)
    if not source_path.is_file():
        raise HTTPException(status_code=404, detail="Chưa có bản dịch để rà soát.")
    try:
        translated = TranslatedDocument.model_validate(
            json.loads(source_path.read_text(encoding="utf-8"))
        )
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Không đọc được dữ liệu sách để rà soát.") from exc
    try:
        if translated.source_version_id:
            source_document = ws.load_source_version(translated.source_version_id)
        elif ws.merged_path.is_file():
            source_document = MergedDocument.model_validate(
                json.loads(ws.merged_path.read_text(encoding="utf-8"))
            )
        else:
            raise FileNotFoundError("Không còn nguồn đã dùng cho bản dịch.")
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Không còn đọc được nguồn đã dùng cho bản dịch.") from exc
    if source_document.book_id != ws.book_id:
        raise HTTPException(status_code=409, detail="Nguồn đã dùng thuộc cuốn sách khác.")
    source_fingerprint = document_fingerprint(source_document.blocks)
    if source_document.content_fingerprint and source_document.content_fingerprint != source_fingerprint:
        raise HTTPException(status_code=409, detail="Fingerprint của nguồn bị sai; hãy nhập lại nguồn.")
    if translated.source_fingerprint and translated.source_fingerprint != source_fingerprint:
        raise HTTPException(
            status_code=409,
            detail="Nguồn đã dùng thay đổi sau khi dịch. Hãy dịch lại trước khi rà soát.",
        )
    if not source_document.detected_language.lower().startswith("ja"):
        raise HTTPException(status_code=422, detail="Tính năng này hiện chỉ hỗ trợ sách gốc tiếng Nhật.")
    if translated.target_language.lower() != lang.lower():
        raise HTTPException(status_code=409, detail="Ngôn ngữ bản dịch không khớp với yêu cầu.")
    if job_manager.get_active_for_book(ws.book_id):
        raise HTTPException(
            status_code=409,
            detail="Cuốn sách này đang có một tiến trình chạy nền. Hãy đợi xong hoặc bấm Dừng trước.",
        )

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        current = TranslatedDocument.model_validate(
            json.loads(source_path.read_text(encoding="utf-8"))
        )
        settings = load_settings()
        supported_providers = {"gemini_sub", "chatgpt_sub", "openai", "gemini"}
        provider_override = current.provider if current.provider in supported_providers else None
        adapter, provider_name = build_ai_adapter(settings, provider_override)
        model_name = current.model if provider_override else ""
        if not model_name:
            model_name = {
                "gemini_sub": settings.gemini_sub_model,
                "chatgpt_sub": settings.chatgpt_sub_model,
                "gemini": settings.gemini_translate_model,
                "openai": settings.openai_translate_model,
            }.get(provider_name, "")
        title = ws.load_metadata().title
        target_label = LANGUAGE_NAMES.get(lang.lower(), lang)
        updated_blocks, quality = audit_and_repair_japanese_residuals(
            source_blocks=source_document.blocks,
            translated_blocks=current.blocks,
            adapter=adapter,
            model=model_name,
            target_lang_label=target_label,
            book_title=title,
            translation_style=current.resolved_translation_style or current.translation_style,
            glossary=current.glossary,
            preserve_markdown=current.source_format == "markdown",
            settings=settings,
            book_notes=current.translation_notes,
            stop_event=rec.stop_event,
            progress_cb=progress_cb,
        )
        if rec.stop_event.is_set():
            return {"stopped": True, "message": "Đã dừng rà soát theo yêu cầu."}
        if quality.get("repaired_blocks", 0) == 0:
            message = (
                "Không tìm thấy đoạn nào còn chữ Nhật cần rà; không tạo phiên bản EPUB mới."
                if quality.get("candidate_blocks", 0) == 0
                else (
                    f"Đã rà {quality['candidate_blocks']} đoạn có chữ Nhật; "
                    "không có lỗi dịch cần sửa. Không tạo phiên bản EPUB mới."
                )
            )
            return {
                "scanned_blocks": quality.get("scanned_blocks", 0),
                "candidate_blocks": quality.get("candidate_blocks", 0),
                "repaired_blocks": 0,
                "message": message,
            }

        translation_id = uuid.uuid4().hex[:12]
        repaired = current.model_copy(
            update={
                "translation_id": translation_id,
                "created_at": utc_now_iso(),
                "provider": provider_name,
                "model": model_name,
                "quality_scan": quality,
                "blocks": updated_blocks,
            }
        )
        run_path = ws.translation_run_document_path(translation_id)
        atomic_write_json(run_path, repaired.model_dump())
        try:
            filename = _publish_translation_version(ws, repaired)
        except Exception:
            run_path.unlink(missing_ok=True)
            raise
        _save_translation_run(
            ws,
            {
                "translation_id": translation_id,
                "target_lang": lang,
                "status": "completed",
                "provider": provider_name,
                "model": model_name,
                "quality_scan": quality,
                "filename": filename,
                "created_at": repaired.created_at,
                "updated_at": utc_now_iso(),
            },
        )
        return {
            "output_epub": filename,
            "translation_id": translation_id,
            "scanned_blocks": quality.get("candidate_blocks", 0),
            "repaired_blocks": quality["repaired_blocks"],
            "input_tokens": quality.get("input_tokens", 0),
            "output_tokens": quality.get("output_tokens", 0),
            "message": (
                f"Đã sửa {quality['repaired_blocks']} đoạn và tạo phiên bản EPUB mới {filename}."
            ),
        }

    try:
        job = job_manager.start_job(
            ws.book_id,
            "translation_audit",
            _runner,
            request={"target_lang": lang, "translation_audit": True},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"book_id": ws.book_id, "job": job.to_dict()}


@app.post("/api/books/{book_id}/translations/{target_lang}/edit")
def api_edit_translation(
    book_id: str, target_lang: str, req: EditTranslationRequest
) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    lang = sanitize_bcp47(target_lang)
    source_path = ws.translated_doc_path(lang)
    if not source_path.is_file():
        raise HTTPException(status_code=404, detail="Chưa có bản dịch để chỉnh sửa.")
    try:
        document = TranslatedDocument.model_validate(
            json.loads(source_path.read_text(encoding="utf-8"))
        )
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Không đọc được dữ liệu bản dịch.") from exc
    if req.replacements:
        for block in document.blocks:
            if block.id in req.replacements:
                block.text = req.replacements[block.id]
    elif req.find_text:
        match_count = sum(block.text.count(req.find_text) for block in document.blocks)
        match_count += sum(
            cell.count(req.find_text)
            for block in document.blocks
            for row in block.table_rows
            for cell in row
        )
        if not match_count:
            raise HTTPException(status_code=404, detail="Không tìm thấy nội dung cần thay.")
        for block in document.blocks:
            block.text = block.text.replace(req.find_text, req.replace_text)
            block.table_rows = [
                [cell.replace(req.find_text, req.replace_text) for cell in row]
                for row in block.table_rows
            ]
    else:
        raise HTTPException(status_code=422, detail="Chưa có nội dung chỉnh sửa.")

    document.translation_id = uuid.uuid4().hex[:12]
    document.created_at = utc_now_iso()
    document.provider = "manual_edit"
    run_path = ws.translation_run_document_path(document.translation_id)
    atomic_write_json(run_path, document.model_dump())
    try:
        filename = _publish_translation_version(ws, document)
    except Exception as exc:
        run_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Không xuất được EPUB đã sửa: {exc}") from exc
    return {"filename": filename, "translation_id": document.translation_id}


@app.post("/api/books/{book_id}/translations/{translation_id}/resume")
def api_resume_translation(
    book_id: str,
    translation_id: str,
    override: ResumeTranslationRequest | None = Body(default=None),
) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    entry = next(
        (
            run
            for run in _load_translation_runs(ws)
            if run.get("translation_id") == translation_id
        ),
        None,
    )
    if not entry or not isinstance(entry.get("request"), dict):
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt dịch để tiếp tục.")
    saved_request = TranslationRequest.model_validate(entry["request"])
    current_settings = load_settings()
    safe_style = _validate_requested_translation_style(
        saved_request.translation_style, current_settings, fallback_if_missing=True
    )
    resolved_saved = entry.get("resolved_translation_style") or saved_request.resolved_translation_style
    if resolved_saved and get_style_by_id(str(resolved_saved), current_settings) is None:
        resolved_saved = "natural"
    updates: dict[str, Any] = {
        "translation_id": translation_id,
        "force_translate": False,
        "translation_style": safe_style,
        "resolved_translation_style": resolved_saved,
    }
    if override is not None:
        if override.provider and override.provider != saved_request.provider:
            updates["provider"] = override.provider
            updates["translate_model"] = override.translate_model or None
        elif override.translate_model:
            updates["translate_model"] = override.translate_model
    req = saved_request.model_copy(update=updates)
    return _start_translation_job(ws, req)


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
    if req.translation_style is not None:
        meta.translation_style = _validate_requested_translation_style(
            req.translation_style, load_settings()
        )
    if req.translation_notes is not None:
        meta.translation_notes = req.translation_notes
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
            is_partial = summary["capture_state"] in (
                "partial",
                "incomplete",
                "unverified",
            ) or doc.total_pages < summary["page_count"]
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
        page_text_chars = 0
        page_has_sentence_punct = False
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
                page_text_chars += len(txt)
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
                page_text_chars += len(txt) + sum(
                    len(cell) for row in raw_blk.table_rows for cell in row
                )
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
            page_text_chars += len(txt)
            if any(ch in txt for ch in ("。", "！", "？", "、", ".", "!", "?", ",")):
                page_has_sentence_punct = True
            if not checked_first:
                checked_first = True
                if last_prose_idx is not None and should_merge_paragraphs(blocks[last_prose_idx].text, txt, lang):
                    blocks[last_prose_idx].text = join_broken_text(blocks[last_prose_idx].text, txt, lang)
                    if p.name not in blocks[last_prose_idx].source_pages:
                        blocks[last_prose_idx].source_pages.append(p.name)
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
        if last_prose_idx is not None and should_reset_prose_after_page(
            page_text_chars, blocks[last_prose_idx], page_has_sentence_punct
        ):
            last_prose_idx = None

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
            if doc.source_version_id:
                pinned_source = ws.load_source_version(doc.source_version_id)
                if doc.source_fingerprint != document_fingerprint(pinned_source.blocks):
                    return None
            elif not ws.merged_path.is_file():
                return None
            elif doc.source_fingerprint and ws.merged_path.is_file():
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
            is_partial = summary["capture_state"] in (
                "partial",
                "incomplete",
                "unverified",
            )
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
    source_title: str = "",
    preferred_frontmatter_title: str = "",
) -> list[dict[str, Any]]:
    if not blocks:
        return []
    ctx = toc_ctx or {}
    grouped = group_blocks_into_chapters(
        blocks=blocks,
        fallback_title=fallback_title,
        book_title=source_title or fallback_title,
        pub_title=str(ctx.get("pub_title") or ""),
        book_author=book_author or str(ctx.get("pub_author") or ""),
        publisher_toc=ctx.get("publisher_toc") or [],
        source_blocks=ctx.get("source_blocks") if use_source_toc else None,
        preferred_frontmatter_title=preferred_frontmatter_title,
        pub_last_position=ctx.get("pub_last_position"),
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
def api_preview_book(
    book_id: str, mode: str = "auto", translation_id: str = ""
) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    summary = ws.status_summary()
    pages = [p.name for p in ws.list_pages()]

    orig_blocks, orig_pages_done, orig_partial = _load_live_original_blocks(ws)
    src_lang = summary.get("source_lang", "")
    translated_data = {
        lang: _load_live_translated_blocks(ws, lang)
        for lang in LANGUAGE_NAMES
        if src_lang != lang or ws.translated_doc_path(lang).is_file()
    }

    available_modes: list[str] = []
    if pages:
        available_modes.append("images")
    if orig_blocks:
        available_modes.append("original")
    available_modes.extend(
        lang
        for lang, data in translated_data.items()
        if data and data[0]
    )

    chosen = (mode or "auto").lower().strip()
    requested_translation_id = translation_id.strip()
    if chosen == "auto":
        language_priority = ("vi", "en", "ja", *LANGUAGE_NAMES.keys())
        for cand in (*dict.fromkeys(language_priority), "original", "images"):
            if cand in available_modes:
                chosen = cand
                break
        else:
            chosen = "images"

    toc_ctx = load_book_toc_context(ws)
    chapters: list[dict[str, Any]] = []
    display_title = summary["title"]
    translated_title = ""
    is_partial_preview = False
    processed_pages = summary["page_count"]
    active_translation_id = ""
    active_translation_filename = ""

    versioned_doc: TranslatedDocument | None = None
    if requested_translation_id and chosen in LANGUAGE_NAMES:
        candidates = [
            ws.translation_version_document_path(chosen, requested_translation_id),
            ws.translation_run_document_path(requested_translation_id),
            ws.translated_doc_path(chosen),
        ]
        for candidate_path in candidates:
            if not candidate_path.is_file():
                continue
            try:
                loaded = TranslatedDocument.model_validate(
                    json.loads(candidate_path.read_text(encoding="utf-8"))
                )
            except Exception:
                continue
            if (
                loaded.target_language.lower() == chosen.lower()
                and (
                    candidate_path != ws.translated_doc_path(chosen)
                    or loaded.translation_id == requested_translation_id
                )
            ):
                versioned_doc = loaded
                break
        if versioned_doc is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy dữ liệu đọc thử cho phiên bản dịch đã chọn.",
            )
        if chosen not in available_modes:
            available_modes.append(chosen)

    translated = translated_data.get(chosen)
    if versioned_doc is not None:
        if versioned_doc.source_book_title.strip() == summary["title"].strip():
            translated_title = versioned_doc.translated_title.strip()
        if translated_title:
            display_title = translated_title
        chapters = _blocks_to_preview_chapters(
            ws.book_id,
            versioned_doc.blocks,
            display_title,
            summary["author"],
            toc_ctx,
            use_source_toc=True,
            source_title=summary["title"],
            preferred_frontmatter_title=translated_title,
        )
        processed_pages = summary["page_count"]
        is_partial_preview = False
        active_translation_id = versioned_doc.translation_id or requested_translation_id
        for entry in summary["editions"].get(chosen, {}).get("history", []):
            if entry.get("translation_id") == active_translation_id and entry.get("filename"):
                active_translation_filename = str(entry["filename"])
                break
    elif translated and translated[0]:
        translated_path = ws.translated_doc_path(chosen)
        if translated_path.is_file():
            try:
                translated_doc = TranslatedDocument.model_validate(
                    json.loads(translated_path.read_text(encoding="utf-8"))
                )
                if (
                    translated_doc.target_language.lower() == chosen.lower()
                    and translated_doc.source_book_title.strip() == summary["title"].strip()
                ):
                    translated_title = translated_doc.translated_title.strip()
                if translated_doc.target_language.lower() == chosen.lower():
                    active_translation_id = translated_doc.translation_id
            except Exception:
                translated_title = ""
        if translated_title:
            display_title = translated_title
        chapters = _blocks_to_preview_chapters(
            ws.book_id,
            translated[0],
            display_title,
            summary["author"],
            toc_ctx,
            use_source_toc=True,
            source_title=summary["title"],
            preferred_frontmatter_title=translated_title,
        )
        processed_pages = translated[1]
        is_partial_preview = translated[2]
    elif chosen == "original" and orig_blocks:
        chapters = _blocks_to_preview_chapters(
            ws.book_id,
            orig_blocks,
            summary["title"],
            summary["author"],
            toc_ctx,
            use_source_toc=False,
            source_title=summary["title"],
        )
        processed_pages = orig_pages_done
        is_partial_preview = orig_partial
    else:
        chosen = "images"
        is_partial_preview = summary["capture_state"] == "partial"

    if summary["capture_state"] in ("partial", "incomplete", "unverified"):
        is_partial_preview = True
    cover_path = ws.cover_path()
    editions = summary["editions"]
    if chosen == "images":
        can_export_markdown = False
    elif chosen == "original":
        can_export_markdown = bool(orig_blocks) and not orig_partial and (
            summary["capture_state"] == "complete"
            or bool(editions.get("original", {}).get("ready"))
        )
    elif chosen in LANGUAGE_NAMES:
        if versioned_doc is not None:
            can_export_markdown = True
        elif translated and translated[0] and not translated[2]:
            can_export_markdown = ws.translated_doc_path(chosen).is_file()
        else:
            can_export_markdown = False
    else:
        can_export_markdown = False

    return {
        "book_id": ws.book_id,
        "title": display_title,
        "translated_title": translated_title,
        "source_title": summary["title"],
        "author": summary["author"],
        "source_language": src_lang,
        "capture_state": summary["capture_state"],
        "page_count": summary["page_count"],
        "pages": pages,
        "available_modes": available_modes,
        "active_mode": chosen,
        "active_translation_id": active_translation_id,
        "active_translation_filename": active_translation_filename,
        "is_partial_preview": is_partial_preview,
        "can_export_markdown": can_export_markdown,
        "processed_pages": processed_pages,
        "editions": editions,
        "cover_url": f"/api/books/{ws.book_id}/assets/{cover_path.name}" if cover_path else "",
        "chapters": chapters,
    }


@app.get("/api/books/{book_id}/export-markdown")
def api_export_markdown(
    book_id: str,
    mode: str = "original",
    target_lang: str = "vi",
    translation_id: str = "",
    source_version_id: str = "",
):
    ws = _resolve_book(book_id)
    raw_mode = (mode or "original").strip().lower()
    resolved_mode: OutputMode = "original"
    resolved_lang = target_lang
    if raw_mode == "original":
        resolved_mode = "original"
    elif raw_mode == "translated":
        resolved_mode = "translated"
    elif raw_mode in LANGUAGE_NAMES or re.fullmatch(r"[a-z]{2,3}", raw_mode):
        resolved_mode = "translated"
        resolved_lang = raw_mode
    else:
        raise HTTPException(status_code=422, detail="Chế độ xuất Markdown không hợp lệ.")

    try:
        zip_bytes, zip_filename = build_markdown_archive(
            workspace=ws,
            mode=resolved_mode,
            target_lang=resolved_lang,
            translation_id=translation_id.strip(),
            source_version_id=source_version_id.strip(),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_filename}"',
        },
    )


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
    _require_verified_autopilot_capture(ws)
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

            translation_id = uuid.uuid4().hex[:12]
            translated = run_translation_pipeline(
                workspace=ws,
                settings=settings,
                target_lang=req.target_lang,
                provider_override=req.provider,
                model_override=req.translate_model or None,
                translation_id=translation_id,
                force=req.force_translate,
                stop_event=rec.stop_event,
                progress_cb=_tr_cb,
            )
            progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản dịch..."})
            file_name = _publish_translation_version(ws, translated)
            final_epub = ws.exports_dir / file_name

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


@app.post("/api/books/{book_id}/resume-ocr")
def api_resume_autopilot_ocr(book_id: str, req: ProcessExportRequest) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    meta = ws.load_metadata()
    if meta.source_type != "autopilot":
        raise HTTPException(
            status_code=409,
            detail="Chỉ hỗ trợ tiếp tục OCR cho sách Kindle Autopilot.",
        )
    if not meta.capture_complete:
        raise HTTPException(
            status_code=409,
            detail="Sách chưa lấy tới cuối. Hãy lấy nốt các trang trước khi tiếp tục OCR.",
        )
    if not ws.list_pages():
        raise HTTPException(status_code=400, detail="Không tìm thấy ảnh trang sách để OCR.")

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        settings = load_settings()
        run_ocr_pipeline(
            workspace=ws,
            settings=settings,
            provider_override=req.provider,
            model_override=req.ocr_model or None,
            force=False,
            stop_event=rec.stop_event,
            progress_cb=progress_cb,
        )

        coverage = validate_capture_files(
            ws.merged_path, ws.cache_dir / "publisher_meta.json"
        )
        if coverage.get("status") == "incomplete":
            meta = ws.load_metadata()
            meta.capture_start_verified = False
            ws.save_metadata(meta)
            missing = ", ".join(coverage.get("missing_sections", []))
            raise RuntimeError(
                "OCR đã xong nhưng mục lục phát hiện thiếu chương: "
                f"{missing}. Hãy lấy lại từ Trang bìa."
            )
        if coverage.get("status") == "verified":
            meta = ws.load_metadata()
            meta.capture_start_verified = True
            meta.started_from_beginning = True
            ws.save_metadata(meta)
        elif not ws.load_metadata().capture_start_verified:
            return {
                "capture_unverified": True,
                "message": (
                    "OCR đã xong nhưng chưa xác minh được sách bắt đầu từ Trang bìa. "
                    "Hãy kiểm tra mục lục Kindle rồi lấy lại từ Trang bìa."
                ),
            }

        progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản gốc..."})
        original_epub = build_epub_file(workspace=ws, mode="original")
        return {
            "output_epub": original_epub.name,
            "message": f"Đã tiếp tục OCR và xuất thành công {original_epub.name}.",
        }

    try:
        job = job_manager.start_job(
            ws.book_id,
            "ocr_resume",
            _runner,
            request={"provider": req.provider, "ocr_model": req.ocr_model},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/books/{book_id}/force-create-epub")
def api_force_create_epub(
    book_id: str, req: ForceCreateEpubRequest
) -> dict[str, Any]:
    ws = _resolve_book(book_id)
    if not req.confirm_incomplete:
        raise HTTPException(status_code=422, detail="Cần xác nhận tạo EPUB khi mục lục còn cảnh báo.")
    meta = ws.load_metadata()
    summary = ws.status_summary()
    if meta.source_type != "autopilot" or not meta.capture_complete:
        raise HTTPException(status_code=409, detail="Chỉ có thể bỏ qua cảnh báo mục lục sau khi đã lấy tới cuối sách.")
    if summary.get("capture_state") != "incomplete":
        raise HTTPException(status_code=409, detail="Sách hiện không ở trạng thái thiếu chương.")
    if int(summary.get("ocr_done_count", 0)) < int(summary.get("page_count", 0)):
        raise HTTPException(status_code=409, detail="OCR chưa hoàn tất cho tất cả các trang.")

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        progress_cb({"phase": "building", "message": "Đang tạo EPUB từ các trang đã OCR..."})
        meta = ws.load_metadata()
        lang = sanitize_bcp47(ws.detect_source_language() or "ja")
        edition_name = (
            f"{slugify(meta.title, fallback=ws.book_id)}_original-{lang}"
            f"-confirmed-{uuid.uuid4().hex[:8]}.epub"
        )
        epub_path = build_epub_file(
            workspace=ws,
            mode="original",
            output_path=ws.exports_dir / edition_name,
        )
        manifest_path = epub_path.with_suffix(".json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["capture_warning_accepted"] = True
        manifest["unmatched_toc_sections"] = summary.get("capture_missing_sections", [])
        atomic_write_json(manifest_path, manifest)
        return {
            "output_epub": epub_path.name,
            "message": "Đã tạo EPUB theo xác nhận của bạn. Mục lục vẫn còn chương chưa đối chiếu được.",
        }

    try:
        job = job_manager.start_job(ws.book_id, "force_create_epub", _runner)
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
            if isinstance(library_data, dict) and isinstance(library_data.get("books"), list):
                library_data["books"] = [
                    apply_library_book_flags(b) if isinstance(b, dict) else b
                    for b in library_data["books"]
                ]
        except Exception:
            pass
    auth_job = job_manager.get_latest_for_book(AMAZON_AUTH_JOB_KEY)
    library_job = job_manager.get_latest_for_book("__amazon_library__")
    return {
        "has_profile": has_profile,
        "library": library_data,
        "auth_job": (
            {**auth_job.to_dict(), "stop_requested": auth_job.stop_event.is_set()}
            if auth_job else None
        ),
        "library_job": library_job.to_dict() if library_job else None,
        "browser_session": get_browser_session_status(),
        "today_captured_books": get_today_capture_stats(),
        "batch_queue": batch_queue.get_state(),
    }


@app.post("/api/amazon/login")
def api_amazon_login(req: AmazonDomainRequest) -> dict[str, Any]:
    domain = req.domain.strip() or "read.amazon.co.jp"

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        res = open_amazon_login(
            domain=domain,
            stop_event=rec.stop_event,
            progress_cb=progress_cb,
            job_id=rec.job_id,
        )
        if res.get("stopped"):
            message = (
                "Đã dừng đăng nhập Amazon."
                if rec.stop_event.is_set()
                else "Đã đóng cửa sổ đăng nhập Amazon."
            )
            return {"stopped": True, "message": message}
        if res.get("library_synced"):
            return {
                "library_synced": True,
                "library_count": int(res.get("library_count") or 0),
                "message": (
                    f"Đã đăng nhập Amazon ({domain}) và đồng bộ "
                    f"{int(res.get('library_count') or 0)} sách."
                ),
            }
        return {
            "message": f"Đã lưu phiên đăng nhập Amazon ({domain}).",
        }

    try:
        job = job_manager.start_job(
            AMAZON_AUTH_JOB_KEY,
            "amazon_login",
            _runner,
            request={"domain": domain},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail="Đang có một phiên đăng nhập Amazon.") from exc
    return job.to_dict()


@app.post("/api/amazon/login/stop")
def api_amazon_login_stop() -> dict[str, bool]:
    return {"stopped": job_manager.stop_book_job(AMAZON_AUTH_JOB_KEY)}


def _require_amazon_login_idle() -> None:
    if job_manager.get_active_for_book(AMAZON_AUTH_JOB_KEY):
        raise HTTPException(
            status_code=409,
            detail="Đang chờ đăng nhập Amazon. Hãy hoàn tất hoặc bấm Dừng đăng nhập.",
        )


@app.post("/api/amazon/library")
def api_amazon_library(req: AmazonDomainRequest) -> dict[str, Any]:
    _require_amazon_login_idle()
    domain = req.domain.strip() or "read.amazon.co.jp"

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        books = sync_kindle_library(
            domain=domain,
            headless=req.headless,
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
            request={"domain": domain, "headless": req.headless},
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


def _prepare_autopilot_workspace(
    *,
    asin: str,
    domain: str,
    direction: str,
    req_dict: dict[str, Any],
    seed_title: str = "",
    seed_author: str = "",
) -> tuple[BookWorkspace, dict[str, Any], str, str]:
    book_id = f"asin-{asin.lower()}"
    default_dir: DirectionType = "left" if "amazon.co.jp" in domain.lower() else "right"
    if direction in ("left", "right"):
        default_dir = direction  # type: ignore[assignment]

    ws = get_or_create_book(
        title=seed_title.strip() or book_id,
        author=seed_author.strip() or "Unknown",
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
    if seed_title.strip() and _should_replace_placeholder_title(meta.title, asin):
        meta.title = seed_title.strip()
    if seed_author.strip() and meta.author in ("", "Unknown", "Kindle"):
        meta.author = seed_author.strip()
    if req_dict.get("mode") == "translated":
        meta.translation_style = str(req_dict.get("translation_style") or "auto")
        meta.translation_notes = str(req_dict.get("translation_notes") or "")
    meta.last_autopilot_request = dict(req_dict)
    ws.save_metadata(meta)
    return ws, previous_request, previous_asin, previous_domain


def _run_capture_stage(
    ws: BookWorkspace,
    asin: str,
    domain: str,
    req_dict: dict[str, Any],
    rec: JobRecord,
    progress_cb,
) -> dict[str, Any]:
    settings = load_settings()
    stream_in_tok = 0
    stream_out_tok = 0
    streamer: BackgroundPageOCRStreamer | None = None
    capture_only = bool(req_dict.get("capture_only"))

    if not capture_only:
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
            provider_override=req_dict.get("provider"),
            stop_event=rec.stop_event,
            on_progress=_on_stream_ocr,
        )

    try:
        cap_res = run_web_autopilot_capture(
            workspace=ws,
            asin=asin,
            domain=domain,
            direction=req_dict.get("direction", "auto"),
            max_pages=int(req_dict.get("max_pages") or 1000),
            same_limit=3,
            delay=float(req_dict.get("delay") or 0.8),
            speed_profile=str(req_dict.get("speed_profile") or "safe"),
            headless=bool(req_dict.get("headless", True)),
            resume=bool(req_dict.get("resume", False)),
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
        return {
            "stopped": True,
            "reached_end": False,
            "stream_in_tok": stream_in_tok,
            "stream_out_tok": stream_out_tok,
            "message": "Đã dừng trong lúc lấy trang sách.",
        }

    if not cap_res.get("reached_end"):
        return {
            "stopped": False,
            "reached_end": False,
            "capture_incomplete": True,
            "total_pages": cap_res.get("total_pages", 0),
            "stream_in_tok": stream_in_tok,
            "stream_out_tok": stream_out_tok,
            "message": (
                f"Mới lấy được {cap_res.get('total_pages', 0)} trang; Kindle chưa xác nhận đã tới cuối sách. "
                "Chưa tạo EPUB hoàn chỉnh."
            ),
        }

    if capture_only:
        ws.cleanup_capture_state_backup()
        return {
            "stopped": False,
            "reached_end": True,
            "total_pages": cap_res.get("total_pages", 0),
            "stream_in_tok": stream_in_tok,
            "stream_out_tok": stream_out_tok,
            "message": (
                f"Đã lấy {cap_res.get('total_pages', 0)} trang từ Trang bìa đến cuối sách. "
                "Bạn có thể chạy OCR để xác minh nội dung trước khi tạo EPUB."
            ),
        }

    latest_meta = ws.load_metadata()
    return {
        "stopped": False,
        "reached_end": True,
        "total_pages": cap_res.get("total_pages", 0),
        "stream_in_tok": stream_in_tok,
        "stream_out_tok": stream_out_tok,
        "title": latest_meta.title,
        "author": latest_meta.author,
        "message": f"Đã lấy xong {cap_res.get('total_pages', 0)} trang sách.",
    }


def _run_process_stage(
    ws: BookWorkspace,
    req_dict: dict[str, Any],
    rec: JobRecord,
    progress_cb,
    *,
    action: str = "capture_and_process",
    stream_in_tok: int = 0,
    stream_out_tok: int = 0,
) -> dict[str, Any]:
    settings = load_settings()
    mode = str(req_dict.get("mode") or "original")
    provider = req_dict.get("provider")
    target_lang = str(req_dict.get("target_lang") or "vi")
    translate_model = req_dict.get("translate_model") or None
    translation_style = str(req_dict.get("translation_style") or "auto")
    resolved_translation_style = req_dict.get("resolved_translation_style")
    translation_notes = str(req_dict.get("translation_notes") or "")
    translation_preview_first = bool(req_dict.get("translation_preview_first"))
    resume_flag = bool(req_dict.get("resume"))
    max_pages = int(req_dict.get("max_pages") or 1000)

    total_in = stream_in_tok
    total_out = stream_out_tok

    if action == "translate_only":
        orig_info = (ws.status_summary().get("editions") or {}).get("original") or {}
        orig_name = str(orig_info.get("filename") or "")
    else:
        def _ocr_cb(ev: dict[str, Any]) -> None:
            nonlocal total_in, total_out
            if "input_tokens" in ev:
                total_in = stream_in_tok + int(ev["input_tokens"])
            if "output_tokens" in ev:
                total_out = stream_out_tok + int(ev["output_tokens"])
            progress_cb({**ev, "input_tokens": total_in, "output_tokens": total_out})

        try:
            run_ocr_pipeline(
                workspace=ws,
                settings=settings,
                provider_override=provider,
                limit_pages=None if resume_flag else max_pages,
                stop_event=rec.stop_event,
                progress_cb=_ocr_cb,
            )
        except Exception:
            ws.cleanup_capture_state_backup()
            raise

        coverage = validate_capture_files(
            ws.merged_path, ws.cache_dir / "publisher_meta.json"
        )
        if coverage.get("status") == "incomplete":
            meta = ws.load_metadata()
            meta.capture_start_verified = False
            ws.save_metadata(meta)
            ws.cleanup_capture_state_backup()
            missing = ", ".join(coverage.get("missing_sections", []))
            return {
                "capture_incomplete": True,
                "missing_sections": coverage.get("missing_sections", []),
                "message": (
                    "Đã tới cuối sách nhưng OCR không tìm thấy các chương đầu theo mục lục: "
                    f"{missing}. Chưa tạo EPUB; hãy lấy lại từ Trang bìa."
                ),
            }
        if coverage.get("status") == "verified":
            meta = ws.load_metadata()
            meta.capture_start_verified = True
            meta.started_from_beginning = True
            ws.save_metadata(meta)
        elif not ws.load_metadata().capture_start_verified:
            ws.cleanup_capture_state_backup()
            return {
                "capture_unverified": True,
                "message": (
                    "Đã tới cuối sách nhưng không đủ dữ liệu để xác minh các chương đầu. "
                    "Chưa tạo EPUB; hãy kiểm tra mục lục Kindle rồi lấy lại từ Trang bìa."
                ),
            }
        ws.cleanup_capture_state_backup()

        progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản gốc..."})
        orig_epub = build_epub_file(
            workspace=ws,
            mode="original",
        )
        orig_name = orig_epub.name

    final_epub_name = orig_name
    ocr_in_snapshot = total_in
    ocr_out_snapshot = total_out

    if mode == "translated":
        src_lang = sanitize_bcp47(ws.detect_source_language() or "ja")
        dst_lang = sanitize_bcp47(target_lang)
        if src_lang == dst_lang:
            lang_label = VI_LANG_LABELS.get(src_lang, LANGUAGE_NAMES.get(src_lang, src_lang))
            return {
                "output_epub": orig_name,
                "skipped_same_language": True,
                "message": f"Ngôn ngữ gốc của sách đã là {lang_label} — đã giữ nguyên Bản gốc ({orig_name}), không cần dịch lại!",
            }

        def _tr_cb(ev: dict[str, Any]) -> None:
            in_t = ocr_in_snapshot + int(ev.get("input_tokens", 0))
            out_t = ocr_out_snapshot + int(ev.get("output_tokens", 0))
            progress_cb({**ev, "input_tokens": in_t, "output_tokens": out_t})

        translation_id = str(req_dict.get("translation_id") or "") or uuid.uuid4().hex[:12]
        translation_request = TranslationRequest(
            target_lang=target_lang,
            provider=provider,
            translate_model=translate_model,
            translation_style=translation_style,
            resolved_translation_style=resolved_translation_style,
            translation_notes=translation_notes,
            translation_id=translation_id,
        )
        _save_translation_run(
            ws,
            {
                "translation_id": translation_id,
                "target_lang": dst_lang,
                "status": "running",
                "request": translation_request.model_dump(),
                "created_at": utc_now_iso(),
                "updated_at": utc_now_iso(),
            },
        )
        try:
            if translation_preview_first:
                sample = run_translation_preview(
                    workspace=ws,
                    settings=settings,
                    target_lang=target_lang,
                    provider_override=provider,
                    model_override=translate_model,
                    translation_style=translation_style,
                    book_notes=translation_notes,
                )
                _save_translation_run(
                    ws,
                    {
                        "translation_id": translation_id,
                        "target_lang": dst_lang,
                        "status": "preview_ready",
                        "request": translation_request.model_dump(),
                        "provider": sample["provider"],
                        "model": sample["model"],
                        "resolved_translation_style": sample["resolved_translation_style"],
                        "updated_at": utc_now_iso(),
                    },
                )
                return {
                    "output_epub": orig_name,
                    "translation_id": translation_id,
                    "translation_preview": sample,
                    "message": "Bản gốc đã xong. Hãy xem bản dịch thử trước khi dịch cả sách.",
                }

            translated = run_translation_pipeline(
                workspace=ws,
                settings=settings,
                target_lang=target_lang,
                provider_override=provider,
                model_override=translate_model,
                translation_style=translation_style,
                resolved_translation_style=resolved_translation_style,
                translation_id=translation_id,
                stop_event=rec.stop_event,
                progress_cb=_tr_cb,
                book_notes=translation_notes,
            )
            progress_cb({"phase": "building", "message": "Đang đóng gói file .EPUB bản dịch..."})
            file_name = _publish_translation_version(ws, translated)
            _save_translation_run(
                ws,
                {
                    "translation_id": translation_id,
                    "target_lang": dst_lang,
                    "status": "completed",
                    "request": translation_request.model_dump(),
                    "provider": translated.provider,
                    "model": translated.model,
                    "resolved_translation_style": translated.resolved_translation_style,
                    "filename": file_name,
                    "updated_at": utc_now_iso(),
                },
            )
            final_epub_name = file_name
        except Exception:
            _save_translation_run(
                ws,
                {
                    "translation_id": translation_id,
                    "target_lang": dst_lang,
                    "status": "stopped" if rec.stop_event.is_set() else "failed",
                    "request": translation_request.model_dump(),
                    "updated_at": utc_now_iso(),
                },
            )
            raise

    return {
        "output_epub": final_epub_name,
        "message": f"⚡ Hoàn tất! Đã xuất {final_epub_name}",
    }


def _run_book_job_sync(
    book_id: str,
    job_type: str,
    request_payload: dict[str, Any],
    stop_event: threading.Event,
    fn: Callable[[JobRecord, Callable[[dict[str, Any]], None]], dict[str, Any]],
) -> dict[str, Any]:
    done_event = threading.Event()
    result_box: dict[str, Any] = {}
    exc_box: list[BaseException] = []

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        try:
            res = fn(rec, progress_cb)
            result_box["res"] = res
            return res
        except BaseException as exc:
            exc_box.append(exc)
            raise
        finally:
            done_event.set()

    job = job_manager.start_job(book_id, job_type, _runner, request=request_payload)
    while not done_event.wait(0.1):
        if stop_event.is_set() and not job.stop_event.is_set():
            job_manager.stop_book_job(book_id)

    if exc_box:
        raise exc_box[0]
    return result_box.get("res") or {}


def _batch_capture_runner(
    item: dict[str, Any], stop_event: threading.Event
) -> dict[str, Any]:
    req_dict = dict(item.get("request") or {})
    asin = str(item.get("asin") or "").strip().upper()
    domain = str(item.get("domain") or req_dict.get("domain") or "read.amazon.co.jp")
    ws, _, _, _ = _prepare_autopilot_workspace(
        asin=asin,
        domain=domain,
        direction=str(req_dict.get("direction") or "auto"),
        req_dict=req_dict,
        seed_title=str(item.get("title") or ""),
        seed_author=str(item.get("author") or ""),
    )

    def _stage(rec: JobRecord, progress_cb) -> dict[str, Any]:
        return _run_capture_stage(ws, asin, domain, req_dict, rec, progress_cb)

    return _run_book_job_sync(
        ws.book_id, "autopilot", req_dict, stop_event, _stage
    )


def _batch_process_runner(
    item: dict[str, Any], stop_event: threading.Event
) -> dict[str, Any]:
    req_dict = dict(item.get("request") or {})
    asin = str(item.get("asin") or "").strip().upper()
    domain = str(item.get("domain") or req_dict.get("domain") or "read.amazon.co.jp")
    action = str(item.get("action") or "capture_and_process")
    ws, _, _, _ = _prepare_autopilot_workspace(
        asin=asin,
        domain=domain,
        direction=str(req_dict.get("direction") or "auto"),
        req_dict=req_dict,
        seed_title=str(item.get("title") or ""),
        seed_author=str(item.get("author") or ""),
    )

    def _stage(rec: JobRecord, progress_cb) -> dict[str, Any]:
        return _run_process_stage(
            ws,
            req_dict,
            rec,
            progress_cb,
            action=action,
        )

    return _run_book_job_sync(
        ws.book_id,
        "translate" if action == "translate_only" else "process_export",
        req_dict,
        stop_event,
        _stage,
    )


batch_queue.configure(
    capture_runner=_batch_capture_runner,
    process_runner=_batch_process_runner,
    today_stats_fn=lambda: get_today_capture_stats(),
    stop_active_book_fn=lambda book_id: job_manager.stop_book_job(book_id),
    books_dir_fn=lambda: BOOKS_DIR,
)


@app.get("/api/batch-queue")
def api_get_batch_queue() -> dict[str, Any]:
    return batch_queue.get_state()


@app.post("/api/batch-queue/enqueue")
def api_enqueue_batch_queue(req: BatchQueueEnqueueRequest) -> dict[str, Any]:
    _require_amazon_login_idle()
    if not req.books:
        raise HTTPException(status_code=400, detail="Hãy chọn ít nhất 1 cuốn sách.")
    if req.mode == "translated":
        validated_style = _validate_requested_translation_style(
            req.translation_style, load_settings()
        )
        if validated_style != req.translation_style:
            req = req.model_copy(update={"translation_style": validated_style})

    books_payload: list[dict[str, Any]] = []
    for entry in req.books:
        try:
            domain, asin = parse_kindle_target(entry.asin, entry.domain or req.domain)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        books_payload.append(
            {
                "asin": asin,
                "title": entry.title,
                "author": entry.author,
                "cover_url": entry.cover_url,
                "domain": domain,
            }
        )

    shared_req = req.model_dump(exclude={"books"})
    return batch_queue.enqueue(books_payload, shared_req)


@app.post("/api/batch-queue/resume")
def api_resume_batch_queue(req: BatchQueueResumeRequest) -> dict[str, Any]:
    _require_amazon_login_idle()
    return batch_queue.resume(override_daily_quota=req.override_daily_quota)


@app.post("/api/batch-queue/stop")
def api_stop_batch_queue(req: BatchQueueStopRequest) -> dict[str, Any]:
    return batch_queue.stop(cancel_remaining=req.cancel_remaining)


@app.delete("/api/batch-queue/items/{item_id}")
def api_remove_batch_queue_item(item_id: str) -> dict[str, Any]:
    try:
        return batch_queue.remove_item(item_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/batch-queue/clear-finished")
def api_clear_finished_batch_queue() -> dict[str, Any]:
    return batch_queue.clear_finished()


@app.post("/api/autopilot/run")
def api_autopilot_run(req: AutopilotRunRequest) -> dict[str, Any]:
    _require_amazon_login_idle()
    try:
        domain, asin = parse_kindle_target(req.kindle_input, req.domain)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.mode == "translated":
        validated_style = _validate_requested_translation_style(
            req.translation_style, load_settings()
        )
        if validated_style != req.translation_style:
            req = req.model_copy(update={"translation_style": validated_style})

    req_dict = req.model_dump()
    ws, previous_request, previous_asin, previous_domain = _prepare_autopilot_workspace(
        asin=asin,
        domain=domain,
        direction=req.direction,
        req_dict=req_dict,
    )

    def _runner(rec: JobRecord, progress_cb) -> dict[str, Any]:
        cap_res = _run_capture_stage(ws, asin, domain, req_dict, rec, progress_cb)
        if cap_res.get("stopped") or not cap_res.get("reached_end") or req.capture_only:
            return cap_res
        return _run_process_stage(
            ws,
            req_dict,
            rec,
            progress_cb,
            action="capture_and_process",
            stream_in_tok=int(cap_res.get("stream_in_tok") or 0),
            stream_out_tok=int(cap_res.get("stream_out_tok") or 0),
        )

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


class NoCacheStaticFiles(StaticFiles):
    """Serve static frontend assets without stale browser/WKWebView caching."""

    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        normalized = (path or "").strip().lower()
        if (
            normalized in ("", ".")
            or normalized.endswith((".html", ".js", ".css"))
        ):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response


STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/", NoCacheStaticFiles(directory=str(STATIC_DIR), html=True), name="static")
