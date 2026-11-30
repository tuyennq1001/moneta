from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path

from PIL import Image

from kindle_export.epub_builder import build_epub_file
from kindle_export.markdown_source import parse_markdown_source
from kindle_export.models import DocumentBlock, MergedDocument, TranslatedDocument
from kindle_export.storage import BookWorkspace, atomic_write_json, document_fingerprint, save_cover_image


def _cover_png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (64, 96), (240, 230, 210)).save(output, format="PNG")
    return output.getvalue()


def test_markdown_parser_keeps_headings_paragraphs_and_single_column_tables() -> None:
    source = parse_markdown_source(
        "# Chapter One\n\nA **bold** paragraph.\n\n| Label |\n| --- |\n| Value |",
        book_id="book-one",
        language="en",
    )

    assert [block.type for block in source.blocks] == ["heading", "paragraph", "table"]
    assert source.blocks[0].text == "Chapter One"
    assert source.blocks[2].table_rows == [["Label"], ["Value"]]
    assert source.source_format == "markdown"


def test_source_versions_are_immutable_and_markdown_is_complete(tmp_path: Path) -> None:
    workspace = BookWorkspace(tmp_path / "book-one")
    workspace.ensure_dirs()
    original = parse_markdown_source("# Chapter\n\nOriginal text.", "book-one", "en")
    saved = workspace.save_source_version(original, "markdown", "Verified text")

    replacement = parse_markdown_source("# Chapter\n\nChanged text.", "book-one", "en")
    workspace.save_source_version(
        replacement,
        "markdown",
        "Replacement label",
        source_version_id=saved["source_version_id"],
    )

    versions = workspace.list_source_versions()
    loaded = workspace.load_source_version(saved["source_version_id"])
    assert len(versions) == 1
    assert versions[0]["is_complete"] is True
    assert loaded.blocks[1].text == "Original text."
    assert loaded.source_format == "markdown"
    assert loaded.source_label == "Verified text"


def test_current_ocr_is_not_complete_until_capture_is_marked_complete(tmp_path: Path) -> None:
    workspace = BookWorkspace(tmp_path / "book-two")
    workspace.ensure_dirs()
    metadata = workspace.load_metadata()
    metadata.capture_complete = False
    workspace.save_metadata(metadata)
    (workspace.pages_dir / "page_0001.png").write_bytes(b"page")
    merged = MergedDocument(
        book_id=workspace.book_id,
        detected_language="ja",
        total_pages=1,
        blocks=[DocumentBlock(id="b00001", type="paragraph", text="本文")],
    )
    atomic_write_json(workspace.merged_path, merged.model_dump())

    versions = workspace.list_source_versions()

    assert len(versions) == 1
    assert versions[0]["is_current"] is True
    assert versions[0]["is_complete"] is False


def test_translated_epub_uses_pinned_markdown_without_merged_ocr(tmp_path: Path) -> None:
    workspace = BookWorkspace(tmp_path / "book-three")
    workspace.ensure_dirs()
    metadata = workspace.load_metadata()
    metadata.title = "Markdown Book"
    metadata.author = "Author"
    workspace.save_metadata(metadata)
    save_cover_image(workspace, _cover_png())

    source = parse_markdown_source(
        "# Chapter One\n\nSource text.",
        book_id=workspace.book_id,
        language="en",
    )
    source_info = workspace.save_source_version(source, "markdown", "Original MD")
    translated = TranslatedDocument(
        book_id=workspace.book_id,
        source_language="en",
        target_language="vi",
        source_fingerprint=document_fingerprint(source.blocks),
        source_version_id=source_info["source_version_id"],
        source_format="markdown",
        blocks=[
            DocumentBlock(id="b00001", type="heading", level=1, text="Chương Một"),
            DocumentBlock(id="b00002", type="paragraph", text="Đoạn **in đậm**."),
        ],
    )
    atomic_write_json(workspace.translated_doc_path("vi"), translated.model_dump())

    epub_path = build_epub_file(workspace, mode="translated", target_lang="vi")

    with zipfile.ZipFile(epub_path) as archive:
        chapter = next(name for name in archive.namelist() if name.endswith("chap_001.xhtml"))
        chapter_text = archive.read(chapter).decode("utf-8")
    manifest = json.loads(epub_path.with_suffix(".json").read_text(encoding="utf-8"))
    assert "<strong>in đậm</strong>" in chapter_text
    assert manifest["source_version_id"] == source_info["source_version_id"]
