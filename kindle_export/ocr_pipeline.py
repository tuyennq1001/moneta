from __future__ import annotations

import json
import queue
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from .ai_providers import AIError, AIRefusalError, build_ai_adapter
from .config import AppSettings
from .models import (
    CachedPageOCR,
    DocumentBlock,
    MergedDocument,
    OCRBlock,
    utc_now_iso,
)
from .storage import (
    BookWorkspace,
    analyze_page_image,
    atomic_write_bytes,
    atomic_write_json,
    document_fingerprint,
)

ProgressCallback = Callable[[dict[str, Any]], None]

OCR_PROMPT = """You are a high-precision book OCR and layout extraction engine.
Extract the book page content from this Kindle screenshot into strict JSON.

CRITICAL RULES:
1. IGNORE ALL UI CHROME & RUNNING HEADERS/FOOTERS:
   - Ignore top Kindle toolbar/logo, running book title headers, search/Aa/bookmark icons, macOS menu bar.
   - Ignore translucent mouse hover circles/arrows (◀ / ▶) on the page.
   - Ignore page numbers, bottom reading progress ("Location", "%", "Page X of Y"), and Kindle "Before you go / Rate this book" dialogs.
2. READING ORDER:
   - If Japanese vertical text (tategaki): read columns strictly FROM RIGHT TO LEFT, and within each column FROM TOP TO BOTTOM.
   - If horizontal text: read FROM TOP TO BOTTOM, LEFT TO RIGHT.
   - If two-page spread: read the entire first page (right page for vertical Japanese; left page for horizontal books) completely before the second page.
3. FURIGANA / RUBY REMOVAL (Japanese):
   - Strip ALL small furigana/ruby pronunciation characters printed alongside kanji. Output ONLY the base kanji + normal kana text (e.g., output "葬り", NEVER "葬ほうむり" or "葬り(ほうむ)").
4. PARAGRAPH & HEADING STRUCTURE:
   - Join wrapped lines belonging to the same paragraph into one continuous string WITHOUT line breaks.
   - Remove leading full-width indentation spaces (　) at the start of paragraphs.
   - Emit `type: "heading"` (`level`: 1 for major chapter/part titles only, 2 for section titles, 3 for subheadings) at the exact reading position where they appear.
   - Do NOT emit `level: 1` for standalone section numbers inside a chapter (like "1", "2", "7"), repeated book titles, author names, or entries inside a printed Table of Contents page. Use `level: 2` for numbered section dividers, or `type: "paragraph"` for TOC listings and title-page metadata.
   - Emit `type: "paragraph"` (`level`: 0, `table_rows`: [], `bbox`: []) for normal prose or dialogue paragraphs.
5. TABLES & ILLUSTRATIONS:
   - For data tables: emit `type: "table"`, `table_rows`: 2D array of cell strings, `text`: optional table title/caption, `bbox`: [].
   - For genuine book illustrations, diagrams, charts, or maps (NEVER UI buttons or hover icons): emit `type: "illustration"`, `bbox`: [ymin, xmin, ymax, xmax] normalized to 0..1000 tightly bounding ONLY the illustration artwork, `text`: caption if any (else ""), `table_rows`: [].
   - Set `is_cover: true` ONLY if the entire page is the front cover of the book.
6. VERBATIM ACCURACY:
   - Never summarize, censor, paraphrase, or skip sentences.
   - If the page has no book content (blank separator or Kindle rating dialog), return `blocks: []` and `is_cover: false`.
"""

TERMINAL_PUNCTUATION = set(
    "。！？…‥」』）】〕〉》］.!?”’\"':;：；―—"
)
LIST_PREFIX_RE = re.compile(r"^(?:[・•●○▪▫\-*※]|(?:\d+|[①-⑳]|[一二三四五六七八九十]+)[\.．、\)）])")
COLOPHON_CREDIT_LINE_RE = re.compile(
    r"^(?:底本装丁|底本装画|装丁|装画|カバーイラスト|カバーデザイン|デザイン|編集|発行所?|印刷所?|著者|訳者|監修|原作|イラスト|写真|奥付)"
    r"(?:[\s\u3000:：].*)?$"
)
CJK_LANGS = {"ja", "zh", "zh-cn", "zh-tw", "ko"}


def is_cjk_lang(lang: str) -> bool:
    base = (lang or "").lower().split("-")[0]
    return base in {"ja", "zh"}


def should_reset_prose_after_page(
    page_text_chars: int,
    last_block: DocumentBlock | None,
    page_has_sentence_punct: bool = False,
) -> bool:
    """Do not merge across a sparse standalone page (title, credits, epigraph)."""
    if last_block is None or last_block.type != "paragraph":
        return False
    if page_has_sentence_punct:
        return False
    return (
        0 < page_text_chars < 60
        and len(last_block.source_pages) == 1
        and len(last_block.text.strip()) <= 30
    )


def should_merge_paragraphs(prev_text: str, next_text: str, lang: str) -> bool:
    p = (prev_text or "").rstrip(" \t\r\n\u3000")
    n = (next_text or "").lstrip(" \t\r\n\u3000")
    if not p or not n:
        return False

    # Do not merge if next paragraph is clearly a bullet/numbered list item
    if LIST_PREFIX_RE.match(n):
        return False

    # Do not merge ultra-short standalone labels (like "目次", "凡例", author sign-off)
    if len(p) <= 3 and not p.endswith(("、", ",")):
        return False

    # Do not merge short credit/colophon lines (e.g. "底本装画　loundraw") into body text
    if len(p) <= 40 and COLOPHON_CREDIT_LINE_RE.match(p):
        return False

    last_ch = p[-1]
    if last_ch in TERMINAL_PUNCTUATION:
        return False

    return True


def join_broken_text(prev_text: str, next_text: str, lang: str) -> str:
    p = prev_text.rstrip(" \t\r\n\u3000")
    n = next_text.lstrip(" \t\r\n\u3000")
    if not p:
        return n
    if not n:
        return p

    if is_cjk_lang(lang):
        # In Japanese/Chinese, join directly unless both boundary chars are ASCII word chars
        if p[-1].isascii() and p[-1].isalnum() and n[0].isascii() and n[0].isalnum():
            return f"{p} {n}"
        return f"{p}{n}"

    # Hyphenated word break at end of line/page in Western languages
    if p.endswith("-") and len(p) > 1 and p[-2].isalpha() and n[0].islower():
        return f"{p[:-1]}{n}"
    return f"{p} {n}"


def _crop_and_save_cover(page_path: Path, out_path: Path) -> bool:
    try:
        with Image.open(page_path) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            # Trim top 8% & bottom 6% if landscape screenshot containing Kindle bar
            if w > h * 1.1:
                rgb = rgb.crop((int(w * 0.15), int(h * 0.08), int(w * 0.85), int(h * 0.94)))
            if max(rgb.size) > 1600:
                rgb.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=88)
            atomic_write_bytes(out_path, buf.getvalue())
            return True
    except Exception:
        return False


def _crop_and_save_illustration(
    page_path: Path, bbox: list[int], out_path: Path
) -> bool:
    try:
        with Image.open(page_path) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            if len(bbox) == 4:
                ymin, xmin, ymax, xmax = bbox
                ymin = max(0, min(1000, int(ymin)))
                xmin = max(0, min(1000, int(xmin)))
                ymax = max(0, min(1000, int(ymax)))
                xmax = max(0, min(1000, int(xmax)))
                if ymax - ymin >= 40 and xmax - xmin >= 40:
                    crop_box = (
                        int(w * xmin / 1000.0),
                        int(h * ymin / 1000.0),
                        int(w * xmax / 1000.0),
                        int(h * ymax / 1000.0),
                    )
                    rgb = rgb.crop(crop_box)
                else:
                    return False
            else:
                # Fallback: central page content area
                rgb = rgb.crop((int(w * 0.1), int(h * 0.1), int(w * 0.9), int(h * 0.9)))

            if max(rgb.size) > 1400:
                rgb.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=86)
            atomic_write_bytes(out_path, buf.getvalue())
            return True
    except Exception:
        return False


def load_valid_cached_ocr(cache_path: Path) -> CachedPageOCR | None:
    if not cache_path.exists():
        return None
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return CachedPageOCR.model_validate(raw)
    except Exception:
        return None


def _resolve_ocr_model_name(
    settings: AppSettings, provider_name: str, model_override: str | None = None
) -> str:
    if model_override is not None:
        return model_override
    if provider_name == "gemini_sub":
        return settings.gemini_sub_model
    if provider_name == "chatgpt_sub":
        return settings.chatgpt_sub_model
    if provider_name == "gemini":
        return settings.gemini_ocr_model
    return settings.openai_ocr_model


def _reuse_cached_or_md5_ocr(workspace: BookWorkspace, page_path: Path) -> bool:
    cpath = workspace.ocr_cache_path(page_path)
    if load_valid_cached_ocr(cpath) is not None:
        return True
    md5_dir = workspace.cache_dir / "ocr_md5"
    if not md5_dir.is_dir():
        return False
    try:
        md5 = analyze_page_image(page_path)["md5"]
        mcached = load_valid_cached_ocr(md5_dir / f"{md5}.json")
        if mcached is not None:
            mcached.page_name = page_path.name
            atomic_write_json(cpath, mcached.model_dump())
            return True
    except Exception:
        pass
    return False


def _ocr_single_page_and_save(
    workspace: BookWorkspace,
    page_path: Path,
    adapter: Any,
    provider_name: str,
    model_name: str,
) -> CachedPageOCR:
    payload, in_tok, out_tok = adapter.ocr_page(page_path, OCR_PROMPT, model=model_name)
    cached = CachedPageOCR(
        page_name=page_path.name,
        is_cover=payload.is_cover,
        detected_language=payload.detected_language or "ja",
        blocks=payload.blocks,
        provider=provider_name,
        model=model_name,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )
    atomic_write_json(workspace.ocr_cache_path(page_path), cached.model_dump())
    try:
        md5 = analyze_page_image(page_path)["md5"]
        md5_dir = workspace.cache_dir / "ocr_md5"
        md5_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(md5_dir / f"{md5}.json", cached.model_dump())
    except Exception:
        pass
    return cached


class BackgroundPageOCRStreamer:
    """Gentle 1-worker background OCR streamer running concurrently during slow page capture."""

    def __init__(
        self,
        workspace: BookWorkspace,
        settings: AppSettings,
        provider_override: str | None = None,
        model_override: str | None = None,
        stop_event: threading.Event | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        self.workspace = workspace
        self.settings = settings
        self.provider_override = provider_override
        self.model_override = model_override
        self.stop_event = stop_event
        self.on_progress = on_progress

        self._queue: queue.Queue[Path | None] = queue.Queue()
        self._closed = False
        self._disabled = False
        self._lock = threading.Lock()
        self.done_count = 0
        self.input_tokens = 0
        self.output_tokens = 0

        self._adapter: Any = None
        self._provider_name = ""
        self._model_name = ""

        self._thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._thread.start()

    def _ensure_adapter(self) -> bool:
        if self._disabled:
            return False
        if self._adapter is not None:
            return True
        try:
            self._adapter, self._provider_name = build_ai_adapter(
                self.settings, self.provider_override
            )
            self._model_name = _resolve_ocr_model_name(
                self.settings, self._provider_name, self.model_override
            )
            return True
        except AIError:
            self._disabled = True
            return False
        except Exception:
            self._disabled = True
            return False

    def enqueue(self, page_path: Path) -> None:
        with self._lock:
            if self._closed or self._disabled:
                return
            self._queue.put(page_path)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            if self.stop_event and self.stop_event.is_set():
                break
            if self._disabled:
                continue
            try:
                if _reuse_cached_or_md5_ocr(self.workspace, item):
                    with self._lock:
                        self.done_count += 1
                    continue
                if not self._ensure_adapter():
                    continue
                cached = _ocr_single_page_and_save(
                    self.workspace,
                    item,
                    self._adapter,
                    self._provider_name,
                    self._model_name,
                )
                with self._lock:
                    self.done_count += 1
                    self.input_tokens += cached.input_tokens
                    self.output_tokens += cached.output_tokens
                    snap = {
                        "streamed_ocr_done": self.done_count,
                        "input_tokens": self.input_tokens,
                        "output_tokens": self.output_tokens,
                        "page_name": item.name,
                    }
                if self.on_progress:
                    self.on_progress(snap)
            except Exception:
                # Any failed page stays uncached and will be retried in post-capture run_ocr_pipeline
                continue

    def drain_and_join_current(self, timeout: float = 90.0) -> dict[str, int]:
        with self._lock:
            self._closed = True
        while True:
            try:
                pending = self._queue.get_nowait()
                if pending is None:
                    break
            except queue.Empty:
                break
        self._queue.put(None)
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)
        with self._lock:
            return {
                "done": self.done_count,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
            }


def _format_ocr_failure_summary(
    failed_pages: list[tuple[str, str]], aborted_early: bool = False
) -> str:
    """Group identical OCR errors so systemic failures don't flood the UI with 100+ duplicate lines."""
    grouped: dict[str, list[str]] = {}
    for name, err in sorted(failed_pages):
        clean_err = " ".join((err or "").split())
        grouped.setdefault(clean_err, []).append(name)

    parts: list[str] = []
    for err_msg, names in list(grouped.items())[:3]:
        if len(names) <= 3:
            page_label = ", ".join(names)
        else:
            page_label = f"{names[0]}..{names[-1]} ({len(names)} trang)"
        parts.append(f"[{page_label}]: {err_msg}")
    if len(grouped) > 3:
        parts.append(f"... và {len(grouped) - 3} loại lỗi khác")

    prefix = (
        f"Dừng sớm do lỗi hệ thống sau {len(failed_pages)} trang OCR thất bại"
        if aborted_early
        else f"Có {len(failed_pages)} trang OCR thất bại (chặn xuất EPUB để tránh mất trang)"
    )
    return f"{prefix}: {' | '.join(parts)}"


def run_ocr_pipeline(
    workspace: BookWorkspace,
    settings: AppSettings,
    provider_override: str | None = None,
    model_override: str | None = None,
    workers: int | None = None,
    force: bool = False,
    limit_pages: int | None = None,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> MergedDocument:
    workspace.ensure_dirs()
    all_pages = workspace.list_pages()
    if limit_pages and limit_pages > 0:
        all_pages = all_pages[:limit_pages]

    if not all_pages:
        raise RuntimeError(f"Không tìm thấy ảnh trang sách nào trong {workspace.pages_dir}")

    to_process: list[Path] = []
    cached_count = 0

    for p in all_pages:
        if not force and _reuse_cached_or_md5_ocr(workspace, p):
            cached_count += 1
            continue
        to_process.append(p)

    adapter = None
    provider_name = ""
    model_name = ""
    max_workers = max(1, workers or settings.ocr_workers)

    if to_process:
        adapter, provider_name = build_ai_adapter(settings, provider_override)
        model_name = _resolve_ocr_model_name(settings, provider_name, model_override)
        if provider_name in ("gemini_sub", "chatgpt_sub"):
            max_workers = min(max_workers, 2)

    total_pages = len(all_pages)
    done_pages = cached_count
    total_in_tokens = 0
    total_out_tokens = 0
    failed_pages: list[tuple[str, str]] = []
    aborted_early = False

    if progress_cb:
        msg = (
            f"Bắt đầu OCR {len(to_process)} trang bằng {provider_name}/{model_name} (đã có cache {cached_count}/{total_pages})"
            if to_process
            else f"Tái sử dụng cache OCR cho toàn bộ {cached_count}/{total_pages} trang"
        )
        progress_cb(
            {
                "phase": "ocr",
                "message": msg,
                "done": done_pages,
                "total": total_pages,
                "input_tokens": 0,
                "output_tokens": 0,
            }
        )

    def _ocr_worker(page_path: Path) -> CachedPageOCR:
        if stop_event and stop_event.is_set():
            raise RuntimeError("Đã dừng theo yêu cầu người dùng")
        assert adapter is not None
        return _ocr_single_page_and_save(
            workspace, page_path, adapter, provider_name, model_name
        )

    if to_process:
        newly_succeeded = 0
        consecutive_failures = 0
        aborted_early = False
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {pool.submit(_ocr_worker, p): p for p in to_process}
            for fut in as_completed(future_map):
                page_path = future_map[fut]
                if stop_event and stop_event.is_set():
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise RuntimeError("Tiến trình OCR đã dừng theo yêu cầu.")
                try:
                    res = fut.result()
                    done_pages += 1
                    newly_succeeded += 1
                    consecutive_failures = 0
                    total_in_tokens += res.input_tokens
                    total_out_tokens += res.output_tokens
                    if progress_cb:
                        progress_cb(
                            {
                                "phase": "ocr",
                                "message": f"OCR xong {page_path.name} ({done_pages}/{total_pages})",
                                "done": done_pages,
                                "total": total_pages,
                                "input_tokens": total_in_tokens,
                                "output_tokens": total_out_tokens,
                            }
                        )
                except Exception as exc:
                    consecutive_failures += 1
                    failed_pages.append((page_path.name, str(exc)))
                    if progress_cb:
                        progress_cb(
                            {
                                "phase": "ocr_error",
                                "message": f"Lỗi OCR {page_path.name}: {exc}",
                                "done": done_pages,
                                "total": total_pages,
                                "failed": len(failed_pages),
                            }
                        )
                    is_systemic = isinstance(exc, AIRefusalError) or (
                        newly_succeeded == 0 and consecutive_failures >= 3 and len(to_process) > 3
                    )
                    if is_systemic:
                        aborted_early = True
                        for pending_fut in future_map:
                            pending_fut.cancel()
                        pool.shutdown(wait=False, cancel_futures=True)
                        break

    if failed_pages:
        raise RuntimeError(_format_ocr_failure_summary(failed_pages, aborted_early=aborted_early))

    return merge_pages_into_document(workspace, all_pages, progress_cb=progress_cb)


def merge_pages_into_document(
    workspace: BookWorkspace,
    ordered_pages: list[Path] | None = None,
    progress_cb: ProgressCallback | None = None,
) -> MergedDocument:
    pages = ordered_pages if ordered_pages is not None else workspace.list_pages()
    if not pages:
        raise RuntimeError("Không có trang ảnh để ghép nội dung.")

    cached_pages: list[ tuple[Path, CachedPageOCR] ] = []
    missing: list[str] = []
    for p in pages:
        c = load_valid_cached_ocr(workspace.ocr_cache_path(p))
        if c is None:
            missing.append(p.name)
        else:
            cached_pages.append((p, c))

    if missing:
        raise RuntimeError(
            f"Thiếu dữ liệu OCR của {len(missing)} trang ({', '.join(missing[:10])}). "
            "Tuyệt đối không đóng gói khi thiếu trang."
        )

    lang_counter: Counter[str] = Counter()
    for _, c in cached_pages:
        if c.blocks and c.detected_language:
            lang_counter[c.detected_language.lower().strip()] += 1
    primary_lang = lang_counter.most_common(1)[0][0] if lang_counter else "ja"

    cover_rel = ""
    merged_blocks: list[DocumentBlock] = []
    last_prose_idx: int | None = None
    merged_sentence_count = 0
    block_seq = 1

    for page_path, page_ocr in cached_pages:
        if page_ocr.is_cover:
            cover_file = workspace.assets_dir / "cover.jpg"
            has_custom_cover = (workspace.assets_dir / "custom_cover.jpg").is_file()
            if not cover_rel and not has_custom_cover and _crop_and_save_cover(page_path, cover_file):
                cover_rel = "assets/cover.jpg"
            continue

        checked_first_textual_on_page = False
        ill_idx = 1
        page_text_chars = 0
        page_has_sentence_punct = False

        for raw_blk in page_ocr.blocks:
            btype = raw_blk.type
            clean_txt = (raw_blk.text or "").strip().lstrip("\u3000")

            if btype == "illustration":
                img_name = f"img_{page_path.stem}_{ill_idx:02d}.jpg"
                ill_idx += 1
                img_out = workspace.assets_dir / img_name
                if _crop_and_save_illustration(page_path, raw_blk.bbox, img_out):
                    merged_blocks.append(
                        DocumentBlock(
                            id=f"b{block_seq:05d}",
                            type="illustration",
                            text=clean_txt,
                            image_rel_path=f"assets/{img_name}",
                            source_pages=[page_path.name],
                        )
                    )
                    block_seq += 1
                # Note: Do NOT reset last_prose_idx on illustration so sentences split
                # across a full-page illustration still merge cleanly!
                continue

            if btype == "heading":
                if not clean_txt:
                    continue
                page_text_chars += len(clean_txt)
                checked_first_textual_on_page = True
                last_prose_idx = None
                lvl = raw_blk.level if raw_blk.level in (1, 2, 3) else 1
                merged_blocks.append(
                    DocumentBlock(
                        id=f"b{block_seq:05d}",
                        type="heading",
                        level=lvl,
                        text=clean_txt,
                        source_pages=[page_path.name],
                    )
                )
                block_seq += 1
                continue

            if btype == "table":
                if not raw_blk.table_rows:
                    continue
                page_text_chars += len(clean_txt) + sum(
                    len(cell) for row in raw_blk.table_rows for cell in row
                )
                checked_first_textual_on_page = True
                last_prose_idx = None
                merged_blocks.append(
                    DocumentBlock(
                        id=f"b{block_seq:05d}",
                        type="table",
                        text=clean_txt,
                        table_rows=raw_blk.table_rows,
                        source_pages=[page_path.name],
                    )
                )
                block_seq += 1
                continue

            # Paragraph
            if not clean_txt:
                continue
            page_text_chars += len(clean_txt)
            if any(ch in clean_txt for ch in ("。", "！", "？", "、", ".", "!", "?", ",")):
                page_has_sentence_punct = True

            if not checked_first_textual_on_page:
                checked_first_textual_on_page = True
                if last_prose_idx is not None:
                    prev_blk = merged_blocks[last_prose_idx]
                    if should_merge_paragraphs(prev_blk.text, clean_txt, primary_lang):
                        prev_blk.text = join_broken_text(
                            prev_blk.text, clean_txt, primary_lang
                        )
                        if page_path.name not in prev_blk.source_pages:
                            prev_blk.source_pages.append(page_path.name)
                        merged_sentence_count += 1
                        continue

            merged_blocks.append(
                DocumentBlock(
                    id=f"b{block_seq:05d}",
                    type="paragraph",
                    text=clean_txt,
                    source_pages=[page_path.name],
                )
            )
            last_prose_idx = len(merged_blocks) - 1
            block_seq += 1

        if last_prose_idx is not None and should_reset_prose_after_page(
            page_text_chars, merged_blocks[last_prose_idx], page_has_sentence_punct
        ):
            last_prose_idx = None

    if not cover_rel and (workspace.assets_dir / "cover.jpg").is_file():
        cover_rel = "assets/cover.jpg"

    provider_counts: Counter[str] = Counter()
    model_counts: Counter[str] = Counter()
    for _, page_ocr in cached_pages:
        if page_ocr.provider.strip():
            provider_counts[page_ocr.provider.strip()] += 1
        if page_ocr.model.strip():
            model_counts[page_ocr.model.strip()] += 1
    ordered_models = [model for model, _ in model_counts.most_common()]
    primary_provider = provider_counts.most_common(1)[0][0] if provider_counts else ""

    doc = MergedDocument(
        book_id=workspace.book_id,
        detected_language=primary_lang,
        cover_rel_path=cover_rel,
        content_fingerprint=document_fingerprint(merged_blocks),
        ocr_provider=primary_provider,
        ocr_model=", ".join(ordered_models),
        ocr_models=ordered_models,
        created_at=utc_now_iso(),
        total_pages=len(cached_pages),
        merged_sentence_count=merged_sentence_count,
        blocks=merged_blocks,
    )
    atomic_write_json(workspace.merged_path, doc.model_dump())

    if progress_cb:
        progress_cb(
            {
                "phase": "merged",
                "message": (
                    f"Đã hợp nhất {len(cached_pages)} trang thành {len(merged_blocks)} khối nội dung "
                    f"(đã tự động nối {merged_sentence_count} câu gãy qua ranh giới trang)."
                ),
                "done": len(cached_pages),
                "total": len(cached_pages),
            }
        )
    return doc
