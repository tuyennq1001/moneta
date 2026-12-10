from __future__ import annotations

import json
import subprocess
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import kindle_export.config as cfg
import kindle_export.server as srv
from kindle_export.markdown_builder import build_markdown_archive
from kindle_export.markdown_source import parse_markdown_source
from kindle_export.models import CachedPageOCR, DocumentBlock, MergedDocument, OCRBlock, TranslatedDocument
from kindle_export.storage import BookWorkspace, atomic_write_json, document_fingerprint, save_cover_image


def _png_bytes(color: tuple[int, int, int] = (200, 180, 140)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (48, 72), color).save(buf, format="PNG")
    return buf.getvalue()


def _setup_books_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    books_dir = tmp_path / "books"
    books_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_dir)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_dir)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_dir)
    return books_dir


def _make_completed_ocr_book(ws: BookWorkspace) -> MergedDocument:
    ws.ensure_dirs()
    meta = ws.load_metadata()
    meta.title = "Sample Book: Volume 1"
    meta.author = "Taro Yamada"
    meta.capture_complete = True
    meta.capture_start_verified = True
    ws.save_metadata(meta)

    save_cover_image(ws, _png_bytes((220, 210, 190)))
    (ws.assets_dir / "fig_0001.png").write_bytes(_png_bytes((90, 120, 150)))

    page1 = ws.pages_dir / "page_0001.png"
    page1.write_bytes(_png_bytes((255, 255, 255)))
    atomic_write_json(
        ws.ocr_cache_path(page1),
        CachedPageOCR(
            page_name=page1.name,
            detected_language="ja",
            blocks=[OCRBlock(type="paragraph", text="本文")],
        ).model_dump(),
    )

    blocks = [
        DocumentBlock(id="b00001", type="heading", level=1, text="Chapter 1: Awakening"),
        DocumentBlock(id="b00002", type="paragraph", text="First paragraph."),
        DocumentBlock(
            id="b00003",
            type="illustration",
            text="Diagram A",
            image_rel_path="assets/fig_0001.png",
        ),
        DocumentBlock(
            id="b00004",
            type="table",
            text="Summary Table",
            table_rows=[["Key", "Value"], ["A | B", "Line 1\nLine 2"]],
        ),
        DocumentBlock(id="b00005", type="heading", level=1, text="Chapter 2: Return"),
        DocumentBlock(id="b00006", type="paragraph", text="Second chapter prose."),
    ]
    merged = MergedDocument(
        book_id=ws.book_id,
        detected_language="ja",
        cover_rel_path="assets/cover.jpg",
        content_fingerprint=document_fingerprint(blocks),
        ocr_provider="gemini_sub",
        ocr_model="gemini-4-hydrogen-low",
        created_at="2026-12-10T01:00:00+00:00",
        total_pages=1,
        blocks=blocks,
    )
    atomic_write_json(ws.merged_path, merged.model_dump())
    return merged


def test_build_markdown_archive_original_includes_frontmatter_toc_and_assets(
    tmp_path: Path,
) -> None:
    ws = BookWorkspace(tmp_path / "book-orig")
    _make_completed_ocr_book(ws)

    zip_bytes, zip_name = build_markdown_archive(ws, mode="original")
    assert zip_name == "sample-book-volume-1_original-ja.zip"

    with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
        names = set(archive.namelist())
        assert "sample-book-volume-1_original-ja.md" in names
        assert "assets/custom_cover.jpg" in names
        assert "assets/fig_0001.png" in names
        md = archive.read("sample-book-volume-1_original-ja.md").decode("utf-8")

    assert md.startswith("---\n")
    assert 'title: "Sample Book: Volume 1"' in md
    assert 'author: "Taro Yamada"' in md
    assert 'language: "ja"' in md
    assert 'model: "gemini-4-hydrogen-low"' in md
    assert 'cover: "assets/custom_cover.jpg"' in md
    assert "# Sample Book: Volume 1" in md
    assert "*Taro Yamada*" in md
    assert "![Sample Book: Volume 1](assets/custom_cover.jpg)" in md
    assert "## 目次" in md
    assert "- [Chapter 1: Awakening](#chapter-1-awakening)" in md
    assert "- [Chapter 2: Return](#chapter-2-return)" in md
    assert "## Chapter 1: Awakening" in md
    assert "![Diagram A](assets/fig_0001.png)\n*Diagram A*" in md
    assert "**Summary Table**" in md
    assert "| A \\| B | Line 1<br>Line 2 |" in md


def test_build_markdown_archive_translated_version_with_toc_and_style(
    tmp_path: Path,
) -> None:
    ws = BookWorkspace(tmp_path / "book-tr")
    merged = _make_completed_ocr_book(ws)
    source_info = ws.save_source_version(merged, "ocr", "OCR 1", is_complete=True)

    tr_doc = TranslatedDocument(
        book_id=ws.book_id,
        source_language="ja",
        target_language="vi",
        translated_title="Cuốn Sách Mẫu: Tập 1",
        source_book_title="Sample Book: Volume 1",
        provider="chatgpt_sub",
        model="gpt-6-luna",
        translation_id="tr_v1",
        translation_style="natural",
        resolved_translation_style="natural",
        translation_style_name="Tự nhiên",
        created_at="2026-12-10T02:00:00+00:00",
        cover_rel_path="assets/cover.jpg",
        source_fingerprint=document_fingerprint(merged.blocks),
        source_version_id=source_info["source_version_id"],
        blocks=[
            DocumentBlock(id="b00001", type="heading", level=1, text="Chương 1: Thức tỉnh"),
            DocumentBlock(id="b00002", type="paragraph", text="Đoạn mở đầu."),
            DocumentBlock(
                id="b00003",
                type="illustration",
                text="Sơ đồ A",
                image_rel_path="assets/fig_0001.png",
            ),
            DocumentBlock(id="b00005", type="heading", level=1, text="Chương 2: Trở về"),
            DocumentBlock(id="b00006", type="paragraph", text="Đoạn hai."),
        ],
    )
    atomic_write_json(
        ws.translation_version_document_path("vi", "tr_v1"),
        tr_doc.model_dump(),
    )

    zip_bytes, zip_name = build_markdown_archive(
        ws, mode="translated", target_lang="vi", translation_id="tr_v1"
    )
    assert zip_name == "cuon-sach-mau-tap-1_vi_tr_v1.zip"

    with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
        names = set(archive.namelist())
        assert "cuon-sach-mau-tap-1_vi_tr_v1.md" in names
        assert "assets/custom_cover.jpg" in names
        assert "assets/fig_0001.png" in names
        md = archive.read("cuon-sach-mau-tap-1_vi_tr_v1.md").decode("utf-8")

    assert 'title: "Cuốn Sách Mẫu: Tập 1"' in md
    assert 'translation_style: "Tự nhiên"' in md
    assert 'translation_id: "tr_v1"' in md
    assert "## Mục lục" in md
    assert "- [Chương 1: Thức tỉnh](#chương-1-thức-tỉnh)" in md
    assert "![Sơ đồ A](assets/fig_0001.png)\n*Sơ đồ A*" in md


def test_build_markdown_archive_without_images_still_returns_zip(tmp_path: Path) -> None:
    ws = BookWorkspace(tmp_path / "book-no-img")
    ws.ensure_dirs()
    meta = ws.load_metadata()
    meta.title = "Plain Markdown Book"
    meta.author = "Unknown"
    ws.save_metadata(meta)

    src = parse_markdown_source("# Intro\n\nHello **world**.", ws.book_id, "en")
    atomic_write_json(ws.merged_path, src.model_dump())

    zip_bytes, zip_name = build_markdown_archive(ws, mode="original")
    assert zip_name == "plain-markdown-book_original-en.zip"
    with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
        assert archive.namelist() == ["plain-markdown-book_original-en.md"]
        md = archive.read("plain-markdown-book_original-en.md").decode("utf-8")

    assert 'cover:' not in md
    assert "## Table of Contents" in md
    assert "Hello **world**." in md


def test_build_markdown_archive_rejects_incomplete_ocr_and_missing_translation(
    tmp_path: Path,
) -> None:
    ws = BookWorkspace(tmp_path / "book-incomplete")
    ws.ensure_dirs()
    meta = ws.load_metadata()
    meta.title = "Incomplete Book"
    meta.capture_complete = False
    ws.save_metadata(meta)

    (ws.pages_dir / "page_0001.png").write_bytes(_png_bytes())
    (ws.pages_dir / "page_0002.png").write_bytes(_png_bytes())
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0001.png"),
        CachedPageOCR(page_name="page_0001.png", blocks=[]).model_dump(),
    )
    merged = MergedDocument(
        book_id=ws.book_id,
        detected_language="ja",
        total_pages=2,
        blocks=[DocumentBlock(id="b00001", type="paragraph", text="Half")],
    )
    atomic_write_json(ws.merged_path, merged.model_dump())

    with pytest.raises(RuntimeError, match="OCR chưa hoàn tất"):
        build_markdown_archive(ws, mode="original")

    with pytest.raises(FileNotFoundError, match="Chưa có bản dịch hoàn chỉnh"):
        build_markdown_archive(ws, mode="translated", target_lang="vi")


def test_api_export_markdown_and_preview_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    books_dir = _setup_books_dir(tmp_path, monkeypatch)
    ws = BookWorkspace(books_dir / "book-api")
    merged = _make_completed_ocr_book(ws)

    tr_doc = TranslatedDocument(
        book_id=ws.book_id,
        source_language="ja",
        target_language="vi",
        translated_title="Sách API",
        source_book_title="Sample Book: Volume 1",
        provider="chatgpt_sub",
        model="gpt-6-luna",
        translation_id="tr_api",
        source_fingerprint=document_fingerprint(merged.blocks),
        blocks=[
            DocumentBlock(id="b00001", type="heading", level=1, text="Chương 1"),
            DocumentBlock(id="b00002", type="paragraph", text="Nội dung đã dịch."),
        ],
    )
    atomic_write_json(ws.translated_doc_path("vi"), tr_doc.model_dump())
    atomic_write_json(
        ws.translation_version_document_path("vi", "tr_api"), tr_doc.model_dump()
    )

    client = TestClient(srv.app)

    res_orig = client.get(f"/api/books/{ws.book_id}/export-markdown?mode=original")
    assert res_orig.status_code == 200
    assert res_orig.headers["content-type"] == "application/zip"
    assert 'filename="sample-book-volume-1_original-ja.zip"' in res_orig.headers["content-disposition"]
    with zipfile.ZipFile(BytesIO(res_orig.content)) as archive:
        assert "sample-book-volume-1_original-ja.md" in archive.namelist()
        assert "assets/fig_0001.png" in archive.namelist()

    src_info = ws.save_source_version(
        merged,
        "epub",
        "Bản gốc EPUB · sample_original-ja.epub",
        source_version_id="epub-src1",
        is_complete=True,
        artifact_filename="sample_original-ja.epub",
    )
    res_orig_ver = client.get(
        f"/api/books/{ws.book_id}/export-markdown?mode=original&source_version_id={src_info['source_version_id']}"
    )
    assert res_orig_ver.status_code == 200
    assert 'filename="sample-book-volume-1_original-ja_epub-src1.zip"' in res_orig_ver.headers["content-disposition"]

    res_vi = client.get(
        f"/api/books/{ws.book_id}/export-markdown?mode=vi&translation_id=tr_api"
    )
    assert res_vi.status_code == 200
    assert 'filename="sach-api_vi_tr_api.zip"' in res_vi.headers["content-disposition"]

    res_prev_vi = client.get(f"/api/books/{ws.book_id}/preview?mode=vi&translation_id=tr_api")
    assert res_prev_vi.status_code == 200
    assert res_prev_vi.json()["can_export_markdown"] is True

    res_prev_img = client.get(f"/api/books/{ws.book_id}/preview?mode=images")
    assert res_prev_img.status_code == 200
    assert res_prev_img.json()["can_export_markdown"] is False

    res_missing = client.get(f"/api/books/{ws.book_id}/export-markdown?mode=en")
    assert res_missing.status_code == 404

    res_invalid = client.get(f"/api/books/{ws.book_id}/export-markdown?mode=images")
    assert res_invalid.status_code == 422


def test_ui_renders_markdown_export_buttons_for_completed_editions_and_reader() -> None:
    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");

function sliceBetween(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error("Missing marker: " + startMarker + " .. " + endMarker);
  return src.slice(s, e);
}

const iconConstants = sliceBetween("const APP_ICONS =", "function hydrateIconButtons(");
const langConstants = sliceBetween("const LANG_META =", "const SOURCE_VERSION_DATE_FORMATTER");
const dateFormatters = sliceBetween("const SOURCE_VERSION_DATE_FORMATTER =", "// Reader state");
const styleHelper = sliceBetween("function getStyleDisplayName(", "function populateStyleSelect(");
const matrixBlock = sliceBetween("const openEditionHistoryKeys =", "async function triggerProcessEdition(");
const readerViewFn = sliceBetween("function renderReader()", "function renderReaderCoverDialog()");

const editionsEl = { innerHTML: "", scrollLeft: 0, querySelectorAll: () => [], querySelector: () => null };
const readerEls = {
  readerBookTitle: { textContent: "" },
  readerCoverBtn: { setAttribute() {} },
  readerTocToggleBtn: { hidden: false },
  readerPartialPill: { style: {} },
  readerPartialNotice: { style: {} },
  readerAuditRepairBtn: { style: {}, disabled: false },
  readerDownloadBtn: { style: {}, href: "" },
  readerDownloadMdBtn: { style: {}, href: "" },
  readerTextShell: { style: {} },
  readerImagesShell: { style: {} },
  readerLayoutBtn: { style: {} },
  readerSpreadBtn: { style: {} },
};

const ctx = {
  $: (id) => {
    if (id === "editionsMatrix") return editionsEl;
    if (id === "detailProviderSelect") return { value: "chatgpt_sub", disabled: false };
    return readerEls[id] || null;
  },
  document: { addEventListener() {}, querySelectorAll: () => [] },
  window: { addEventListener() {}, setTimeout() { return 1; }, clearTimeout() {} },
  requestAnimationFrame: () => {},
  escapeHtml: (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
  isProviderReady: () => true,
  settingsData: null,
  getAllStyles: () => [],
  translationStylesCatalog: [],
  translationPanelState: null,
  sourceVersionSelections: new Map(),
  openReader: () => {},
  renderReaderChapters: () => {},
  renderReaderImages: () => {},
  currentBookDetail: { status: "idle" },
  previewData: null,
};

vm.runInNewContext(
  [iconConstants, langConstants, dateFormatters, styleHelper, matrixBlock, readerViewFn,
   "this._renderMatrix = renderEditionsMatrix; this._renderReader = renderReader; this._setPreview = (p) => { previewData = p; }; this._openLegacy = (k) => { openEditionHistoryKeys.add(k); };"].join("\\n"),
  ctx
);

ctx._renderMatrix({
  book_id: "b1",
  title: "Book 1",
  source_lang: "ja",
  source_type: "autopilot",
  capture_state: "complete",
  page_count: 10,
  ocr_done_count: 10,
  available_translations: ["vi"],
  exports: [],
  translation_runs: [],
  source_versions: [{ source_version_id: "epub-1", source_format: "epub", label: "EPUB", language: "ja", is_complete: true, is_current: true }],
  editions: {
    original: { ready: true, filename: "book_original-ja.epub", size_kb: 100, source_label: "OCR", model: "m1", updated_at: "2026-12-03T07:53:32Z" },
    vi: {
      ready: true,
      filename: "book_vi_tr1.epub",
      size_kb: 120,
      source_version_id: "epub-1",
      history: [{ translation_id: "tr1", filename: "book_vi_tr1.epub", model: "m2", style_name: "Tự nhiên", source_version_label: "EPUB", updated_at: "2026-12-03T08:00:00Z", can_preview: true }],
    },
    en: { ready: false, filename: "", size_kb: 0 },
    ja: { ready: false, filename: "", size_kb: 0 },
  },
}, false);

if (!editionsEl.innerHTML.includes("/api/books/b1/export-markdown?mode=original")) {
  throw new Error("Missing original markdown export link");
}
if (!editionsEl.innerHTML.includes("/api/books/b1/export-markdown?mode=vi&amp;translation_id=tr1")) {
  throw new Error("Missing translation history markdown export link");
}
if (editionsEl.innerHTML.includes("edition-more-trigger")) {
  throw new Error("Editions matrix should render actions as icon buttons instead of text more menu");
}

ctx._renderMatrix({
  book_id: "b2",
  title: "Book 2",
  source_lang: "ja",
  source_type: "mac",
  capture_state: "complete",
  is_merged: true,
  page_count: 5,
  ocr_done_count: 5,
  available_translations: ["vi"],
  exports: [],
  translation_runs: [
    { translation_id: "tr_run1", target_lang: "vi", status: "failed", updated_at: "2026-12-03T09:00:00Z" },
  ],
  source_versions: [],
  editions: {
    original: { ready: false, filename: "", size_kb: 0 },
    vi: { ready: true, filename: "b2_vi.epub", size_kb: 90 },
    en: { ready: false, filename: "", size_kb: 0 },
    ja: { ready: false, filename: "", size_kb: 0 },
  },
}, false);
if (!editionsEl.innerHTML.includes("ed-download-md-btn") ||
    !editionsEl.innerHTML.includes("/api/books/b2/export-markdown?mode=original") ||
    !editionsEl.innerHTML.includes("/api/books/b2/export-markdown?mode=vi") ||
    !editionsEl.innerHTML.includes('class="btn btn-secondary btn-sm edition-icon-btn ed-resume-translation-btn"')) {
  throw new Error("Row icon buttons should expose Markdown download and resume translation when sub-tables are absent");
}

// Legacy original EPUB panel includes matching Markdown download button when expanded
ctx._renderMatrix({
  book_id: "b3",
  title: "Book 3",
  source_lang: "ja",
  source_type: "autopilot",
  capture_state: "complete",
  is_merged: true,
  page_count: 5,
  ocr_done_count: 5,
  available_translations: [],
  exports: [{ filename: "book3_original-ja.epub", size_kb: 100 }],
  translation_runs: [],
  source_versions: [
    {
      source_version_id: "epub-legacy1",
      source_format: "epub",
      label: "Bản gốc EPUB · book3_original-ja.epub",
      language: "ja",
      is_complete: true,
      is_current: true,
      artifact_filename: "book3_original-ja.epub",
    },
  ],
  editions: {
    original: { ready: false, filename: "", size_kb: 0 },
    vi: { ready: false, filename: "", size_kb: 0 },
    en: { ready: false, filename: "", size_kb: 0 },
    ja: { ready: false, filename: "", size_kb: 0 },
  },
}, false);
if (!editionsEl.innerHTML.includes("ed-download-md-btn")) {
  throw new Error("Row icon button should expose Markdown export while legacy original panel is collapsed");
}
ctx._openLegacy("b3:original-legacy");
ctx._renderMatrix({
  book_id: "b3",
  title: "Book 3",
  source_lang: "ja",
  source_type: "autopilot",
  capture_state: "complete",
  is_merged: true,
  page_count: 5,
  ocr_done_count: 5,
  available_translations: [],
  exports: [{ filename: "book3_original-ja.epub", size_kb: 100 }],
  translation_runs: [],
  source_versions: [
    {
      source_version_id: "epub-legacy1",
      source_format: "epub",
      label: "Bản gốc EPUB · book3_original-ja.epub",
      language: "ja",
      is_complete: true,
      is_current: true,
      artifact_filename: "book3_original-ja.epub",
    },
  ],
  editions: {
    original: { ready: false, filename: "", size_kb: 0 },
    vi: { ready: false, filename: "", size_kb: 0 },
    en: { ready: false, filename: "", size_kb: 0 },
    ja: { ready: false, filename: "", size_kb: 0 },
  },
}, false);
if (!editionsEl.innerHTML.includes("/api/books/b3/export-markdown?mode=original&amp;source_version_id=epub-legacy1")) {
  throw new Error("Expanded legacy original panel must include matching source_version_id Markdown export button");
}
const legacyMdMatches = editionsEl.innerHTML.match(/ed-download-md-btn/g) || [];
if (legacyMdMatches.length !== 1) {
  throw new Error("Row should not duplicate Markdown icon button while legacy original panel is expanded");
}

ctx._setPreview({
  book_id: "b1",
  active_mode: "vi",
  active_translation_id: "tr1",
  active_translation_filename: "book_vi_tr1.epub",
  can_export_markdown: true,
  is_partial_preview: false,
  available_modes: ["images", "original", "vi"],
  editions: { vi: { ready: true, filename: "book_vi_tr1.epub" } },
});
ctx._renderReader();
if (readerEls.readerDownloadMdBtn.style.display !== "inline-flex" ||
    readerEls.readerDownloadMdBtn.href !== "/api/books/b1/export-markdown?mode=vi&translation_id=tr1") {
  throw new Error("Reader markdown download button not configured for completed mode");
}

ctx._setPreview({
  book_id: "b1",
  active_mode: "original",
  can_export_markdown: false,
  is_partial_preview: true,
  available_modes: ["images", "original"],
  editions: {},
});
ctx._renderReader();
if (readerEls.readerDownloadMdBtn.style.display !== "none") {
  throw new Error("Reader markdown download button must stay hidden for partial preview");
}
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr or res.stdout
