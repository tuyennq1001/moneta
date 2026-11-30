from __future__ import annotations

import html
import json
import re
import uuid
from pathlib import Path

from ebooklib import epub

from .models import DocumentBlock, MergedDocument, OutputMode, TranslatedDocument
from .storage import BookWorkspace, slugify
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
    "chinese": "zh",
    "korean": "ko",
    "french": "fr",
    "german": "de",
}

DEFAULT_INTRO_TITLES = {
    "vi": "Mở đầu",
    "en": "Introduction",
    "ja": "はじめに",
    "zh": "前言",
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


def build_epub_file(
    workspace: BookWorkspace,
    mode: OutputMode = "original",
    target_lang: str = "vi",
    title_override: str | None = None,
    author_override: str | None = None,
    output_path: Path | None = None,
    translated_doc_override: Path | None = None,
) -> Path:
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

    if mode == "translated":
        tr_path = translated_doc_override or workspace.translated_doc_path(target_lang)
        if not tr_path.exists():
            raise RuntimeError(
                f"Chưa có bản dịch '{target_lang}' ({tr_path.name}). Hãy chạy bước Dịch trước."
            )
        tr_doc = TranslatedDocument.model_validate(
            json.loads(tr_path.read_text(encoding="utf-8"))
        )
        blocks = tr_doc.blocks
        lang_code = sanitize_bcp47(tr_doc.target_language or target_lang)
        cover_rel = tr_doc.cover_rel_path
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
        lang_code = sanitize_bcp47(m_doc.detected_language)
        cover_rel = m_doc.cover_rel_path
        suffix_tag = f"original-{lang_code}"

    if not blocks:
        raise RuntimeError("Không có nội dung văn bản hay hình ảnh nào để đóng gói EPUB.")

    book = epub.EpubBook()
    book.set_identifier(f"urn:uuid:{uuid.uuid4()}")
    book.set_title(XML_CONTROL_CHARS_RE.sub("", book_title))
    book.set_language(lang_code)
    book.add_author(XML_CONTROL_CHARS_RE.sub("", book_author))

    # Attach Cover if present
    custom_cover = workspace.assets_dir / "custom_cover.jpg"
    cover_file = custom_cover if custom_cover.exists() else (workspace.root / cover_rel if cover_rel else None)
    if cover_file and cover_file.is_file():
        book.set_cover("images/cover.jpg", cover_file.read_bytes(), create_page=False)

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
        source_blocks=toc_ctx["source_blocks"] if mode == "translated" else None,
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
                html_parts.append(
                    f'<{tag} lang="{lang_code}" xml:lang="{lang_code}">{escape_xhtml(blk.text)}</{tag}>'
                )
            elif blk.type == "paragraph":
                html_parts.append(
                    f'<p class="prose" lang="{lang_code}" xml:lang="{lang_code}">{escape_xhtml(blk.text)}</p>'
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
                    html_parts.append(
                        f'<p class="table-caption" lang="{lang_code}" xml:lang="{lang_code}">{escape_xhtml(blk.text)}</p>'
                    )
                rows_html: list[str] = ['<table class="book-table">']
                for r_i, row in enumerate(blk.table_rows):
                    cell_tag = "th" if r_i == 0 and len(blk.table_rows) > 1 else "td"
                    cells = "".join(
                        f'<{cell_tag} lang="{lang_code}" xml:lang="{lang_code}">{escape_xhtml(cell)}</{cell_tag}>'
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
    book.spine = ["nav", *chapter_items]

    workspace.exports_dir.mkdir(parents=True, exist_ok=True)
    if output_path is None:
        base_name = slugify(book_title, fallback=workspace.book_id)
        output_path = workspace.exports_dir / f"{base_name}_{suffix_tag}.epub"
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    epub.write_epub(str(output_path), book, {})
    return output_path
