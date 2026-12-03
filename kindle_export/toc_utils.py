from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .models import DocumentBlock, MergedDocument
from .storage import BookWorkspace

DEFAULT_INTRO_TITLES = {
    "vi": "Mở đầu",
    "en": "Introduction",
    "ja": "はじめに",
}

_PURE_NUMBER_OR_SYMBOL_RE = re.compile(
    r"^[\d０-９①-⑳零〇一二三四五六七八九十百\s\.\-–—\*※・\(\)（）\[\]【】:;：；/]+$"
)
_ROMAN_NUMERAL_RE = re.compile(r"^[IVXLCDMivxlcdm]{1,5}$")
_LEADING_NUM_PREFIX_RE = re.compile(
    r"^(?:序章\s*|(?:chapter|part|chương|chapitre|cap[ií]tulo|kapitel|capitolo|unit|lesson)\s*"
    r"[0-9ivxlcdm]+[\.．:：\-–—]?\s*|제\s*[0-9０-９]+\s*장\s*|"
    r"ch\.?\s*\d+\s*[\.\):：\-–—]\s*|\d+[\.\):：\-]\s*|\d{1,2}\s+|第\s*[\d０-９一二三四五六七八九十百〇零]+\s*[章節回部]\s*)",
    re.IGNORECASE,
)
_STANDALONE_CHAPTER_RE = re.compile(
    r"(?:第\s*[\d０-９一二三四五六七八九十百〇零]+\s*[章節回部]|"
    r"(?:chapter|part|chương|chapitre|cap[ií]tulo|kapitel|capitolo|unit|lesson)\s*"
    r"[0-9０-９ivxlcdm]+|제\s*[0-9０-９]+\s*장|序章|prologue)",
    re.IGNORECASE,
)
_CHAPTER_NUM_PREFIX_RE = re.compile(
    r"^(?:第\s*(?P<jp>[0-9０-９一二三四五六七八九十百〇零]+)\s*[章節回部]|"
    r"(?:chapter|part|chương|chapitre|cap[ií]tulo|kapitel|capitolo|unit|lesson)\s*"
    r"(?P<western>[0-9０-９ivxlcdm]+)|제\s*(?P<korean>[0-9０-９]+)\s*장)",
    re.IGNORECASE,
)
_CHAPTER_MARKER_RE = re.compile(
    r"(?:第\s*[0-9０-９一二三四五六七八九十百〇零]+\s*[章節回部]|"
    r"(?:chapter|part|chương|chapitre|cap[ií]tulo|kapitel|capitolo|unit|lesson)\s*"
    r"[0-9０-９ivxlcdm]+|제\s*[0-9０-９]+\s*장)",
    re.IGNORECASE,
)

_PRINTED_TOC_LABELS = {
    "contents",
    "tableofcontents",
    "tabledesmatières",
    "tabledesmatieres",
    "sommaire",
    "índice",
    "indice",
    "inhalt",
    "sumário",
    "sumario",
    "mụclục",
    "mucluc",
    "目次",
    "もくじ",
    "目录",
    "目錄",
    "목차",
}

_SKIP_PUB_TOC_LABELS = _PRINTED_TOC_LABELS | {
    "cover",
    "表紙",
    "ひょうし",
    "bìa",
    "bia",
    "colophon",
    "奥付",
    "おくづけ",
}

_FRONTMATTER_SECTION_LABELS = {
    "acknowledgments",
    "acknowledgements",
    "foreword",
    "preface",
    "introduction",
    "prologue",
    "lờicảmơn",
    "loicamon",
    "lờitựa",
    "loitua",
    "lờinóiđầu",
    "loinoidau",
    "mởđầu",
    "modau",
    "giớithiệu",
    "gioithieu",
    "lờimởđầu",
    "loimodau",
    "まえがき",
    "はじめに",
    "プロローグ",
    "序章",
    "序",
}

_FRONTMATTER_NOTICE_LABELS = _FRONTMATTER_SECTION_LABELS | {
    "お断り",
    "おことわり",
    "凡例",
    "ご注意",
    "注意書き",
    "disclaimer",
}

_BODY_TOC_LABELS = {
    "本文",
    "本編",
    "ほんぶん",
    "maintext",
    "body",
}

_PURE_INT_HEADING_RE = re.compile(r"^[0-9０-９]{1,3}$")


def _compact_norm(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text or "").strip().lower()
    return re.sub(r"[\s\W_]+", "", nfkc, flags=re.UNICODE)


def _strip_chapter_num_prefix(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip()
    return _LEADING_NUM_PREFIX_RE.sub("", s).strip()


def _chapter_number(label: str) -> str:
    normalized = unicodedata.normalize("NFKC", label or "").strip()
    match = _CHAPTER_NUM_PREFIX_RE.match(normalized)
    if not match:
        return ""
    return match.group("jp") or match.group("western") or match.group("korean") or ""


def _title_match_score(candidate: str, label: str) -> float:
    candidate_norm = _compact_norm(candidate)
    label_norm = _compact_norm(label)
    if not candidate_norm or not label_norm:
        return 0.0
    if candidate_norm == label_norm:
        return 1.0

    candidate_no_prefix = _compact_norm(_strip_chapter_num_prefix(candidate))
    label_no_prefix = _compact_norm(_strip_chapter_num_prefix(label))
    if candidate_no_prefix and candidate_no_prefix == label_no_prefix:
        return 0.99

    label_raw = unicodedata.normalize("NFKC", label or "").strip().casefold()
    candidate_raw = unicodedata.normalize("NFKC", candidate or "").strip().casefold()
    if _STANDALONE_CHAPTER_RE.fullmatch(label_raw):
        marker = re.escape(label_raw)
        if re.match(rf"^{marker}(?=$|[\s:：.、,，;；\-–—])", candidate_raw):
            return 0.96
        remainder = re.match(rf"^{marker}(.+)$", candidate_raw)
        if remainder and remainder.group(1)[0] not in "のはがをにでとへもや":
            return 0.93
    separator = r"[\s:：.、,，;；\-–—]"
    if len(label_norm) >= 5 and re.match(
        rf"^{re.escape(label_raw)}{separator}", candidate_raw
    ):
        return 0.92
    if len(label_norm) >= 5 and re.search(
        rf"{separator}{re.escape(label_raw)}$", candidate_raw
    ):
        return 0.92

    if min(len(candidate_no_prefix), len(label_no_prefix)) < 12:
        return 0.0
    ratio = SequenceMatcher(
        None, candidate_no_prefix, label_no_prefix, autojunk=False
    ).ratio()
    return ratio if ratio >= 0.90 else 0.0


def _block_text_offsets(
    blocks: list[DocumentBlock], src_by_id: dict[str, DocumentBlock]
) -> tuple[list[int], int]:
    offsets: list[int] = []
    total = 0
    for block in blocks:
        offsets.append(total)
        source_block = src_by_id.get(block.id, block)
        total += len(source_block.text)
        total += sum(len(cell) for row in source_block.table_rows for cell in row)
    return offsets, total


def _publisher_toc_position(entry: dict[str, Any]) -> int | None:
    try:
        position = int(entry.get("tocPositionId"))
    except (TypeError, ValueError):
        return None
    return position if position > 0 else None


def _is_chapter_marker(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text or "").strip()
    return bool(_STANDALONE_CHAPTER_RE.fullmatch(normalized))


def _is_explicit_chapter_heading(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text or "").strip()
    if normalized.startswith("序章"):
        return True
    return bool(_CHAPTER_MARKER_RE.match(normalized)) or bool(
        re.match(
            r"^prologue(?:$|[\s:：.、,，;；\-–—])",
            normalized,
            flags=re.IGNORECASE,
        )
    )


def _heading_candidates(
    blocks: list[DocumentBlock],
    start_idx: int,
    src_by_id: dict[str, DocumentBlock],
) -> list[tuple[int, str]]:
    block = blocks[start_idx]
    source_text = src_by_id.get(block.id, block).text.strip()
    displayed_text = block.text.strip()
    is_chapter_marker = _is_chapter_marker(source_text)
    is_short_paragraph_title = (
        block.type == "paragraph"
        and 0 < len(source_text) <= 120
        and not re.search(r"[。.!?！？]$", source_text)
    )
    if block.type != "heading" and not is_chapter_marker and not is_short_paragraph_title:
        return []

    candidates = [(start_idx, source_text), (start_idx, displayed_text)]
    joined_source = source_text
    joined_displayed = displayed_text
    for idx in range(start_idx + 1, min(len(blocks), start_idx + 4)):
        following = blocks[idx]
        source_following = src_by_id.get(following.id, following).text.strip()
        if not source_following or len(joined_source) + len(source_following) > 240:
            break
        if following.type == "heading":
            if _is_explicit_chapter_heading(source_following):
                break
            joined_source = f"{joined_source} {source_following}".strip()
            joined_displayed = f"{joined_displayed} {following.text.strip()}".strip()
            candidates.extend(
                [(start_idx, joined_source), (start_idx, joined_displayed)]
            )
            continue
        if is_chapter_marker and following.type == "paragraph":
            joined_source = f"{joined_source} {source_following}".strip()
            joined_displayed = f"{joined_displayed} {following.text.strip()}".strip()
            candidates.extend(
                [(start_idx, joined_source), (start_idx, joined_displayed)]
            )
        break
    return candidates


def _find_pub_match(
    label: str,
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    search_start: int,
    toc_pages: set[str],
) -> tuple[int, float] | None:
    for idx in range(max(0, search_start), len(blocks)):
        blk = blocks[idx]
        source_text = src_by_id.get(blk.id, blk).text.strip()
        if toc_pages and blk.source_pages and all(p in toc_pages for p in blk.source_pages):
            continue
        if blk.type == "paragraph" and not _is_chapter_marker(source_text):
            if any(
                _title_match_score(candidate, label) >= 0.99
                for candidate in (source_text, blk.text.strip())
            ):
                return idx, 1.0
            continue
        best_score = 0.0
        for _, candidate in _heading_candidates(blocks, idx, src_by_id):
            score = _title_match_score(candidate, label)
            best_score = max(best_score, score)
        if best_score >= 0.90:
            return idx, best_score
    return None


def _heading_display_title(
    blocks: list[DocumentBlock],
    start_idx: int,
    src_by_id: dict[str, DocumentBlock],
    label: str,
    *,
    positional_fallback: bool = False,
) -> str:
    first = blocks[start_idx]
    display_parts = [first.text.strip()]
    source_first = src_by_id.get(first.id, first).text.strip()
    first_is_marker = _is_chapter_marker(source_first)
    first_already_matches = _title_match_score(source_first, label) >= 0.90
    if not first_already_matches and (
        first_is_marker or _is_explicit_chapter_heading(source_first)
    ):
        source_parts = [source_first]
        for following in blocks[start_idx + 1 : min(len(blocks), start_idx + 4)]:
            source_text = src_by_id.get(following.id, following).text.strip()
            if not source_text or len(" ".join(display_parts)) + len(source_text) > 240:
                break
            if _is_explicit_chapter_heading(source_text):
                break
            can_join = following.type == "heading" or (
                first_is_marker and following.type == "paragraph" and len(source_text) <= 180
            )
            if not can_join:
                break
            candidate_source = " ".join([*source_parts, source_text])
            if _title_match_score(candidate_source, label) >= 0.90 or first_is_marker:
                display_parts.append(following.text.strip())
                source_parts.append(source_text)
                if (
                    following.type != "heading"
                    or _title_match_score(candidate_source, label) >= 0.90
                ):
                    break
            elif not first_is_marker:
                break

    display_title = " ".join(part for part in display_parts if part).strip()
    translated = any(
        block.id in src_by_id
        and _compact_norm(block.text) != _compact_norm(src_by_id[block.id].text)
        for block in blocks[start_idx : min(len(blocks), start_idx + len(display_parts))]
    )
    if positional_fallback and not translated:
        return label or display_title

    number = _chapter_number(label)
    if number and not _CHAPTER_MARKER_RE.match(
        unicodedata.normalize("NFKC", display_title)
    ):
        return f"{number}. {display_title}".strip()
    return display_title or label


def is_noise_heading(text: str) -> bool:
    """True for standalone section numbers ('1', '7', 'IV') or punctuation dividers."""
    s = unicodedata.normalize("NFKC", text or "").strip()
    if not s:
        return True
    if _PURE_NUMBER_OR_SYMBOL_RE.fullmatch(s):
        return True
    if _ROMAN_NUMERAL_RE.fullmatch(s):
        return True
    return False


def is_printed_toc_heading(text: str) -> bool:
    return _compact_norm(text) in _PRINTED_TOC_LABELS


def _matches_any_meta(text: str, candidates: list[str]) -> bool:
    cand_norms = [_compact_norm(c) for c in candidates if _compact_norm(c)]
    if not cand_norms:
        return False
    t_norm = _compact_norm(text)
    if not t_norm:
        return False
    for cn in cand_norms:
        if t_norm == cn:
            return True
        # Match main title without subtitle (e.g. "PREDICTABLE REVENUE:" vs "Predictable Revenue: Turn...")
        if len(t_norm) >= 6 and len(cn) >= 6 and (t_norm in cn or cn in t_norm):
            if min(len(t_norm), len(cn)) / max(len(t_norm), len(cn)) >= 0.45:
                return True
    return False


def _flatten_publisher_toc(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        flattened.append(entry)
        children = entry.get("entries")
        if isinstance(children, list):
            flattened.extend(_flatten_publisher_toc(children))
    return flattened


def load_book_toc_context(workspace: BookWorkspace) -> dict[str, Any]:
    """Load optional publisher TOC, metadata, and original merged blocks for TOC alignment."""
    pub_title = ""
    pub_author = ""
    publisher_toc: list[dict[str, Any]] = []
    pub_last_position: int | None = None
    pub_meta_path = workspace.cache_dir / "publisher_meta.json"
    if pub_meta_path.is_file():
        try:
            pub_meta = json.loads(pub_meta_path.read_text(encoding="utf-8"))
            pub_title = str(pub_meta.get("title") or "").strip()
            pub_author = str(pub_meta.get("author") or "").strip()
            raw_toc = pub_meta.get("toc")
            if isinstance(raw_toc, list):
                publisher_toc = raw_toc
            try:
                raw_last = int(pub_meta.get("last_position"))
                if raw_last > 0:
                    pub_last_position = raw_last
            except (TypeError, ValueError):
                pub_last_position = None
        except Exception:
            pass

    source_blocks: list[DocumentBlock] | None = None
    if workspace.merged_path.is_file():
        try:
            m_doc = MergedDocument.model_validate(
                json.loads(workspace.merged_path.read_text(encoding="utf-8"))
            )
            source_blocks = m_doc.blocks
        except Exception:
            source_blocks = None

    return {
        "pub_title": pub_title,
        "pub_author": pub_author,
        "publisher_toc": publisher_toc,
        "source_blocks": source_blocks,
        "pub_last_position": pub_last_position,
    }


def _match_pub_toc_entry(
    label: str,
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    search_start: int,
    toc_pages: set[str],
) -> int | None:
    match = _find_pub_match(label, blocks, src_by_id, search_start, toc_pages)
    return match[0] if match else None


def _find_printed_toc_pages(
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    publisher_toc: list[dict[str, Any]] | None = None,
) -> set[str]:
    toc_pages: set[str] = set()
    for i, blk in enumerate(blocks):
        if blk.type != "heading":
            continue
        src_txt = src_by_id[blk.id].text if blk.id in src_by_id else blk.text
        if is_printed_toc_heading(blk.text) or is_printed_toc_heading(src_txt):
            for p in blk.source_pages:
                toc_pages.add(p)
            # Often a printed TOC spans onto the immediate next page with short numbered headings
            for j in range(i + 1, min(len(blocks), i + 45)):
                nb = blocks[j]
                if nb.type == "paragraph" and len(nb.text.strip()) > 160:
                    break
                if nb.type == "heading" and is_noise_heading(nb.text):
                    # Likely Chapter 1 starting with standalone number "1"
                    break
                if (
                    nb.type == "heading"
                    and j + 1 < len(blocks)
                    and blocks[j + 1].type == "paragraph"
                    and len(blocks[j + 1].text.strip()) > 100
                ):
                    # Heading followed by body prose starts real content, not the TOC.
                    break
                if nb.source_pages:
                    toc_pages.update(nb.source_pages)

    # Some OCR outputs omit the printed "Contents/目次" title. Detect an early
    # page containing several distinct publisher TOC labels so those duplicates
    # cannot steal the chapter boundary from the actual body headings.
    labels = [
        str(entry.get("label") or "").strip()
        for entry in _flatten_publisher_toc(publisher_toc or [])
        if str(entry.get("label") or "").strip()
        and _compact_norm(str(entry.get("label") or "").strip()) not in _SKIP_PUB_TOC_LABELS
    ]
    if labels:
        page_order: list[str] = []
        for block in blocks:
            for page in block.source_pages:
                if page not in page_order:
                    page_order.append(page)
        early_pages = set(page_order[: max(1, (len(page_order) * 2 + 4) // 5)])
        page_hits: dict[str, set[str]] = {}
        for block in blocks:
            if block.type not in {"heading", "paragraph"} or len(block.text.strip()) > 180:
                continue
            page_set = set(block.source_pages) & early_pages
            if not page_set:
                continue
            texts = [block.text.strip()]
            if block.id in src_by_id:
                texts.append(src_by_id[block.id].text.strip())
            for raw_text in texts:
                candidate = unicodedata.normalize("NFKC", raw_text).strip()
                candidate = re.sub(
                    r"(?:[.…·•_]{2,}|\.{2,})\s*[0-9０-９ivxlcdm]+\s*$", "", candidate,
                    flags=re.IGNORECASE,
                )
                candidate = re.sub(r"\s+[0-9０-９]{1,4}$", "", candidate).strip()
                for label in labels:
                    if _title_match_score(candidate, label) >= 0.90:
                        for page in page_set:
                            page_hits.setdefault(page, set()).add(_compact_norm(label))

        for page, hits in page_hits.items():
            if len(hits) >= 3:
                toc_pages.add(page)
        ordered_early = [page for page in page_order if page in early_pages]
        cluster: list[str] = []
        for page in ordered_early + [""]:
            if page and len(page_hits.get(page, set())) >= 2:
                cluster.append(page)
                continue
            if len(cluster) >= 2 and sum(len(page_hits.get(p, set())) for p in cluster) >= 5:
                toc_pages.update(cluster)
            cluster = []
    return toc_pages


def _collect_title_candidates(
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    fallback_title: str,
    book_title: str,
    pub_title: str,
) -> list[str]:
    raw_cands = [t.strip() for t in (book_title, pub_title, fallback_title) if t and t.strip()]
    cands: list[str] = []
    for t in raw_cands:
        cands.append(t)
        # Also include main title before subtitle delimiters like ":" or "（" or "("
        short = re.split(r"[:：\(（]", t, maxsplit=1)[0].strip()
        if short and len(_compact_norm(short)) >= 4:
            cands.append(short)
    # If the very first heading in source matches pub_title/book_title, also treat its translated text as book title!
    for blk in blocks[:6]:
        if blk.type == "heading" and blk.text.strip():
            src_txt = src_by_id[blk.id].text if blk.id in src_by_id else blk.text
            if _matches_any_meta(src_txt, cands) or _matches_any_meta(blk.text, cands):
                cands.append(blk.text.strip())
                break
    return list(dict.fromkeys(cands))


def _build_chapters_from_publisher_toc(
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    publisher_toc: list[dict[str, Any]],
    fallback_title: str,
    title_candidates: list[str],
    author_candidates: list[str],
    toc_pages: set[str],
    preferred_frontmatter_title: str = "",
) -> list[tuple[str, list[DocumentBlock]]] | None:
    if not publisher_toc:
        return None

    toc_items: list[dict[str, Any]] = []
    seen_entries: set[tuple[str, int | None]] = set()
    title_norms = {_compact_norm(title) for title in title_candidates if _compact_norm(title)}
    for entry in _flatten_publisher_toc(publisher_toc):
        label = str(entry.get("label") or "").strip()
        label_norm = _compact_norm(label)
        if (
            not label_norm
            or label_norm in _SKIP_PUB_TOC_LABELS
            or label_norm in title_norms
        ):
            continue
        position = _publisher_toc_position(entry)
        if position is not None:
            unique_key = (label_norm, position)
            if unique_key in seen_entries:
                continue
            seen_entries.add(unique_key)
        toc_items.append(
            {"label": label, "position": position, "match_idx": None, "direct_match": False}
        )

    # First align every label that has a textual counterpart. These anchors allow
    # Kindle's source offsets to locate entries whose headings OCR could not read.
    search_start = 0
    for item in toc_items:
        match = _find_pub_match(
            item["label"], blocks, src_by_id, search_start, toc_pages
        )
        if match is not None:
            item["match_idx"] = match[0]
            item["direct_match"] = True
            search_start = match[0] + 1

    offsets, total_chars = _block_text_offsets(blocks, src_by_id)
    anchors: list[tuple[int, int, int]] = []  # publisher position, OCR offset, block index
    for item in toc_items:
        if item["match_idx"] is not None and item["position"] is not None:
            anchors.append(
                (item["position"], offsets[item["match_idx"]], item["match_idx"])
            )
    anchors.sort(key=lambda anchor: anchor[0])
    monotonic_anchors: list[tuple[int, int, int]] = []
    for anchor in anchors:
        if monotonic_anchors and (
            anchor[0] <= monotonic_anchors[-1][0]
            or anchor[1] <= monotonic_anchors[-1][1]
        ):
            continue
        monotonic_anchors.append(anchor)

    def project_position(position: int) -> float | None:
        if not monotonic_anchors:
            return None
        if len(monotonic_anchors) == 1:
            max_position = max(
                (item["position"] for item in toc_items if item["position"] is not None),
                default=0,
            )
            if max_position <= 0 or total_chars <= 0:
                return None
            slope = total_chars / max_position
            if not 0.5 <= slope <= 2.0:
                return None
            anchor_position, anchor_offset, _ = monotonic_anchors[0]
            intercept = anchor_offset - slope * anchor_position
            if abs(intercept) > max(1500, total_chars * 0.08):
                return None
            return intercept + position * slope

        for left, right in zip(monotonic_anchors, monotonic_anchors[1:]):
            if left[0] <= position <= right[0]:
                slope = (right[1] - left[1]) / (right[0] - left[0])
                if not 0.25 <= slope <= 4.0:
                    return None
                return left[1] + (position - left[0]) * slope

        # Extrapolate only from the closest two known anchors and only when their
        # offset scale is plausible. This handles missing headings near either end
        # without guessing from the book's total length alone.
        pair = monotonic_anchors[:2] if position < monotonic_anchors[0][0] else monotonic_anchors[-2:]
        left, right = pair
        slope = (right[1] - left[1]) / (right[0] - left[0])
        if not 0.25 <= slope <= 4.0:
            return None
        return left[1] + (position - left[0]) * slope

    heading_positions: list[tuple[int, int]] = []
    for idx in range(len(blocks)):
        if toc_pages and blocks[idx].source_pages and all(
            page in toc_pages for page in blocks[idx].source_pages
        ):
            continue
        if _heading_candidates(blocks, idx, src_by_id):
            heading_positions.append((idx, offsets[idx]))

    tolerance = max(180, min(1200, int(total_chars * 0.015)))
    already_used = {item["match_idx"] for item in toc_items if item["match_idx"] is not None}
    for item_idx, item in enumerate(toc_items):
        if item["match_idx"] is not None or item["position"] is None:
            continue
        expected = project_position(item["position"])
        if expected is None:
            continue
        previous_idx = max(
            (prior["match_idx"] for prior in toc_items[:item_idx] if prior["match_idx"] is not None),
            default=-1,
        )
        next_idx = min(
            (later["match_idx"] for later in toc_items[item_idx + 1 :] if later["match_idx"] is not None),
            default=len(blocks),
        )
        choices = [
            (abs(offset - expected), idx)
            for idx, offset in heading_positions
            if previous_idx < idx < next_idx and idx not in already_used
        ]
        if not choices:
            continue
        distance, matched_idx = min(choices)
        if distance <= tolerance:
            item["match_idx"] = matched_idx
            already_used.add(matched_idx)

    split_points: list[tuple[int, str]] = []
    previous_start = -1
    for item in toc_items:
        matched_idx = item["match_idx"]
        if matched_idx is None or matched_idx <= previous_start:
            continue
        label = item["label"]
        start_idx = matched_idx
        ch_title = _heading_display_title(
            blocks,
            matched_idx,
            src_by_id,
            label,
            positional_fallback=not item["direct_match"],
        ) or label

        # Some OCR engines emit a standalone number immediately before the title.
        if matched_idx > 0 and blocks[matched_idx - 1].type == "heading":
            previous_text = blocks[matched_idx - 1].text.strip()
            if is_noise_heading(previous_text) and _PURE_NUMBER_OR_SYMBOL_RE.fullmatch(previous_text):
                start_idx = matched_idx - 1
                number = previous_text.strip(" .")
                if number and not re.match(rf"^{re.escape(number)}(?:[ .):：\-]|$)", ch_title):
                    ch_title = f"{number}. {ch_title}"
        elif matched_idx > 0 and _is_chapter_marker(blocks[matched_idx - 1].text.strip()):
            start_idx = matched_idx - 1

        if start_idx <= previous_start:
            continue
        split_points.append((start_idx, ch_title))
        previous_start = start_idx

    if len(split_points) < 2:
        return None

    chapters: list[tuple[str, list[DocumentBlock]]] = []
    first_split = split_points[0][0]
    if first_split > 0:
        front_blocks = blocks[:first_split]
        front_chapters = _group_frontmatter_cleanly(
            front_blocks=front_blocks,
            src_by_id=src_by_id,
            fallback_title=fallback_title,
            title_candidates=title_candidates,
            author_candidates=author_candidates,
            toc_pages=toc_pages,
            preferred_frontmatter_title=preferred_frontmatter_title,
        )
        chapters.extend(front_chapters)

    for idx, (start_i, ch_title) in enumerate(split_points):
        end_i = split_points[idx + 1][0] if idx + 1 < len(split_points) else len(blocks)
        ch_blocks = blocks[start_i:end_i]
        if ch_blocks:
            chapters.append((ch_title, ch_blocks))

    return chapters


def _group_frontmatter_cleanly(
    front_blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    fallback_title: str,
    title_candidates: list[str],
    author_candidates: list[str],
    toc_pages: set[str],
    preferred_frontmatter_title: str = "",
) -> list[tuple[str, list[DocumentBlock]]]:
    """Collapse cover/repeated title pages/printed TOC into one intro section while keeping
    real frontmatter chapters (Foreword, Acknowledgments, Preface) if present."""
    result: list[tuple[str, list[DocumentBlock]]] = []
    cur_title = fallback_title
    title_heading_found = False
    # Prefer translated frontmatter title heading if it matches the book title
    for fb in front_blocks[:4]:
        in_toc = bool(
            toc_pages and fb.source_pages and all(page in toc_pages for page in fb.source_pages)
        )
        if (
            fb.type == "heading"
            and fb.text.strip()
            and not in_toc
            and _matches_any_meta(fb.text, title_candidates)
        ):
            cur_title = (
                preferred_frontmatter_title
                or fb.text.strip().rstrip(":：")
            )
            title_heading_found = True
            break
    if not title_heading_found:
        # If OCR starts mid-book, name the captured fragment from its own first heading
        # instead of presenting the publisher's Japanese book title as a TOC chapter.
        cur_title = preferred_frontmatter_title or next(
            (
                fb.text.strip()
                for fb in front_blocks
                if fb.type == "heading"
                and fb.text.strip()
                and not is_noise_heading(fb.text)
                and not (
                    toc_pages
                    and fb.source_pages
                    and all(page in toc_pages for page in fb.source_pages)
                )
                and _compact_norm(fb.text) not in _FRONTMATTER_SECTION_LABELS
            ),
            fallback_title,
        )
    cur_blocks: list[DocumentBlock] = []

    for blk in front_blocks:
        if blk.type == "heading" and blk.level == 1 and blk.text.strip():
            txt = blk.text.strip()
            src_txt = src_by_id[blk.id].text if blk.id in src_by_id else txt
            in_toc = bool(
                toc_pages and blk.source_pages and all(p in toc_pages for p in blk.source_pages)
            )
            is_front_sec = (
                _compact_norm(txt) in _FRONTMATTER_SECTION_LABELS
                or _compact_norm(src_txt) in _FRONTMATTER_SECTION_LABELS
            )
            is_meta = _matches_any_meta(txt, title_candidates) or _matches_any_meta(
                txt, author_candidates
            )
            if is_front_sec and not in_toc and not is_meta:
                if cur_blocks:
                    result.append((cur_title, cur_blocks))
                cur_title = txt
                cur_blocks = [blk]
                continue
        cur_blocks.append(blk)

    if cur_blocks:
        result.append((cur_title, cur_blocks))
    return result


def _detect_standalone_numeric_section_indices(
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    split_levels: set[int],
    toc_pages: set[str],
    title_candidates: list[str],
    author_candidates: list[str],
) -> tuple[set[int], int | None]:
    """Detect sequential standalone integer headings (e.g. '2', '3', ..., '11') in novels
    that lack named chapter headings."""
    body_named_headings = 0
    for blk in blocks:
        if blk.type != "heading":
            continue
        txt = blk.text.strip()
        src_txt = src_by_id[blk.id].text.strip() if blk.id in src_by_id else txt
        if not txt or is_noise_heading(txt) or is_noise_heading(src_txt):
            continue
        if toc_pages and blk.source_pages and all(p in toc_pages for p in blk.source_pages):
            continue
        if (
            _matches_any_meta(txt, title_candidates + author_candidates)
            or _matches_any_meta(src_txt, title_candidates + author_candidates)
            or is_printed_toc_heading(txt)
            or is_printed_toc_heading(src_txt)
            or _compact_norm(txt) in _FRONTMATTER_NOTICE_LABELS
            or _compact_norm(src_txt) in _FRONTMATTER_NOTICE_LABELS
        ):
            continue
        if blk.level in split_levels or _is_explicit_chapter_heading(txt) or _is_explicit_chapter_heading(src_txt):
            body_named_headings += 1
            if body_named_headings >= 2:
                return set(), None

    candidates: list[tuple[int, int]] = []
    for idx, blk in enumerate(blocks):
        if blk.type != "heading" or blk.level not in split_levels:
            continue
        if toc_pages and blk.source_pages and all(p in toc_pages for p in blk.source_pages):
            continue
        if idx + 1 < len(blocks) and blocks[idx + 1].type == "heading":
            continue
        raw = unicodedata.normalize(
            "NFKC", src_by_id[blk.id].text if blk.id in src_by_id else blk.text
        ).strip()
        if not _PURE_INT_HEADING_RE.fullmatch(raw):
            continue
        val = int(raw)
        if not 1 <= val <= 200:
            continue
        if candidates:
            prev_idx, prev_val = candidates[-1]
            if val <= prev_val:
                continue
            if not any(b.type != "heading" for b in blocks[prev_idx + 1 : idx]):
                continue
        candidates.append((idx, val))

    if len(candidates) < 3:
        return set(), None
    return {idx for idx, _ in candidates}, candidates[0][1]


def _find_publisher_body_start(
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    publisher_toc: list[dict[str, Any]] | None,
    pub_last_position: int | None,
    first_numeric_val: int | None,
    first_numeric_idx: int | None,
    toc_pages: set[str],
) -> tuple[int, str] | None:
    """Locate the main-body start from a publisher TOC entry like '本文' when no
    chapter list exists, preventing frontmatter notices ('お断り') from absorbing the book."""
    if not publisher_toc or not blocks:
        return None
    body_entry = next(
        (
            entry
            for entry in _flatten_publisher_toc(publisher_toc)
            if _compact_norm(str(entry.get("label") or "")) in _BODY_TOC_LABELS
            and _publisher_toc_position(entry) is not None
        ),
        None,
    )
    if body_entry is None:
        return None
    body_pos = _publisher_toc_position(body_entry)
    assert body_pos is not None
    offsets, total_chars = _block_text_offsets(blocks, src_by_id)
    if total_chars <= 0:
        return None
    scale = (total_chars / pub_last_position) if pub_last_position and pub_last_position > 0 else 1.0
    if not 0.25 <= scale <= 4.0:
        return None
    expected_offset = body_pos * scale
    if expected_offset >= total_chars * 0.35:
        return None

    limit = first_numeric_idx if first_numeric_idx is not None else len(blocks)
    tolerance = max(300, int(total_chars * 0.03))
    scored: list[tuple[float, int]] = []
    for idx in range(1, limit):
        blk = blocks[idx]
        if blk.type == "illustration":
            continue
        if toc_pages and blk.source_pages and all(p in toc_pages for p in blk.source_pages):
            continue
        dist = abs(offsets[idx] - expected_offset)
        if dist > tolerance:
            continue
        prev_pages = blocks[idx - 1].source_pages
        is_page_start = bool(
            blk.source_pages and prev_pages and blk.source_pages[0] != prev_pages[-1]
        )
        # Prefer the first block of a new page when offsets are very close
        scored.append((dist - (15.0 if is_page_start else 0.0), idx))

    if not scored:
        return None
    _, best_idx = min(scored)
    title = "1" if first_numeric_val is not None and first_numeric_val >= 2 else str(body_entry.get("label") or "本文").strip()
    return best_idx, title


def group_blocks_into_chapters(
    blocks: list[DocumentBlock],
    lang_code: str = "vi",
    fallback_title: str = "Book",
    book_title: str = "",
    pub_title: str = "",
    book_author: str = "",
    publisher_toc: list[dict[str, Any]] | None = None,
    source_blocks: list[DocumentBlock] | None = None,
    preferred_frontmatter_title: str = "",
    pub_last_position: int | None = None,
) -> list[tuple[str, list[DocumentBlock]]]:
    """Group DocumentBlocks into clean logical chapters for both EPUB TOC and Reader UI.

    1. Prefers publisher Kindle TOC (`toc.json`) aligned against original/translated headings.
    2. Falls back to heuristic splitting that suppresses pure section numbers ('1', '7'),
       author headings, printed TOC listings, split cross-page headings, and repeated
       book-title/colophon headings.
    """
    if not blocks:
        return [(fallback_title, [])]

    src_by_id = {b.id: b for b in source_blocks} if source_blocks else {}
    toc_pages = _find_printed_toc_pages(blocks, src_by_id, publisher_toc)
    title_candidates = _collect_title_candidates(
        blocks, src_by_id, fallback_title, book_title, pub_title
    )
    if preferred_frontmatter_title:
        title_candidates.append(preferred_frontmatter_title)
    author_candidates = [book_author] if book_author and book_author not in ("Unknown", "Kindle") else []

    if publisher_toc:
        pub_chapters = _build_chapters_from_publisher_toc(
            blocks=blocks,
            src_by_id=src_by_id,
            publisher_toc=publisher_toc,
            fallback_title=fallback_title,
            title_candidates=title_candidates,
            author_candidates=author_candidates,
            toc_pages=toc_pages,
            preferred_frontmatter_title=preferred_frontmatter_title,
        )
        if pub_chapters:
            return pub_chapters

    # Heuristic fallback
    has_meaningful_h1 = any(
        b.type == "heading"
        and b.level == 1
        and not is_noise_heading(b.text)
        and not _matches_any_meta(b.text, title_candidates + author_candidates)
        for b in blocks
    )
    split_levels = {1} if has_meaningful_h1 else {1, 2}
    numeric_section_indices, first_numeric_val = _detect_standalone_numeric_section_indices(
        blocks=blocks,
        src_by_id=src_by_id,
        split_levels=split_levels,
        toc_pages=toc_pages,
        title_candidates=title_candidates,
        author_candidates=author_candidates,
    )
    first_numeric_idx = min(numeric_section_indices) if numeric_section_indices else None
    body_split = _find_publisher_body_start(
        blocks=blocks,
        src_by_id=src_by_id,
        publisher_toc=publisher_toc,
        pub_last_position=pub_last_position,
        first_numeric_val=first_numeric_val,
        first_numeric_idx=first_numeric_idx,
        toc_pages=toc_pages,
    )

    raw_chapters: list[tuple[str, list[DocumentBlock]]] = []
    cur_title = fallback_title or DEFAULT_INTRO_TITLES.get(lang_code, "Book")
    cur_blocks: list[DocumentBlock] = []
    started_real_chapter = False
    used_title_chapter = False

    i = 0
    while i < len(blocks):
        if body_split is not None and i == body_split[0] and blocks[i].type != "heading":
            if cur_blocks:
                raw_chapters.append((cur_title, cur_blocks))
            cur_title = body_split[1]
            cur_blocks = [blocks[i]]
            started_real_chapter = True
            i += 1
            continue
        blk = blocks[i]
        if blk.type == "heading" and blk.text.strip():
            txt = blk.text.strip()
            src_txt = src_by_id[blk.id].text if blk.id in src_by_id else txt
            is_explicit_chapter = _is_explicit_chapter_heading(txt) or _is_explicit_chapter_heading(
                src_txt
            )
            if blk.level not in split_levels and not is_explicit_chapter:
                cur_blocks.append(blk)
                i += 1
                continue
            in_toc = bool(
                toc_pages
                and blk.source_pages
                and all(p in toc_pages for p in blk.source_pages)
                and not is_printed_toc_heading(txt)
            )
            if in_toc:
                cur_blocks.append(blk)
                i += 1
                continue

            if i in numeric_section_indices:
                if cur_blocks:
                    raw_chapters.append((cur_title, cur_blocks))
                cur_title = txt
                cur_blocks = [blk]
                started_real_chapter = True
                i += 1
                continue

            # Standalone number (e.g. "1") immediately followed by a real h1 chapter title on the same/next block
            if is_noise_heading(txt):
                if (
                    _PURE_NUMBER_OR_SYMBOL_RE.fullmatch(txt)
                    and i + 1 < len(blocks)
                    and blocks[i + 1].type == "heading"
                    and (
                        blocks[i + 1].level in split_levels
                        or _is_explicit_chapter_heading(blocks[i + 1].text)
                        or (
                            blocks[i + 1].id in src_by_id
                            and _is_explicit_chapter_heading(src_by_id[blocks[i + 1].id].text)
                        )
                    )
                    and not is_noise_heading(blocks[i + 1].text)
                ):
                    next_txt = blocks[i + 1].text.strip()
                    if cur_blocks:
                        raw_chapters.append((cur_title, cur_blocks))
                    num_clean = txt.strip(" .")
                    cur_title = (
                        next_txt
                        if next_txt.startswith(num_clean)
                        else f"{num_clean}. {next_txt}"
                    )
                    cur_blocks = [blk, blocks[i + 1]]
                    started_real_chapter = True
                    i += 2
                    continue
                cur_blocks.append(blk)
                i += 1
                continue

            if _matches_any_meta(txt, author_candidates) or _matches_any_meta(src_txt, author_candidates):
                cur_blocks.append(blk)
                i += 1
                continue

            is_book_title_hd = _matches_any_meta(txt, title_candidates) or _matches_any_meta(
                src_txt, title_candidates
            )
            if is_book_title_hd:
                if used_title_chapter or started_real_chapter:
                    cur_blocks.append(blk)
                    i += 1
                    continue
                used_title_chapter = True
                if cur_blocks:
                    raw_chapters.append((cur_title, cur_blocks))
                cur_title = preferred_frontmatter_title or txt
                cur_blocks = [blk]
                i += 1
                continue

            # Avoid splitting if current chapter has only a heading and 0 body/media blocks (e.g. split heading across pages)
            has_body = any(b.type != "heading" for b in cur_blocks)
            if cur_blocks and not has_body and len(cur_blocks) <= 2 and not used_title_chapter:
                # Merge into current heading if consecutive heading split across pages
                cur_title = f"{cur_title} {txt}".strip()
                cur_blocks.append(blk)
                started_real_chapter = True
                i += 1
                continue

            # Deduplicate consecutive identical chapter titles
            if _compact_norm(txt) == _compact_norm(cur_title) and not has_body:
                cur_blocks.append(blk)
                i += 1
                continue

            if cur_blocks:
                raw_chapters.append((cur_title, cur_blocks))
            cur_title = txt
            cur_blocks = [blk]
            if not is_printed_toc_heading(txt) and not is_printed_toc_heading(src_txt):
                started_real_chapter = True
            i += 1
            continue

        cur_blocks.append(blk)
        i += 1

    if cur_blocks:
        raw_chapters.append((cur_title, cur_blocks))

    return raw_chapters
