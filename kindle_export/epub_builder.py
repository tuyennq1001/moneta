from __future__ import annotations

import html
import hashlib
import json
import os
import re
import uuid
import zipfile
from xml.etree import ElementTree
from pathlib import Path

from ebooklib import epub

from .models import BookMetadata, DocumentBlock, MergedDocument, OutputMode, TranslatedDocument, utc_now_iso
from .storage import BookWorkspace, atomic_write_json, document_fingerprint, slugify
from .toc_utils import DEFAULT_INTRO_TITLES, group_blocks_into_chapters, load_book_toc_context

XML_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

EPUB_CSS = """
body {
  font-family: serif;
  line-height: 1.78;
  margin: 0;
  padding: 0 2%;
}
h1, h2, h3 {
  line-height: 1.35;
  margin-top: 1.4em;
  margin-bottom: 0.7em;
  page-break-after: avoid;
}
h1 { font-size: 1.45em; }
h2 { font-size: 1.22em; }
h3 { font-size: 1.08em; }
p {
  margin-top: 0;
  margin-bottom: 0.85em;
  text-align: justify;
}
figure.illustration {
  margin: 1.2em auto;
  text-align: center;
  page-break-inside: avoid;
}
figure.illustration img {
  max-width: 100%;
  height: auto;
}
figure.illustration figcaption {
  font-size: 0.88em;
  opacity: 0.82;
  margin-top: 0.4em;
}
table.book-table {
  width: 100%;
  border-collapse: collapse;
  margin: 1.1em 0;
  font-size: 0.92em;
}
table.book-table th,
table.book-table td {
  border: 1px solid currentColor;
  padding: 0.4em 0.55em;
  vertical-align: top;
}
.table-caption {
  font-size: 0.9em;
  font-weight: bold;
  margin-bottom: 0.35em;
}
"""

LANG_NORMALIZE = {
    "japanese": "ja",
    "vietnamese": "vi",
    "english": "en",
}

DEFAULT_INTRO_TITLES = {
    "vi": "Mở đầu",
    "en": "Introduction",
    "ja": "はじめに",
}


def sanitize_bcp47(code: str) -> str:
    c = (code or "en").strip().lower().replace("_", "-")
    if c in LANG_NORMALIZE:
        return LANG_NORMALIZE[c]
    primary = c.split("-")[0]
    if re.fullmatch(r"[a-z]{2,3}", primary):
        return primary
    return "en"


def escape_xhtml(text: str) -> str:
    cleaned = XML_CONTROL_CHARS_RE.sub("", text or "")
    return html.escape(cleaned, quote=True)


def render_markdown_inline(text: str) -> str:
    link_pattern = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")

    def render_link(match: re.Match[str]) -> str:
        label, destination = match.group(1), match.group(2).strip()
        if not destination.lower().startswith(("https://", "http://", "mailto:")):
            return match.group(0)
        return f'<a href="{destination}">{label}</a>'

    rendered = escape_xhtml(text)
    rendered = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", rendered)
    rendered = re.sub(r"__(.+?)__", r"<strong>\1</strong>", rendered)
    rendered = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", rendered)
    rendered = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"<em>\1</em>", rendered)
    rendered = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", rendered)
    rendered = re.sub(r"~~(.+?)~~", r"<del>\1</del>", rendered)
    rendered = link_pattern.sub(render_link, rendered)
    return rendered


def _validate_epub_package(
    path: Path, has_cover: bool, expected_title: str, expected_author: str
) -> None:
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        container = ElementTree.fromstring(archive.read("META-INF/container.xml"))
        rootfile = next(
            node for node in container.iter() if node.tag.rsplit("}", 1)[-1] == "rootfile"
        )
        opf_path = rootfile.attrib["full-path"]
        opf = ElementTree.fromstring(archive.read(opf_path))
        opf_dir = Path(opf_path).parent.as_posix()
        manifest = {
            node.attrib.get("id", ""): node.attrib
            for node in opf.iter()
            if node.tag.rsplit("}", 1)[-1] == "item"
        }
        title_values = {
            node.text or "" for node in opf.iter() if node.tag.rsplit("}", 1)[-1] == "title"
        }
        author_values = {
            node.text or "" for node in opf.iter() if node.tag.rsplit("}", 1)[-1] == "creator"
        }
        if expected_title not in title_values:
            raise RuntimeError("EPUB không lưu đúng tên sách.")
        if expected_author not in author_values:
            raise RuntimeError("EPUB không lưu đúng tác giả.")
        nav_items = [attrs for attrs in manifest.values() if "nav" in attrs.get("properties", "").split()]
        if len(nav_items) != 1:
            raise RuntimeError("EPUB không có đúng một tài liệu điều hướng.")
        nav_href = nav_items[0]["href"].lstrip("/")
        nav_path = (Path(opf_dir) / nav_href).as_posix()
        if nav_path not in names:
            candidates = [name for name in names if name.endswith("/" + Path(nav_href).name)]
            if len(candidates) != 1:
                raise RuntimeError("EPUB thiếu tài liệu điều hướng trong gói.")
            nav_path = candidates[0]
        nav = ElementTree.fromstring(archive.read(nav_path))
        for anchor in nav.iter():
            if anchor.tag.rsplit("}", 1)[-1] != "a":
                continue
            href = anchor.attrib.get("href", "").split("#", 1)[0]
            if href and (Path(nav_path).parent / href).as_posix() not in names:
                raise RuntimeError(f"Mục lục trỏ tới file không tồn tại: {href}")
        if has_cover:
            cover_items = [
                attrs
                for attrs in manifest.values()
                if "cover-image" in attrs.get("properties", "").split()
            ]
            if len(cover_items) != 1:
                raise RuntimeError("EPUB không khai báo đúng một ảnh bìa.")
            cover_file = (Path(opf_dir) / cover_items[0]["href"]).as_posix()
            cover_page = next(
                (
                    item_id
                    for item_id, attrs in manifest.items()
                    if Path(attrs.get("href", "")).name == "cover.xhtml"
                ),
                None,
            )
            spine_ids = {
                node.attrib.get("idref", "")
                for node in opf.iter()
                if node.tag.rsplit("}", 1)[-1] == "itemref"
            }
            cover_page_path = (
                (Path(opf_dir) / manifest[cover_page]["href"]).as_posix()
                if cover_page
                else ""
            )
            if cover_file not in names or cover_page_path not in names:
                raise RuntimeError("EPUB thiếu ảnh bìa hoặc trang bìa.")
            if cover_page not in spine_ids:
                raise RuntimeError("Trang bìa không có trong thứ tự đọc EPUB.")


def _group_blocks_into_chapters(
    blocks: list[DocumentBlock],
    lang_code: str,
    fallback_title: str,
    max_blocks_per_file: int = 240,
    book_title: str = "",
    pub_title: str = "",
    book_author: str = "",
    publisher_toc: list[dict] | None = None,
    source_blocks: list[DocumentBlock] | None = None,
    preferred_frontmatter_title: str = "",
    pub_last_position: int | None = None,
) -> list[tuple[str, list[DocumentBlock], bool]]:
    """Return (title, blocks, include_in_toc) tuples for EPUB XHTML generation."""
    logical_chapters = group_blocks_into_chapters(
        blocks=blocks,
        lang_code=lang_code,
        fallback_title=fallback_title,
        book_title=book_title,
        pub_title=pub_title,
        book_author=book_author,
        publisher_toc=publisher_toc,
        source_blocks=source_blocks,
        preferred_frontmatter_title=preferred_frontmatter_title,
        pub_last_position=pub_last_position,
    )

    # Split huge chapters into manageable XHTML files for Kindle E-Ink smoothness,
    # keeping only the first part in the visible EPUB Table of Contents.
    final_chapters: list[tuple[str, list[DocumentBlock], bool]] = []
    for title, ch_blocks in logical_chapters:
        if len(ch_blocks) <= max_blocks_per_file:
            final_chapters.append((title, ch_blocks, True))
        else:
            for idx in range(0, len(ch_blocks), max_blocks_per_file):
                part_num = (idx // max_blocks_per_file) + 1
                part_title = title if part_num == 1 else f"{title} ({part_num})"
                final_chapters.append(
                    (part_title, ch_blocks[idx : idx + max_blocks_per_file], part_num == 1)
                )

    return final_chapters


def resolve_book_title_author(
    workspace: BookWorkspace,
    title_override: str | None = None,
    author_override: str | None = None,
) -> tuple[BookMetadata, str, str]:
    """Resolve effective book title and author, falling back to publisher metadata."""
    meta = workspace.load_metadata()
    book_title = (title_override or meta.title or workspace.book_id).strip()
    book_author = (author_override or meta.author or "Unknown").strip()

    pub_meta_path = workspace.cache_dir / "publisher_meta.json"
    if pub_meta_path.is_file():
        try:
            pub_meta = json.loads(pub_meta_path.read_text(encoding="utf-8"))
            pub_title = str(pub_meta.get("title") or "").strip()
            pub_author = str(pub_meta.get("author") or "").strip()
            low_title = book_title.lower()
            is_placeholder_title = (
                not low_title
                or low_title == workspace.book_id.lower()
                or low_title == "sách kindle mới"
                or low_title.startswith(("asin-", "kindle-"))
            )
            if not title_override and pub_title and is_placeholder_title:
                book_title = pub_title
            if not author_override and pub_author and book_author in ("", "Unknown", "Kindle"):
                book_author = pub_author
        except Exception:
            pass
    return meta, book_title, book_author


def build_epub_file(
    workspace: BookWorkspace,
    mode: OutputMode = "original",
    target_lang: str = "vi",
    title_override: str | None = None,
    author_override: str | None = None,
    output_path: Path | None = None,
    translated_doc_override: Path | None = None,
) -> Path:
    meta, book_title, book_author = resolve_book_title_author(
        workspace, title_override=title_override, author_override=author_override
    )

    if meta.source_type == "autopilot":
        is_placeholder_title = book_title.lower() in {
            workspace.book_id.lower(),
            meta.asin.lower(),
        } or book_title.lower().startswith("asin-")
        if is_placeholder_title:
            raise RuntimeError(
                "Chưa xác định được tên sách. Hãy kiểm tra hoặc sửa metadata trước khi xuất EPUB."
            )
        if not book_author or book_author.lower() in {"unknown", "kindle"}:
            raise RuntimeError(
                "Chưa xác định được tác giả. Hãy kiểm tra hoặc sửa metadata trước khi xuất EPUB."
            )

    toc_source_blocks: list[DocumentBlock] | None = None
    translated_title = ""
    original_manifest_extra: dict[str, object] = {}
    if mode == "translated":
        tr_path = translated_doc_override or workspace.translated_doc_path(target_lang)
        if not tr_path.exists():
            raise RuntimeError(
                f"Chưa có bản dịch '{target_lang}' ({tr_path.name}). Hãy chạy bước Dịch trước."
            )
        tr_doc = TranslatedDocument.model_validate(
            json.loads(tr_path.read_text(encoding="utf-8"))
        )
        translated_title = (
            tr_doc.translated_title.strip()
            if tr_doc.source_book_title.strip() == meta.title.strip()
            else ""
        )
        if translated_title and not title_override:
            book_title = translated_title
        source_fingerprint = tr_doc.source_fingerprint
        source_version_id = tr_doc.source_version_id
        if source_version_id:
            try:
                source_doc = workspace.load_source_version(source_version_id)
            except (FileNotFoundError, ValueError) as exc:
                raise RuntimeError(
                    "Không còn tìm thấy phiên bản nguồn đã dùng cho bản dịch. Hãy chọn nguồn khác và dịch lại."
                ) from exc
            current_source_fingerprint = document_fingerprint(source_doc.blocks)
            if tr_doc.source_fingerprint != current_source_fingerprint:
                raise RuntimeError("Nội dung phiên bản nguồn đã thay đổi. Hãy dịch lại từ nguồn đã chọn.")
            source_fingerprint = current_source_fingerprint
            toc_source_blocks = source_doc.blocks
        elif workspace.merged_path.is_file():
            source_doc = MergedDocument.model_validate(
                json.loads(workspace.merged_path.read_text(encoding="utf-8"))
            )
            current_source_fingerprint = document_fingerprint(source_doc.blocks)
            if (
                source_doc.content_fingerprint
                and source_doc.content_fingerprint != current_source_fingerprint
            ):
                raise RuntimeError(
                    "Fingerprint dữ liệu OCR không khớp. Hãy chạy lại bước OCR trước khi xuất EPUB."
                )
            if source_doc.content_fingerprint and not tr_doc.source_fingerprint:
                raise RuntimeError(
                    "Bản dịch chưa lưu phiên bản dữ liệu OCR. Hãy dịch lại trước khi xuất EPUB."
                )
            if tr_doc.source_fingerprint and tr_doc.source_fingerprint != current_source_fingerprint:
                raise RuntimeError(
                    "Bản dịch không khớp với dữ liệu OCR hiện tại. Hãy dịch lại trước khi xuất EPUB."
                )
            source_fingerprint = current_source_fingerprint
            toc_source_blocks = source_doc.blocks
        blocks = tr_doc.blocks
        lang_code = sanitize_bcp47(tr_doc.target_language or target_lang)
        cover_rel = tr_doc.cover_rel_path
        source_format = tr_doc.source_format
        suffix_tag = lang_code
    else:
        if not workspace.merged_path.exists():
            raise RuntimeError(
                "Chưa có dữ liệu OCR đã hợp nhất (merged.json). Hãy chạy bước OCR trước."
            )
        m_doc = MergedDocument.model_validate(
            json.loads(workspace.merged_path.read_text(encoding="utf-8"))
        )
        blocks = m_doc.blocks
        source_fingerprint = document_fingerprint(m_doc.blocks)
        if m_doc.content_fingerprint and m_doc.content_fingerprint != source_fingerprint:
            raise RuntimeError(
                "Fingerprint dữ liệu OCR không khớp. Hãy chạy lại bước OCR trước khi xuất EPUB."
            )
        lang_code = sanitize_bcp47(m_doc.detected_language)
        cover_rel = m_doc.cover_rel_path
        source_format = m_doc.source_format
        source_version_id = m_doc.source_version_id or f"ocr-{source_fingerprint[:16]}"
        suffix_tag = f"original-{lang_code}"
        ocr_summary = (
            workspace.summarize_ocr_models()
            if not m_doc.ocr_model
            else {
                "provider": m_doc.ocr_provider,
                "model": m_doc.ocr_model,
                "models": m_doc.ocr_models,
            }
        )
        original_manifest_extra = {
            "ocr_provider": str(ocr_summary.get("provider") or m_doc.ocr_provider or ""),
            "ocr_model": str(ocr_summary.get("model") or m_doc.ocr_model or ""),
            "ocr_models": list(ocr_summary.get("models") or m_doc.ocr_models or []),
            "source_label": m_doc.source_label
            or (
                "Markdown"
                if source_format == "markdown"
                else "EPUB"
                if source_format == "epub"
                else "OCR"
            ),
            "created_at": utc_now_iso(),
        }

    if not blocks:
        raise RuntimeError("Không có nội dung văn bản hay hình ảnh nào để đóng gói EPUB.")

    book = epub.EpubBook()
    book.set_identifier(f"urn:uuid:{uuid.uuid4()}")
    book.set_title(XML_CONTROL_CHARS_RE.sub("", book_title))
    book.set_language(lang_code)
    book.add_author(XML_CONTROL_CHARS_RE.sub("", book_author))

    # Attach Cover if present
    cover_file = workspace.cover_path()
    cover_page = None
    if not cover_file or not cover_file.is_file():
        raise RuntimeError("Chưa có ảnh bìa. Hãy chọn ảnh trong Đọc thử trước khi xuất EPUB.")
    cover_href = "images/cover.jpg"
    book.set_cover(cover_href, cover_file.read_bytes(), create_page=False)
    cover_page = epub.EpubCoverHtml(
        image_name=cover_href,
        title=XML_CONTROL_CHARS_RE.sub("", book_title),
    )
    book.add_item(cover_page)

    # Stylesheet added cleanly via ebooklib item mechanism (no duplicate <link>)
    nav_css = epub.EpubItem(
        uid="style_main",
        file_name="style/main.css",
        media_type="text/css",
        content=EPUB_CSS.encode("utf-8"),
    )
    book.add_item(nav_css)

    # Register embedded illustrations once
    added_images: dict[str, str] = {}
    img_seq = 1
    for blk in blocks:
        if blk.type == "illustration" and blk.image_rel_path:
            src_img = workspace.root / blk.image_rel_path
            if src_img.is_file() and blk.image_rel_path not in added_images:
                epub_img_name = f"images/{src_img.name}"
                img_item = epub.EpubImage(
                    uid=f"img_{img_seq:04d}",
                    file_name=epub_img_name,
                    media_type="image/jpeg",
                    content=src_img.read_bytes(),
                )
                book.add_item(img_item)
                added_images[blk.image_rel_path] = epub_img_name
                img_seq += 1

    toc_ctx = load_book_toc_context(workspace)
    chapters_grouped = _group_blocks_into_chapters(
        blocks=blocks,
        lang_code=lang_code,
        fallback_title=book_title,
        book_title=book_title,
        pub_title=toc_ctx["pub_title"],
        book_author=book_author,
        publisher_toc=toc_ctx["publisher_toc"],
        source_blocks=(toc_source_blocks or toc_ctx["source_blocks"])
        if mode == "translated"
        else None,
        preferred_frontmatter_title=translated_title,
        pub_last_position=toc_ctx.get("pub_last_position"),
    )

    chapter_items: list[epub.EpubHtml] = []
    toc_links: list[epub.Link] = []

    for idx, (ch_title, ch_blocks, include_in_toc) in enumerate(chapters_grouped, start=1):
        safe_ch_title = XML_CONTROL_CHARS_RE.sub("", ch_title).strip() or f"Chapter {idx}"
        file_name = f"chap_{idx:03d}.xhtml"
        uid = f"chap_{idx:03d}"

        html_parts: list[str] = [f'<div lang="{lang_code}" xml:lang="{lang_code}">']
        has_top_heading = (
            bool(ch_blocks)
            and ch_blocks[0].type == "heading"
            and ch_blocks[0].text.strip() == ch_title.strip()
        )
        if not has_top_heading:
            html_parts.append(
                f'<h1 lang="{lang_code}" xml:lang="{lang_code}">{escape_xhtml(safe_ch_title)}</h1>'
            )

        for blk in ch_blocks:
            if blk.type == "heading":
                tag = f"h{blk.level if blk.level in (1, 2, 3) else 2}"
                text_html = render_markdown_inline(blk.text) if source_format == "markdown" else escape_xhtml(blk.text)
                html_parts.append(
                    f'<{tag} lang="{lang_code}" xml:lang="{lang_code}">{text_html}</{tag}>'
                )
            elif blk.type == "paragraph":
                text_html = render_markdown_inline(blk.text) if source_format == "markdown" else escape_xhtml(blk.text)
                html_parts.append(
                    f'<p class="prose" lang="{lang_code}" xml:lang="{lang_code}">{text_html}</p>'
                )
            elif blk.type == "illustration" and blk.image_rel_path in added_images:
                img_href = escape_xhtml(added_images[blk.image_rel_path])
                alt_txt = escape_xhtml(blk.text or safe_ch_title)
                cap_html = (
                    f'<figcaption lang="{lang_code}" xml:lang="{lang_code}">{escape_xhtml(blk.text)}</figcaption>'
                    if blk.text.strip()
                    else ""
                )
                html_parts.append(
                    f'<figure class="illustration"><img src="{img_href}" alt="{alt_txt}"/>{cap_html}</figure>'
                )
            elif blk.type == "table" and blk.table_rows:
                if blk.text.strip():
                    caption_html = render_markdown_inline(blk.text) if source_format == "markdown" else escape_xhtml(blk.text)
                    html_parts.append(
                        f'<p class="table-caption" lang="{lang_code}" xml:lang="{lang_code}">{caption_html}</p>'
                    )
                rows_html: list[str] = ['<table class="book-table">']
                for r_i, row in enumerate(blk.table_rows):
                    cell_tag = "th" if r_i == 0 and len(blk.table_rows) > 1 else "td"
                    cells = "".join(
                        f'<{cell_tag} lang="{lang_code}" xml:lang="{lang_code}">{render_markdown_inline(cell) if source_format == "markdown" else escape_xhtml(cell)}</{cell_tag}>'
                        for cell in row
                    )
                    rows_html.append(f"<tr>{cells}</tr>")
                rows_html.append("</table>")
                html_parts.append("".join(rows_html))

        if len(html_parts) == 1:
            html_parts.append(f"<p>{escape_xhtml(safe_ch_title)}</p>")
        html_parts.append("</div>")

        chap = epub.EpubHtml(
            uid=uid,
            title=safe_ch_title,
            file_name=file_name,
            lang=lang_code,
        )
        chap.content = "\n".join(html_parts).encode("utf-8")
        chap.add_item(nav_css)
        book.add_item(chap)

        chapter_items.append(chap)
        if include_in_toc:
            toc_links.append(epub.Link(file_name, safe_ch_title, uid))

    book.toc = tuple(toc_links)
    book.add_item(epub.EpubNcx())
    nav_page = epub.EpubNav()
    nav_page.add_item(nav_css)
    book.add_item(nav_page)
    book.spine = ["nav", *([cover_page] if cover_page else []), *chapter_items]

    workspace.exports_dir.mkdir(parents=True, exist_ok=True)
    if output_path is None:
        base_name = slugify(book_title, fallback=workspace.book_id)
        output_path = workspace.exports_dir / f"{base_name}_{suffix_tag}.epub"
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    temp_path = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        epub.write_epub(str(temp_path), book, {"raise_exceptions": True})
        _validate_epub_package(
            temp_path,
            bool(cover_file),
            XML_CONTROL_CHARS_RE.sub("", book_title),
            XML_CONTROL_CHARS_RE.sub("", book_author),
        )
        os.replace(temp_path, output_path)
        cover_fingerprint = hashlib.sha256(cover_file.read_bytes()).hexdigest()
        atomic_write_json(
            output_path.with_suffix(".json"),
            {
                "source_fingerprint": source_fingerprint,
                "source_version_id": source_version_id,
                "cover_fingerprint": cover_fingerprint,
                "edition_fingerprint": document_fingerprint(blocks),
                "title": book_title,
                "author": book_author,
                "mode": mode,
                "language": lang_code,
                **original_manifest_extra,
            },
        )
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return output_path
