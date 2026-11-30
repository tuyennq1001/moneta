from __future__ import annotations

import re

from .models import DocumentBlock, MergedDocument
from .storage import document_fingerprint

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_TABLE_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$"
)


def _table_cells(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for char in value:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    cells.append("".join(current).strip())
    return cells


def parse_markdown_source(
    markdown: str,
    book_id: str,
    language: str,
    cover_rel_path: str = "",
) -> MergedDocument:
    lines = (markdown or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[DocumentBlock] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        text = "\n".join(line.rstrip() for line in paragraph).strip()
        paragraph.clear()
        if text:
            blocks.append(
                DocumentBlock(
                    id=f"b{len(blocks) + 1:05d}",
                    type="paragraph",
                    text=text,
                )
            )

    index = 0
    while index < len(lines):
        line = lines[index]
        heading = _HEADING_RE.match(line.strip())
        if heading:
            flush_paragraph()
            blocks.append(
                DocumentBlock(
                    id=f"b{len(blocks) + 1:05d}",
                    type="heading",
                    level=len(heading.group(1)),
                    text=heading.group(2).strip(),
                )
            )
            index += 1
            continue

        if (
            index + 1 < len(lines)
            and "|" in line
            and _TABLE_SEPARATOR_RE.match(lines[index + 1])
        ):
            flush_paragraph()
            rows = [_table_cells(line)]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_table_cells(lines[index]))
                index += 1
            width = max((len(row) for row in rows), default=0)
            normalized_rows = [row + [""] * (width - len(row)) for row in rows]
            blocks.append(
                DocumentBlock(
                    id=f"b{len(blocks) + 1:05d}",
                    type="table",
                    table_rows=normalized_rows,
                )
            )
            continue

        if not line.strip():
            flush_paragraph()
        else:
            paragraph.append(line)
        index += 1

    flush_paragraph()
    if not blocks:
        raise ValueError("File Markdown không có nội dung để dịch.")
    return MergedDocument(
        book_id=book_id,
        detected_language=language,
        cover_rel_path=cover_rel_path,
        content_fingerprint=document_fingerprint(blocks),
        source_format="markdown",
        total_pages=0,
        blocks=blocks,
    )
