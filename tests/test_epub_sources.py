from __future__ import annotations

import json
from pathlib import Path

from ebooklib import epub

from kindle_export.storage import BookWorkspace, document_fingerprint


def _make_source_epub(path: Path) -> None:
    book = epub.EpubBook()
    book.set_identifier("urn:uuid:source-test")
    book.set_title("Source EPUB")
    book.set_language("ja")
    chapter = epub.EpubHtml(title="第一章", file_name="chap_001.xhtml", lang="ja")
    chapter.content = """<?xml version="1.0" encoding="utf-8"?>
    <html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head>
    <body><div lang="ja"><h1>第一章</h1><p class="prose">本文の段落です。</p>
    <p class="table-caption">一覧</p><table><tbody><tr><th>項目</th><td>値</td></tr></tbody></table>
    </div></body></html>"""
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    path.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(path), book, {"raise_exceptions": True})


def test_existing_original_epub_becomes_a_translation_source_without_ocr(
    tmp_path: Path,
) -> None:
    workspace = BookWorkspace(tmp_path / "book-from-epub")
    workspace.ensure_dirs()
    original_path = workspace.exports_dir / "source_original-ja.epub"
    _make_source_epub(original_path)

    sources = workspace.list_source_versions()
    epub_sources = [source for source in sources if source["source_format"] == "epub"]

    assert len(epub_sources) == 1
    assert epub_sources[0]["is_complete"] is True
    assert epub_sources[0]["artifact_filename"] == original_path.name
    assert epub_sources[0]["artifact_updated_at"] > 0
    source_document = workspace.load_source_version(epub_sources[0]["source_version_id"])
    assert source_document.detected_language == "ja"
    assert [block.type for block in source_document.blocks] == [
        "heading",
        "paragraph",
        "table",
    ]
    assert source_document.blocks[1].text == "本文の段落です。"
    assert source_document.blocks[2].text == "一覧"
    assert source_document.blocks[2].table_rows == [["項目", "値"]]
    assert source_document.source_format == "epub"
    assert source_document.content_fingerprint == document_fingerprint(source_document.blocks)
    assert not workspace.merged_path.exists()

    manifest = json.loads(original_path.with_suffix(".json").read_text(encoding="utf-8"))
    assert manifest["source_format"] == "epub"
    assert manifest["source_version_id"] == epub_sources[0]["source_version_id"]
    index_path = workspace.source_versions_index_path
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["versions"][0].pop("artifact_updated_at", None)
    index_path.write_text(json.dumps(index), encoding="utf-8")
    refreshed_sources = workspace.list_source_versions()
    refreshed = next(source for source in refreshed_sources if source["source_format"] == "epub")
    assert refreshed["artifact_updated_at"] > 0
    assert len(
        [source for source in refreshed_sources if source["source_format"] == "epub"]
    ) == 1


def test_epub_source_images_are_copied_into_book_assets(tmp_path: Path) -> None:
    workspace = BookWorkspace(tmp_path / "book-with-image")
    workspace.ensure_dirs()
    image_bytes = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000b49444154789c636000020000050001a5f645400000000049454e44ae426082"
    )
    book = epub.EpubBook()
    book.set_identifier("urn:uuid:image-test")
    book.set_title("Image Source")
    book.set_language("ja")
    image = epub.EpubImage(uid="page-image", file_name="images/page.png", media_type="image/png")
    image.content = image_bytes
    chapter = epub.EpubHtml(title="第一章", file_name="chap_001.xhtml", lang="ja")
    chapter.content = """<html xmlns="http://www.w3.org/1999/xhtml"><body><div>
    <figure class="illustration"><img src="images/page.png" alt="図"/>
    <figcaption>挿絵</figcaption></figure></div></body></html>"""
    book.add_item(image)
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    original_path = workspace.exports_dir / "image_original-ja.epub"
    original_path.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(original_path), book, {"raise_exceptions": True})

    sources = workspace.list_source_versions()
    source = next(item for item in sources if item["source_format"] == "epub")
    document = workspace.load_source_version(source["source_version_id"])
    illustration = next(block for block in document.blocks if block.type == "illustration")

    assert illustration.text == "挿絵"
    assert illustration.image_rel_path.startswith("assets/epub-source-")
    assert (workspace.root / illustration.image_rel_path).read_bytes() == image_bytes
