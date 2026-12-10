from __future__ import annotations

import json
import re
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from .epub_builder import resolve_book_title_author, sanitize_bcp47
from .models import DocumentBlock, MergedDocument, OutputMode, TranslatedDocument, utc_now_iso
from .storage import BookWorkspace, document_fingerprint, slugify
from .toc_utils import group_blocks_into_chapters, load_book_toc_context

_TOC_HEADINGS = {
    "vi": "Mục lục",
    "ja": "目次",
    "en": "Table of Contents",
}


def _yaml_scalar(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _markdown_heading_slug(title: str, used: dict[str, int]) -> str:
    cleaned = re.sub(r"[`*_~]", "", title.strip().lower())
    cleaned = re.sub(r"\s+", "-", cleaned)
    slug = "".join(ch for ch in cleaned if ch == "-" or ch.isalnum() or ch == "_")
    slug = slug.strip("-") or "section"
    count = used.get(slug, 0)
    used[slug] = count + 1
    return slug if count == 0 else f"{slug}-{count}"


def _escape_table_cell(text: str) -> str:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    normalized = normalized.replace("|", "\\|").replace("\n", "<br>")
    return normalized


def _render_gfm_table(rows: list[list[str]]) -> str:
    width = max((len(row) for row in rows), default=0)
    if width == 0:
        return ""
    padded = [list(row) + [""] * (width - len(row)) for row in rows]
    header = "| " + " | ".join(_escape_table_cell(cell) for cell in padded[0]) + " |"
    separator = "| " + " | ".join("---" for _ in range(width)) + " |"
    body = [
        "| " + " | ".join(_escape_table_cell(cell) for cell in row) + " |"
        for row in padded[1:]
    ]
    return "\n".join([header, separator, *body])


def _resolve_completed_original(
    workspace: BookWorkspace, source_version_id: str = ""
) -> tuple[MergedDocument, dict[str, str]]:
    """Load a completed original document, rejecting incomplete OCR/capture states."""
    if source_version_id:
        versions = {
            str(entry.get("source_version_id") or ""): entry
            for entry in workspace.list_source_versions()
        }
        doc = workspace.load_source_version(source_version_id)
        entry = versions.get(source_version_id, {})
        is_complete = bool(entry.get("is_complete")) if entry else doc.source_format in {"markdown", "epub"}
        if not is_complete:
            raise RuntimeError("Phiên bản nguồn này chưa hoàn thành OCR.")
        return doc, {
            "provider": doc.ocr_provider,
            "model": doc.ocr_model,
            "source_label": doc.source_label,
            "created_at": doc.created_at,
        }

    if not workspace.merged_path.is_file():
        raise FileNotFoundError("Chưa có dữ liệu OCR đã hợp nhất (merged.json).")

    doc = MergedDocument.model_validate(
        json.loads(workspace.merged_path.read_text(encoding="utf-8"))
    )
    fingerprint = document_fingerprint(doc.blocks)
    if doc.content_fingerprint and doc.content_fingerprint != fingerprint:
        raise RuntimeError("Fingerprint dữ liệu OCR không khớp. Hãy chạy lại bước OCR.")

    if doc.source_format not in {"markdown", "epub"}:
        summary = workspace.status_summary()
        page_count = int(summary.get("page_count") or 0)
        ocr_done_count = int(summary.get("ocr_done_count") or 0)
        if page_count and ocr_done_count < page_count:
            raise RuntimeError("OCR chưa hoàn tất cho tất cả các trang.")
        orig_ready = bool(summary.get("editions", {}).get("original", {}).get("ready"))
        if summary.get("capture_state") in ("partial", "incomplete", "unverified") and not orig_ready:
            raise RuntimeError("Bản gốc chưa hoàn thành.")

    summary_ocr = workspace.summarize_ocr_models() if not doc.ocr_model else {}
    return doc, {
        "provider": doc.ocr_provider or str(summary_ocr.get("provider") or ""),
        "model": doc.ocr_model or str(summary_ocr.get("model") or ""),
        "source_label": doc.source_label,
        "created_at": doc.created_at,
    }


def _resolve_completed_translation(
    workspace: BookWorkspace, target_lang: str, translation_id: str = ""
) -> tuple[TranslatedDocument, list[DocumentBlock] | None]:
    """Load a completed translated document and optional aligned source blocks."""
    lang = sanitize_bcp47(target_lang)
    tr_doc: TranslatedDocument | None = None

    if translation_id:
        candidates = [
            workspace.translation_version_document_path(lang, translation_id),
            workspace.translation_run_document_path(translation_id),
            workspace.translated_doc_path(lang),
        ]
        for candidate in candidates:
            if not candidate.is_file():
                continue
            try:
                loaded = TranslatedDocument.model_validate(
                    json.loads(candidate.read_text(encoding="utf-8"))
                )
            except Exception:
                continue
            if sanitize_bcp47(loaded.target_language) == lang and (
                candidate != workspace.translated_doc_path(lang)
                or loaded.translation_id == translation_id
            ):
                tr_doc = loaded
                break
        if tr_doc is None:
            raise FileNotFoundError(
                f"Không tìm thấy bản dịch hoàn chỉnh '{lang}' ({translation_id})."
            )
    else:
        tr_path = workspace.translated_doc_path(lang)
        if not tr_path.is_file():
            raise FileNotFoundError(f"Chưa có bản dịch hoàn chỉnh cho ngôn ngữ '{lang}'.")
        tr_doc = TranslatedDocument.model_validate(
            json.loads(tr_path.read_text(encoding="utf-8"))
        )

    toc_source_blocks: list[DocumentBlock] | None = None
    if tr_doc.source_version_id:
        try:
            toc_source_blocks = workspace.load_source_version(tr_doc.source_version_id).blocks
        except (FileNotFoundError, ValueError):
            toc_source_blocks = None
    elif workspace.merged_path.is_file():
        try:
            toc_source_blocks = MergedDocument.model_validate(
                json.loads(workspace.merged_path.read_text(encoding="utf-8"))
            ).blocks
        except Exception:
            toc_source_blocks = None

    return tr_doc, toc_source_blocks


def _collect_archive_assets(
    workspace: BookWorkspace, blocks: list[DocumentBlock]
) -> tuple[str, dict[str, str], list[tuple[str, bytes]]]:
    """Collect cover and illustration bytes under zip-relative `assets/` paths."""
    assets_to_write: list[tuple[str, bytes]] = []
    used_names: set[str] = set()

    def _register_file(src_path: Path) -> str:
        base_name = src_path.name
        candidate = base_name
        idx = 2
        while candidate in used_names:
            candidate = f"{src_path.stem}_{idx}{src_path.suffix}"
            idx += 1
        used_names.add(candidate)
        rel_path = f"assets/{candidate}"
        assets_to_write.append((rel_path, src_path.read_bytes()))
        return rel_path

    cover_zip_rel = ""
    cover_file = workspace.cover_path()
    if cover_file and cover_file.is_file():
        cover_zip_rel = _register_file(cover_file)

    illustration_map: dict[str, str] = {}
    for blk in blocks:
        if blk.type == "illustration" and blk.image_rel_path:
            if blk.image_rel_path in illustration_map:
                continue
            src_img = workspace.root / blk.image_rel_path
            if src_img.is_file():
                illustration_map[blk.image_rel_path] = _register_file(src_img)

    return cover_zip_rel, illustration_map, assets_to_write


def _render_block_markdown(
    blk: DocumentBlock,
    illustration_map: dict[str, str],
    force_chapter_h2: bool = False,
) -> str:
    if blk.type == "heading":
        heading_level = 2 if force_chapter_h2 else min(max(blk.level, 1) + 1, 6)
        heading_text = re.sub(r"\s+", " ", blk.text or "").strip()
        return f"{'#' * heading_level} {heading_text}" if heading_text else ""

    if blk.type == "paragraph":
        return (blk.text or "").strip()

    if blk.type == "illustration":
        caption = (blk.text or "").strip()
        img_rel = illustration_map.get(blk.image_rel_path, "")
        if img_rel:
            alt = re.sub(r"\s+", " ", caption or "Illustration").replace("[", "\\[").replace("]", "\\]")
            lines = [f"![{alt}]({img_rel})"]
            if caption:
                lines.append(f"*{caption}*")
            return "\n".join(lines)
        if caption:
            return f"*[Illustration: {caption}]*"
        return ""

    if blk.type == "table" and blk.table_rows:
        parts: list[str] = []
        caption = (blk.text or "").strip()
        if caption:
            parts.append(f"**{caption}**")
        table_md = _render_gfm_table(blk.table_rows)
        if table_md:
            parts.append(table_md)
        return "\n\n".join(parts)

    return ""


def build_markdown_archive(
    workspace: BookWorkspace,
    mode: OutputMode = "original",
    target_lang: str = "vi",
    translation_id: str = "",
    source_version_id: str = "",
    title_override: str | None = None,
    author_override: str | None = None,
) -> tuple[bytes, str]:
    """Build an in-memory `.zip` archive containing a single `.md` file and `assets/`."""
    meta, book_title, book_author = resolve_book_title_author(
        workspace, title_override=title_override, author_override=author_override
    )

    translated_title = ""
    toc_source_blocks: list[DocumentBlock] | None = None
    extra_frontmatter: list[tuple[str, str]] = []

    if mode == "translated":
        tr_doc, toc_source_blocks = _resolve_completed_translation(
            workspace, target_lang=target_lang, translation_id=translation_id
        )
        if tr_doc.source_book_title.strip() == meta.title.strip():
            translated_title = tr_doc.translated_title.strip()
        if translated_title and not title_override:
            book_title = translated_title
        blocks = tr_doc.blocks
        lang_code = sanitize_bcp47(tr_doc.target_language or target_lang)
        source_language = sanitize_bcp47(
            tr_doc.source_language or workspace.detect_source_language() or "ja"
        )
        source_format = tr_doc.source_format
        effective_tr_id = tr_doc.translation_id or translation_id
        suffix_tag = f"{lang_code}_{effective_tr_id}" if effective_tr_id else lang_code
        if tr_doc.provider:
            extra_frontmatter.append(("provider", tr_doc.provider))
        if tr_doc.model:
            extra_frontmatter.append(("model", tr_doc.model))
        style_label = tr_doc.translation_style_name or tr_doc.resolved_translation_style or tr_doc.translation_style
        if style_label:
            extra_frontmatter.append(("translation_style", style_label))
        if effective_tr_id:
            extra_frontmatter.append(("translation_id", effective_tr_id))
        created_at = tr_doc.created_at or utc_now_iso()
    else:
        orig_doc, orig_extra = _resolve_completed_original(
            workspace, source_version_id=source_version_id
        )
        blocks = orig_doc.blocks
        lang_code = sanitize_bcp47(orig_doc.detected_language)
        source_language = lang_code
        source_format = orig_doc.source_format
        effective_source_id = source_version_id or orig_doc.source_version_id
        suffix_tag = (
            f"original-{lang_code}_{effective_source_id}"
            if source_version_id
            else f"original-{lang_code}"
        )
        if orig_extra.get("provider"):
            extra_frontmatter.append(("provider", orig_extra["provider"]))
        if orig_extra.get("model"):
            extra_frontmatter.append(("model", orig_extra["model"]))
        if effective_source_id:
            extra_frontmatter.append(("source_version_id", effective_source_id))
        created_at = orig_extra.get("created_at") or utc_now_iso()

    if not blocks:
        raise RuntimeError("Không có nội dung văn bản hay hình ảnh nào để xuất Markdown.")

    cover_zip_rel, illustration_map, assets_to_write = _collect_archive_assets(workspace, blocks)

    toc_ctx = load_book_toc_context(workspace)
    chapters = group_blocks_into_chapters(
        blocks=blocks,
        lang_code=lang_code,
        fallback_title=book_title,
        book_title=book_title,
        pub_title=str(toc_ctx.get("pub_title") or ""),
        book_author=book_author,
        publisher_toc=toc_ctx.get("publisher_toc") or [],
        source_blocks=(toc_source_blocks or toc_ctx.get("source_blocks"))
        if mode == "translated"
        else None,
        preferred_frontmatter_title=translated_title,
        pub_last_position=toc_ctx.get("pub_last_position"),
    )

    frontmatter_items: list[tuple[str, str]] = [
        ("title", book_title),
        ("author", book_author),
        ("language", lang_code),
        ("source_language", source_language),
        ("mode", mode),
        ("book_id", workspace.book_id),
        ("source_format", source_format),
        *extra_frontmatter,
    ]
    if cover_zip_rel:
        frontmatter_items.append(("cover", cover_zip_rel))
    frontmatter_items.append(("created_at", created_at))

    md_sections: list[str] = [
        "\n".join(
            ["---", *(f"{key}: {_yaml_scalar(val)}" for key, val in frontmatter_items), "---"]
        )
    ]

    header_lines: list[str] = [f"# {book_title}"]
    if book_author and book_author.lower() not in {"unknown", "kindle"}:
        header_lines.append(f"*{book_author}*")
    if cover_zip_rel:
        alt_title = re.sub(r"\s+", " ", book_title).replace("[", "\\[").replace("]", "\\]")
        header_lines.append(f"![{alt_title}]({cover_zip_rel})")
    md_sections.append("\n\n".join(header_lines))

    used_slugs: dict[str, int] = {}
    _markdown_heading_slug(book_title, used_slugs)
    toc_heading_label = _TOC_HEADINGS.get(lang_code, _TOC_HEADINGS["en"])
    _markdown_heading_slug(toc_heading_label, used_slugs)

    chapter_entries: list[tuple[str, str, list[DocumentBlock]]] = []
    for idx, (ch_title, ch_blocks) in enumerate(chapters, start=1):
        safe_title = re.sub(r"\s+", " ", ch_title or "").strip() or f"Chapter {idx}"
        slug = _markdown_heading_slug(safe_title, used_slugs)
        chapter_entries.append((safe_title, slug, ch_blocks))

    if chapter_entries:
        toc_lines = [
            f"## {toc_heading_label}",
            "",
            *[f"- [{title}](#{slug})" for title, slug, _ in chapter_entries],
        ]
        md_sections.append("\n".join(toc_lines))

    for ch_title, _, ch_blocks in chapter_entries:
        ch_parts: list[str] = []
        has_top_heading = (
            bool(ch_blocks)
            and ch_blocks[0].type == "heading"
            and re.sub(r"\s+", " ", ch_blocks[0].text or "").strip() == ch_title
        )
        if not has_top_heading:
            ch_parts.append(f"## {ch_title}")

        for idx, blk in enumerate(ch_blocks):
            rendered = _render_block_markdown(
                blk,
                illustration_map,
                force_chapter_h2=(idx == 0 and has_top_heading),
            )
            if rendered:
                ch_parts.append(rendered)

        if ch_parts:
            md_sections.append("\n\n".join(ch_parts))

    markdown_text = "\n\n".join(md_sections).rstrip() + "\n"

    base_name = slugify(book_title, fallback=workspace.book_id)
    doc_stem = f"{base_name}_{suffix_tag}"
    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{doc_stem}.md", markdown_text.encode("utf-8"))
        for asset_rel, asset_bytes in assets_to_write:
            archive.writestr(asset_rel, asset_bytes)

    return zip_buffer.getvalue(), f"{doc_stem}.zip"
