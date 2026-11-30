from __future__ import annotations

import hashlib
import mimetypes
import os
import posixpath
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from ebooklib import ITEM_DOCUMENT, epub

from .models import DocumentBlock, MergedDocument


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _text(element: ElementTree.Element) -> str:
    text = "".join(element.itertext())
    return re.sub(r"[\t\r\n ]+", " ", text).strip()


def _write_asset(data: bytes, assets_dir: Path, workspace_root: Path, media_type: str) -> str:
    digest = hashlib.sha256(data).hexdigest()
    suffix = mimetypes.guess_extension(media_type or "") or ".bin"
    if suffix == ".jpe":
        suffix = ".jpg"
    suffix = suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
        suffix = ".bin"
    target = assets_dir / f"epub-source-{digest[:20]}{suffix}"
    if not target.is_file():
        assets_dir.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=assets_dir)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
    return target.relative_to(workspace_root).as_posix()


def parse_epub_source(
    epub_path: Path,
    *,
    book_id: str,
    assets_dir: Path,
    workspace_root: Path,
    language_hint: str = "",
    total_pages: int = 0,
) -> MergedDocument:
    """Read translatable content from a generated EPUB without consulting OCR files."""
    book = epub.read_epub(str(epub_path), options={"ignore_ncx": True})
    items_by_name = {
        posixpath.normpath(item.get_name()): item for item in book.get_items()
    }
    blocks: list[DocumentBlock] = []
    block_number = 0

    def append_block(block_type: str, **values: object) -> None:
        nonlocal block_number
        block_number += 1
        blocks.append(
            DocumentBlock(id=f"epub-{block_number:06d}", type=block_type, **values)
        )

    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ITEM_DOCUMENT:
            continue
        name = posixpath.normpath(item.get_name())
        if posixpath.basename(name).lower() in {"nav.xhtml", "cover.xhtml"}:
            continue
        try:
            root = ElementTree.fromstring(item.get_content())
        except ElementTree.ParseError:
            continue
        body = next((node for node in root.iter() if _local_name(node.tag) == "body"), None)
        if body is None:
            continue
        wrapper = next(
            (node for node in body if _local_name(node.tag) == "div"),
            body,
        )
        pending_caption = ""
        for node in wrapper:
            tag = _local_name(node.tag)
            text = _text(node)
            if tag in {"h1", "h2", "h3"} and text:
                append_block("heading", level=int(tag[1]), text=text)
            elif tag == "p" and "table-caption" in node.attrib.get("class", "").split():
                pending_caption = text
            elif tag == "p" and text:
                append_block("paragraph", text=text)
            elif tag == "table":
                rows = []
                for row in node.iter():
                    if _local_name(row.tag) != "tr":
                        continue
                    cells = [
                        _text(cell)
                        for cell in row
                        if _local_name(cell.tag) in {"th", "td"}
                    ]
                    if cells:
                        rows.append(cells)
                if rows:
                    append_block("table", text=pending_caption, table_rows=rows)
                pending_caption = ""
            elif tag == "figure":
                caption = next(
                    (_text(child) for child in node if _local_name(child.tag) == "figcaption"),
                    "",
                )
                image_rel_path = ""
                image_node = next(
                    (child for child in node.iter() if _local_name(child.tag) == "img"),
                    None,
                )
                if image_node is not None:
                    source = image_node.attrib.get("src", "").strip()
                    source = unquote(urlsplit(source).path)
                    image_name = posixpath.normpath(
                        posixpath.join(posixpath.dirname(name), source)
                    )
                    image_item = items_by_name.get(image_name)
                    if image_item is not None:
                        image_rel_path = _write_asset(
                            image_item.get_content(),
                            assets_dir,
                            workspace_root,
                            getattr(image_item, "media_type", ""),
                        )
                if caption or image_rel_path:
                    append_block(
                        "illustration",
                        text=caption,
                        image_rel_path=image_rel_path,
                    )
            elif tag == "p" and not text and pending_caption:
                pending_caption = ""

    if not blocks:
        raise ValueError(f"EPUB không có nội dung văn bản để dịch: {epub_path.name}")

    language = language_hint.strip()
    if not language:
        metadata = book.get_metadata("DC", "language")
        language = str(metadata[0][0]) if metadata else "ja"
    return MergedDocument(
        book_id=book_id,
        detected_language=language,
        total_pages=max(0, int(total_pages)),
        merged_sentence_count=sum(
            1 for block in blocks if block.type == "paragraph" and block.text
        ),
        blocks=blocks,
        source_format="epub",
    )
