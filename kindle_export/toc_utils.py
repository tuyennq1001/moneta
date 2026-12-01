from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from .models import DocumentBlock, MergedDocument
from .storage import BookWorkspace

DEFAULT_INTRO_TITLES = {
    "vi": "Mở đầu",
    "en": "Introduction",
    "ja": "はじめに",
    "zh": "前言",
}

_PURE_NUMBER_OR_SYMBOL_RE = re.compile(
    r"^[\d０-９①-⑳\s\.\-–—\*※・\(\)（）\[\]【】:;：；/]+$"
)
_ROMAN_NUMERAL_RE = re.compile(r"^[IVXLCDMivxlcdm]{1,5}$")
_LEADING_NUM_PREFIX_RE = re.compile(r"^(?:\d+[\.\):：\-]\s*|第\s*[\d一二三四五六七八九十百]+\s*[章節回部]\s*)")
_STANDALONE_CHAPTER_RE = re.compile(
    r"(?:第\s*[\d一二三四五六七八九十百〇零]+\s*[章節回部]|"
    r"(?:chapter|part)\s+\d+)",
    re.IGNORECASE,
)

_PRINTED_TOC_LABELS = {
    "contents",
    "tableofcontents",
    "mụclục",
    "mucluc",
    "目次",
    "もくじ",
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


def _compact_norm(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text or "").strip().lower()
    return re.sub(r"[\s\W_]+", "", nfkc, flags=re.UNICODE)


def _strip_chapter_num_prefix(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip()
    return _LEADING_NUM_PREFIX_RE.sub("", s).strip()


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
    pub_meta_path = workspace.cache_dir / "publisher_meta.json"
    if pub_meta_path.is_file():
        try:
            pub_meta = json.loads(pub_meta_path.read_text(encoding="utf-8"))
            pub_title = str(pub_meta.get("title") or "").strip()
            pub_author = str(pub_meta.get("author") or "").strip()
            raw_toc = pub_meta.get("toc")
            if isinstance(raw_toc, list):
                publisher_toc = raw_toc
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
    }


def _match_pub_toc_entry(
    label: str,
    blocks: list[DocumentBlock],
    src_by_id: dict[str, DocumentBlock],
    search_start: int,
    toc_pages: set[str],
) -> int | None:
    target_norm = _compact_norm(label)
    target_no_num = _compact_norm(_strip_chapter_num_prefix(label))
    if not target_norm:
        return None
    chapter_marker = bool(
        re.fullmatch(
            r"第\s*[\d一二三四五六七八九十百〇零]+\s*[章節回部]"
            r"|(?:chapter|part)\s+\d+",
            unicodedata.normalize("NFKC", label).strip(),
            flags=re.IGNORECASE,
        )
    )

    # Match publisher labels exactly after normalization. Loose substring matches
    # can bind a chapter to a repeated book-title heading or the wrong chapter.
    for idx in range(search_start, len(blocks)):
        blk = blocks[idx]
        if blk.type != "heading":
            continue
        if toc_pages and blk.source_pages and all(p in toc_pages for p in blk.source_pages):
            continue
        src_txt = src_by_id[blk.id].text if blk.id in src_by_id else blk.text
        candidates = [src_txt, blk.text]
        normalized_heading = unicodedata.normalize("NFKC", src_txt).strip()
        if (
            _STANDALONE_CHAPTER_RE.fullmatch(normalized_heading)
            and idx + 1 < len(blocks)
        ):
            following = blocks[idx + 1]
            source_following = src_by_id.get(following.id, following)
            following_text = source_following.text.strip()
            if following.type == "paragraph" and 0 < len(following_text) <= 180:
                candidates.append(f"{src_txt} {following_text}")
        for cand_txt in candidates:
            c_norm = _compact_norm(cand_txt)
            c_no_num = _compact_norm(_strip_chapter_num_prefix(cand_txt))
            if not c_norm:
                continue
            if c_norm == target_norm or (target_no_num and c_no_num == target_no_num):
                return idx
            candidate = unicodedata.normalize("NFKC", cand_txt).strip()
            marker = unicodedata.normalize("NFKC", label).strip()
            if marker and re.search(
                rf"(?:^|[\s:：.、,，;；\-–—]){re.escape(marker)}$",
                candidate,
                flags=re.IGNORECASE,
            ):
                return idx
            if chapter_marker:
                if re.match(
                    rf"^{re.escape(marker)}(?=$|[\s:：.、,，;；\-–—])",
                    candidate,
                    flags=re.IGNORECASE,
                ):
                    return idx
    return None


def _publisher_entry_title(
    blocks: list[DocumentBlock], matched_idx: int, src_by_id: dict[str, DocumentBlock]
) -> str:
    heading = blocks[matched_idx]
    source_heading = src_by_id.get(heading.id, heading)
    if not _STANDALONE_CHAPTER_RE.fullmatch(
        unicodedata.normalize("NFKC", source_heading.text).strip()
    ) or matched_idx + 1 >= len(blocks):
        return heading.text.strip()

    following = blocks[matched_idx + 1]
    source_following = src_by_id.get(following.id, following)
    following_text = source_following.text.strip()
    if (
        following.type != "paragraph"
        or not following_text
        or len(following_text) > 180
    ):
        return heading.text.strip()
    return f"{heading.text.strip()} {following.text.strip()}"


def _find_printed_toc_pages(
    blocks: list[DocumentBlock], src_by_id: dict[str, DocumentBlock]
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
                if nb.source_pages:
                    toc_pages.update(nb.source_pages)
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
) -> list[tuple[str, list[DocumentBlock]]] | None:
    if not publisher_toc:
        return None

    search_start = 0
    split_points: list[tuple[int, str]] = []  # (start_block_idx, chapter_title)
    seen_labels: set[str] = set()
    title_norms = {_compact_norm(title) for title in title_candidates if _compact_norm(title)}

    for entry in _flatten_publisher_toc(publisher_toc):
        label = str(entry.get("label") or "").strip()
        label_norm = _compact_norm(label)
        if (
            not label_norm
            or label_norm in _SKIP_PUB_TOC_LABELS
            or label_norm in title_norms
            or label_norm in seen_labels
        ):
            continue
        seen_labels.add(label_norm)
        matched_idx = _match_pub_toc_entry(
            label=label,
            blocks=blocks,
            src_by_id=src_by_id,
            search_start=search_start,
            toc_pages=toc_pages,
        )
        if matched_idx is None:
            continue

        start_idx = matched_idx
        ch_title = _publisher_entry_title(blocks, matched_idx, src_by_id) or label
        # Include immediately preceding standalone chapter number heading (e.g., "1" before "Where the $100 Million Came From")
        if matched_idx > search_start and blocks[matched_idx - 1].type == "heading":
            prev_txt = blocks[matched_idx - 1].text.strip()
            if is_noise_heading(prev_txt) and _PURE_NUMBER_OR_SYMBOL_RE.fullmatch(prev_txt):
                start_idx = matched_idx - 1
                num_clean = prev_txt.strip(" .")
                if num_clean and not re.match(
                    rf"^{re.escape(num_clean)}(?:\s*[\.\):：\-]|\s|$)", ch_title
                ):
                    ch_title = f"{num_clean}. {ch_title}"

        split_points.append((start_idx, ch_title))
        search_start = matched_idx + 1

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
) -> list[tuple[str, list[DocumentBlock]]]:
    """Collapse cover/repeated title pages/printed TOC into one intro section while keeping
    real frontmatter chapters (Foreword, Acknowledgments, Preface) if present."""
    result: list[tuple[str, list[DocumentBlock]]] = []
    cur_title = fallback_title
    title_heading_found = False
    # Prefer translated frontmatter title heading if it matches the book title
    for fb in front_blocks[:4]:
        if fb.type == "heading" and fb.text.strip() and _matches_any_meta(fb.text, title_candidates):
            cur_title = fb.text.strip().rstrip(":：")
            title_heading_found = True
            break
    if not title_heading_found:
        # If OCR starts mid-book, name the captured fragment from its own first heading
        # instead of presenting the publisher's Japanese book title as a TOC chapter.
        cur_title = next(
            (
                fb.text.strip()
                for fb in front_blocks
                if fb.type == "heading"
                and fb.text.strip()
                and not is_noise_heading(fb.text)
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


def group_blocks_into_chapters(
    blocks: list[DocumentBlock],
    lang_code: str = "vi",
    fallback_title: str = "Book",
    book_title: str = "",
    pub_title: str = "",
    book_author: str = "",
    publisher_toc: list[dict[str, Any]] | None = None,
    source_blocks: list[DocumentBlock] | None = None,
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
    toc_pages = _find_printed_toc_pages(blocks, src_by_id)
    title_candidates = _collect_title_candidates(
        blocks, src_by_id, fallback_title, book_title, pub_title
    )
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

    raw_chapters: list[tuple[str, list[DocumentBlock]]] = []
    cur_title = fallback_title or DEFAULT_INTRO_TITLES.get(lang_code, "Book")
    cur_blocks: list[DocumentBlock] = []
    started_real_chapter = False
    used_title_chapter = False

    i = 0
    while i < len(blocks):
        blk = blocks[i]
        if blk.type == "heading" and blk.level in split_levels and blk.text.strip():
            txt = blk.text.strip()
            src_txt = src_by_id[blk.id].text if blk.id in src_by_id else txt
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

            # Standalone number (e.g. "1") immediately followed by a real h1 chapter title on the same/next block
            if is_noise_heading(txt):
                if (
                    _PURE_NUMBER_OR_SYMBOL_RE.fullmatch(txt)
                    and i + 1 < len(blocks)
                    and blocks[i + 1].type == "heading"
                    and blocks[i + 1].level in split_levels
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
                cur_title = txt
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
