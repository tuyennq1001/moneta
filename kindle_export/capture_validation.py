from __future__ import annotations

import json
import re
import threading
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any


_CHAPTER_LABEL_RE = re.compile(
    r"(?:\bchapter\s*[0-9ivxlcdm]+\b|\bchương\s*[0-9ivxlcdm]+\b|"
    r"第\s*[0-9０-９一二三四五六七八九十百]+\s*[章节部]|"
    r"第[一二三四五六七八九十百]+章|序章)",
    re.IGNORECASE,
)
_STANDALONE_CHAPTER_RE = re.compile(
    r"(?:第\s*[0-9０-９一二三四五六七八九十百]+\s*[章节部]|"
    r"chapter\s+[0-9ivxlcdm]+|part\s+[0-9ivxlcdm]+)",
    re.IGNORECASE,
)
_FILE_VALIDATION_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_FILE_VALIDATION_CACHE_LOCK = threading.Lock()


def _norm(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)


def _flatten_toc(toc: list[Any]) -> list[str]:
    labels: list[str] = []

    def visit(entries: list[Any]) -> None:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get("label") or "").strip()
            if label:
                labels.append(label)
            children = entry.get("entries")
            if isinstance(children, list):
                visit(children)

    visit(toc)
    return labels


def _matches_heading(label: str, heading: str) -> bool:
    expected = _norm(label)
    actual = _norm(heading)
    if not expected or not actual:
        return False
    if expected == actual or expected in actual or actual in expected:
        return min(len(expected), len(actual)) / max(len(expected), len(actual)) >= 0.45

    # TOC labels often carry the chapter prefix while OCR omits it from the heading.
    expected_no_prefix = _CHAPTER_LABEL_RE.sub("", label, count=1)
    actual_no_prefix = _CHAPTER_LABEL_RE.sub("", heading, count=1)
    expected = _norm(expected_no_prefix)
    actual = _norm(actual_no_prefix)
    if not expected or not actual:
        return False
    if expected == actual or expected in actual or actual in expected:
        return min(len(expected), len(actual)) / max(len(expected), len(actual)) >= 0.45
    return SequenceMatcher(None, expected, actual, autojunk=False).ratio() >= 0.9


def validate_capture_coverage(
    publisher_meta: dict[str, Any], merged_document: dict[str, Any]
) -> dict[str, Any]:
    """Check that chapter headings near the start of the publisher TOC exist in OCR."""
    toc = publisher_meta.get("toc")
    blocks = merged_document.get("blocks")
    if not isinstance(toc, list) or not isinstance(blocks, list):
        return {"status": "unknown", "missing_sections": []}

    chapter_labels: list[str] = []
    seen: set[str] = set()
    for label in _flatten_toc(toc):
        if not _CHAPTER_LABEL_RE.search(label):
            continue
        key = _norm(label)
        if key and key not in seen:
            seen.add(key)
            chapter_labels.append(label)
    if not chapter_labels:
        return {"status": "unknown", "missing_sections": []}

    headings: list[str] = []
    for idx, block in enumerate(blocks):
        if not isinstance(block, dict) or block.get("type") != "heading":
            continue
        heading = str(block.get("text") or "").strip()
        if not heading:
            continue
        headings.append(heading)
        if not _STANDALONE_CHAPTER_RE.fullmatch(
            unicodedata.normalize("NFKC", heading).strip()
        ):
            continue
        if idx + 1 >= len(blocks) or not isinstance(blocks[idx + 1], dict):
            continue
        following = blocks[idx + 1]
        following_text = str(following.get("text") or "").strip()
        if following.get("type") == "paragraph" and 0 < len(following_text) <= 180:
            headings.append(f"{heading} {following_text}")
    if not headings:
        return {"status": "unknown", "missing_sections": []}

    matched_indexes: list[int] = []
    missing_before_last_match: list[str] = []
    for label in chapter_labels:
        matching_indexes = [
            idx for idx, heading in enumerate(headings) if _matches_heading(label, heading)
        ]
        matched_indexes.append(matching_indexes[0] if matching_indexes else -1)

    last_match = max((idx for idx in matched_indexes if idx >= 0), default=-1)
    if last_match < 0:
        return {"status": "unknown", "missing_sections": []}

    later_chapter_was_found = False
    for label, idx in reversed(list(zip(chapter_labels, matched_indexes))):
        if idx >= 0:
            later_chapter_was_found = True
        elif later_chapter_was_found:
            # An absent final chapter may be an OCR heading mismatch. Earlier gaps
            # followed by later chapters are strong evidence of a partial capture.
            missing_before_last_match.append(label)
    missing_before_last_match.reverse()

    if missing_before_last_match:
        return {
            "status": "incomplete",
            "missing_sections": missing_before_last_match,
        }
    return {"status": "verified", "missing_sections": []}


def validate_capture_files(merged_path: Path, publisher_meta_path: Path) -> dict[str, Any]:
    try:
        merged_stat = merged_path.stat()
        publisher_stat = publisher_meta_path.stat()
    except OSError:
        return {"status": "unknown", "missing_sections": []}
    key = (
        str(merged_path),
        merged_stat.st_ino,
        merged_stat.st_mtime_ns,
        merged_stat.st_size,
        str(publisher_meta_path),
        publisher_stat.st_ino,
        publisher_stat.st_mtime_ns,
        publisher_stat.st_size,
    )
    with _FILE_VALIDATION_CACHE_LOCK:
        cached = _FILE_VALIDATION_CACHE.get(key)
    if cached is not None:
        return dict(cached)

    try:
        merged = json.loads(merged_path.read_text(encoding="utf-8"))
        publisher = json.loads(publisher_meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "unknown", "missing_sections": []}
    if not isinstance(merged, dict) or not isinstance(publisher, dict):
        return {"status": "unknown", "missing_sections": []}
    result = validate_capture_coverage(publisher, merged)
    with _FILE_VALIDATION_CACHE_LOCK:
        if len(_FILE_VALIDATION_CACHE) > 512:
            _FILE_VALIDATION_CACHE.clear()
        _FILE_VALIDATION_CACHE[key] = result
    return dict(result)
