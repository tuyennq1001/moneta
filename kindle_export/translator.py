from __future__ import annotations

import difflib
import hashlib
import json
import re
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from .ai_providers import AIError, build_ai_adapter
from .config import AppSettings
from .models import DocumentBlock, MergedDocument, TranslatedDocument
from .storage import BookWorkspace, atomic_write_json, document_fingerprint

ProgressCallback = Callable[[dict[str, Any]], None]

TRANSLATION_STYLES = {
    "natural": "Tự nhiên",
    "novel": "Tiểu thuyết",
    "technical": "Khoa học / kỹ thuật",
    "guide": "Giáo trình / hướng dẫn",
}

TRANSLATION_STYLE_INSTRUCTIONS = {
    "natural": "Dùng câu văn tự nhiên, rõ nghĩa và trung thành với sắc thái của nguyên tác.",
    "novel": (
        "Giữ giọng kể, nhịp văn, hội thoại và cá tính nhân vật. "
        "Chọn cách xưng hô theo quan hệ nhân vật và giữ nhất quán xuyên suốt."
    ),
    "technical": (
        "Ưu tiên độ chính xác. Giữ nguyên ý nghĩa thuật ngữ, số liệu, đơn vị, "
        "công thức, chú thích và cấu trúc bảng."
    ),
    "guide": (
        "Ưu tiên câu rõ, dễ làm theo. Giữ nguyên thứ tự thao tác, ví dụ, "
        "cảnh báo và quan hệ giữa các bước."
    ),
}


def resolve_translation_style(
    adapter: Any,
    blocks: list[DocumentBlock],
    book_title: str,
    model: str,
    requested_style: str,
) -> str:
    if requested_style in TRANSLATION_STYLES:
        return requested_style

    sample_lines = [
        block.text.strip()
        for block in blocks
        if block.type in ("heading", "paragraph") and block.text.strip()
    ][:12]
    sample = "\n".join(sample_lines)[:6000]
    if not sample:
        return "natural"

    prompt = f"""Classify this book's translation style from its title, headings and source passages.
Choose exactly one label that best fits the book: novel, technical, guide, natural.
Use novel for fiction and literary narratives, technical for scientific or technical books,
guide for textbooks and instructional material, and natural when no category clearly fits.
Return the requested structured format with id "style" and text containing only that label.

TITLE: {book_title}
CONTENTS:
{sample}
"""
    try:
        items, _, _ = adapter.translate_batch(prompt, model=model)
        label = next(
            (
                str(item.get("text", "")).strip().lower()
                for item in items
                if item.get("id") == "style"
            ),
            "",
        )
        return label if label in TRANSLATION_STYLES else "natural"
    except Exception:
        return "natural"

LANGUAGE_NAMES = {
    "vi": "Vietnamese (Tiếng Việt)",
    "en": "English",
    "ja": "Japanese (日本語)",
    "zh": "Chinese (中文)",
    "ko": "Korean (한국어)",
    "fr": "French (Français)",
    "de": "German (Deutsch)",
}


_KATAKANA_RE = re.compile(r"[ァ-ヶー]{3,}")
_LATIN_NAME_RE = re.compile(r"\b[A-Z][A-Za-z]{3,}\b")
_TARGET_NAME_RE = re.compile(r"\b[A-ZĐ][A-Za-z]{3,}\b")


def _collect_term_candidates(blocks: list[DocumentBlock], max_terms: int = 80) -> list[tuple[str, str]]:
    """Frequent katakana / capitalized-latin terms (likely proper nouns) with one context snippet."""
    counter: Counter[str] = Counter()
    context: dict[str, str] = {}
    for b in blocks:
        if b.type not in ("paragraph", "heading") or not b.text:
            continue
        for m in list(_KATAKANA_RE.finditer(b.text)) + list(_LATIN_NAME_RE.finditer(b.text)):
            term = m.group(0)
            counter[term] += 1
            if term not in context:
                a = max(0, m.start() - 20)
                context[term] = b.text[a : m.end() + 20]
    ranked = [(t, n) for t, n in counter.most_common(max_terms * 2) if n >= 3][:max_terms]
    return [(t, context[t]) for t, _ in ranked]


def _build_glossary_prompt(cands: list[tuple[str, str]], book_title: str, target_label: str) -> str:
    lines = "\n".join(f"- {t}  (context: {c})" for t, c in cands)
    return f"""You are building a translation glossary for the book "{book_title}" -> {target_label}.
For each term below that is a person name, place name, organization, species/group name or recurring special term,
output ONE fixed {target_label} rendering (`target`) and a `category` (person/place/org/term).
Use a single consistent romanization/translation per term; different spellings of the same name must share one `target`.
Skip ordinary common words. Output ONLY entries for terms from this list (`source` must match exactly).

TERMS:
{lines}
"""


def _glossary_for_batch(glossary: list[dict[str, str]], batch: list[DocumentBlock]) -> list[dict[str, str]]:
    text = "\n".join(b.text for b in batch if b.text)
    return [g for g in glossary if g.get("source") and g["source"] in text]


def normalize_name_variants(blocks: list[DocumentBlock], glossary: list[dict[str, str]]) -> int:
    """Replace near-miss spellings (Lora -> Laura, Napaju -> Napage) of glossary targets. Returns #replacements."""
    targets = sorted({g["target"].strip() for g in glossary if _TARGET_NAME_RE.fullmatch(g.get("target", "").strip())})
    if not targets:
        return 0
    freq: Counter[str] = Counter()
    for b in blocks:
        for m in _TARGET_NAME_RE.finditer(b.text or ""):
            freq[m.group(0)] += 1
        for row in b.table_rows:
            for cell in row:
                for m in _TARGET_NAME_RE.finditer(cell or ""):
                    freq[m.group(0)] += 1

    mapping: dict[str, str] = {}
    for tok, n in freq.items():
        if tok in targets:
            continue
        best, best_r = None, 0.0
        for t in targets:
            if tok[0].lower() != t[0].lower() or abs(len(tok) - len(t)) > 2:
                continue
            r = difflib.SequenceMatcher(None, tok.lower(), t.lower()).ratio()
            if r > best_r:
                best, best_r = t, r
        # Only fold rarer variants into a clearly more frequent canonical form
        if best and best_r >= 0.65 and freq.get(best, 0) >= n:
            mapping[tok] = best
    if not mapping:
        return 0
    pat = re.compile(r"\b(" + "|".join(map(re.escape, mapping)) + r")\b")
    count = 0

    def _sub(m: re.Match) -> str:
        nonlocal count
        count += 1
        return mapping[m.group(1)]

    for b in blocks:
        if b.text:
            b.text = pat.sub(_sub, b.text)
        b.table_rows = [[pat.sub(_sub, c) for c in row] for row in b.table_rows]
    return count


def _split_into_chapters(blocks: list[DocumentBlock]) -> list[list[DocumentBlock]]:
    """Group blocks by top-level chapters so each chapter can be translated
    with sequential rolling context while chapters run in parallel."""
    if not blocks:
        return []
    chapters: list[list[DocumentBlock]] = []
    current: list[DocumentBlock] = []
    for blk in blocks:
        if blk.type == "heading" and blk.level == 1 and current:
            chapters.append(current)
            current = [blk]
        else:
            current.append(blk)
    if current:
        chapters.append(current)
    return chapters


def _make_batches(
    chapter_blocks: list[DocumentBlock], max_items: int = 16, max_chars: int = 3200
) -> list[list[DocumentBlock]]:
    batches: list[list[DocumentBlock]] = []
    cur: list[DocumentBlock] = []
    cur_chars = 0

    for blk in chapter_blocks:
        # Pure illustration without caption needs no translation API call
        if blk.type == "illustration" and not blk.text.strip():
            continue

        item_len = len(blk.text) + sum(len(cell) for row in blk.table_rows for cell in row)
        if cur and (len(cur) >= max_items or (cur_chars + item_len > max_chars)):
            batches.append(cur)
            cur = [blk]
            cur_chars = item_len
        else:
            cur.append(blk)
            cur_chars += item_len

    if cur:
        batches.append(cur)
    return batches


def _build_translation_prompt(
    batch: list[DocumentBlock],
    target_lang_label: str,
    book_title: str,
    rolling_context: list[tuple[str, str]],
    glossary: list[dict[str, str]] | None = None,
    translation_style: str = "natural",
) -> str:
    context_section = ""
    if glossary:
        gl = "\n".join(f"- {g['source']} => {g['target']}" for g in glossary)
        context_section += (
            "\nMANDATORY GLOSSARY (always use EXACTLY these renderings for names/terms, never vary spelling):\n"
            + gl
            + "\n"
        )
    if rolling_context:
        ctx_lines = [
            f"- Source: {src}\n  Translated: {dst}" for src, dst in rolling_context[-3:]
        ]
        context_section += (
            "\nPREVIOUS SENTENCES FOR PRONOUN / TERMINOLOGY CONSISTENCY (DO NOT INCLUDE IN OUTPUT):\n"
            + "\n".join(ctx_lines)
            + "\n"
        )

    payload_items = [
        {
            "id": b.id,
            "type": b.type,
            "text": b.text,
            "table_rows": b.table_rows,
        }
        for b in batch
    ]

    style_instructions = TRANSLATION_STYLE_INSTRUCTIONS.get(
        translation_style, TRANSLATION_STYLE_INSTRUCTIONS["natural"]
    )
    return f"""You are an expert book translator.
Translate the following structured book blocks from "{book_title}" into natural, fluent, publication-grade {target_lang_label}.
TRANSLATION STYLE: {TRANSLATION_STYLES.get(translation_style, TRANSLATION_STYLES["natural"])}
{style_instructions}

STRICT RULES:
1. Return EVERY item in `items` with the EXACT SAME `id` and in the EXACT SAME order ({len(batch)} items total). Never drop, merge, or summarize items.
2. Keep character pronouns, tone, register, and proper-noun transcriptions strictly consistent with the previous context.
3. For `table` blocks: translate every cell in `table_rows` preserving exact row/column counts, and translate `text` if non-empty. For non-table blocks, keep `table_rows` as `[]`.
4. Output ONLY the target language ({target_lang_label}) in `text` and `table_rows` (this is a single-language translated edition, NOT bilingual).
{context_section}
INPUT BLOCKS JSON:
{json.dumps(payload_items, ensure_ascii=False)}
"""


def _batch_cache_key(
    batch: list[DocumentBlock],
    target_lang: str,
    model: str,
    glossary_sig: str = "",
    provider: str = "",
    translation_style: str = "natural",
) -> str:
    raw = json.dumps(
        {
            "target": target_lang,
            "model": model,
            "provider": provider,
            "style": translation_style,
            "glossary": glossary_sig,
            "items": [(b.id, b.text, b.table_rows) for b in batch],
        },
        ensure_ascii=False,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def run_translation_preview(
    workspace: BookWorkspace,
    settings: AppSettings,
    target_lang: str,
    provider_override: str | None = None,
    model_override: str | None = None,
    translation_style: str = "natural",
) -> dict[str, Any]:
    if not workspace.merged_path.exists():
        raise RuntimeError("Chưa có dữ liệu OCR đã ghép. Hãy hoàn tất Bản gốc trước.")

    merged = MergedDocument.model_validate(
        json.loads(workspace.merged_path.read_text(encoding="utf-8"))
    )
    meta = workspace.load_metadata()
    adapter, provider_name = build_ai_adapter(settings, provider_override)
    if model_override is not None:
        model_name = model_override
    elif provider_name == "gemini_sub":
        model_name = settings.gemini_sub_model
    elif provider_name == "chatgpt_sub":
        model_name = settings.chatgpt_sub_model
    elif provider_name == "gemini":
        model_name = settings.gemini_translate_model
    else:
        model_name = settings.openai_translate_model

    sample_blocks: list[DocumentBlock] = []
    sample_chars = 0
    for block in merged.blocks:
        has_table_content = block.type == "table" and any(
            str(cell).strip() for row in block.table_rows for cell in row
        )
        if block.type not in ("heading", "paragraph", "table") or not (
            block.text.strip() or has_table_content
        ):
            continue
        if sample_blocks and sample_chars >= 1400:
            break
        sample_blocks.append(block)
        sample_chars += len(block.text)
        if len(sample_blocks) >= 6:
            break
    if not sample_blocks:
        raise RuntimeError("Không tìm thấy đoạn văn bản để tạo bản dịch thử.")

    resolved_style = resolve_translation_style(
        adapter, merged.blocks, meta.title, model_name, translation_style
    )
    target_code = target_lang.lower().strip()
    target_label = LANGUAGE_NAMES.get(target_code, target_lang)
    prompt = _build_translation_prompt(
        batch=sample_blocks,
        target_lang_label=target_label,
        book_title=meta.title,
        rolling_context=[],
        translation_style=resolved_style,
    )
    translated_items, _, _ = adapter.translate_batch(prompt, model=model_name)
    by_id = {str(item.get("id", "")): item for item in translated_items}
    missing_ids = [block.id for block in sample_blocks if block.id not in by_id]
    if missing_ids:
        raise AIError(f"Bản dịch thử thiếu đoạn: {', '.join(missing_ids)}")

    return {
        "provider": provider_name,
        "model": model_name,
        "translation_style": translation_style,
        "resolved_translation_style": resolved_style,
        "source_blocks": [
            {
                "id": block.id,
                "type": block.type,
                "text": block.text,
                "table_rows": block.table_rows,
            }
            for block in sample_blocks
        ],
        "translated_blocks": [
            {
                "id": block.id,
                "type": block.type,
                "text": str(by_id[block.id].get("text", "") or ""),
                "table_rows": by_id[block.id].get("table_rows") or [],
            }
            for block in sample_blocks
        ],
    }


def run_translation_pipeline(
    workspace: BookWorkspace,
    settings: AppSettings,
    target_lang: str = "vi",
    provider_override: str | None = None,
    model_override: str | None = None,
    translation_style: str = "natural",
    resolved_translation_style: str | None = None,
    translation_id: str | None = None,
    workers: int | None = None,
    force: bool = False,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> TranslatedDocument:
    if not workspace.merged_path.exists():
        raise RuntimeError("Chưa có dữ liệu OCR đã ghép câu (merged.json). Hãy chạy bước OCR trước.")

    merged = MergedDocument.model_validate(
        json.loads(workspace.merged_path.read_text(encoding="utf-8"))
    )
    meta = workspace.load_metadata()

    adapter, provider_name = build_ai_adapter(settings, provider_override)
    if model_override is not None:
        model_name = model_override
    elif provider_name == "gemini_sub":
        model_name = settings.gemini_sub_model
    elif provider_name == "chatgpt_sub":
        model_name = settings.chatgpt_sub_model
    elif provider_name == "gemini":
        model_name = settings.gemini_translate_model
    else:
        model_name = settings.openai_translate_model

    max_workers = max(1, workers or settings.translate_workers)
    if provider_name in ("gemini_sub", "chatgpt_sub"):
        max_workers = min(max_workers, 2)
    target_code = target_lang.lower().strip()
    target_label = LANGUAGE_NAMES.get(target_code, target_lang)
    resolved_style = resolved_translation_style or resolve_translation_style(
        adapter, merged.blocks, meta.title, model_name, translation_style
    )

    cache_dir = workspace.translation_cache_dir(target_code)
    glossary_path = cache_dir / "glossary.json"
    glossary: list[dict[str, str]] = []
    if not force and glossary_path.exists():
        try:
            glossary = json.loads(glossary_path.read_text(encoding="utf-8")).get("entries", [])
        except Exception:
            glossary = []
    if not glossary and hasattr(adapter, "extract_glossary"):
        cands = _collect_term_candidates(merged.blocks)
        if cands:
            if progress_cb:
                progress_cb({"phase": "translating", "message": f"Đang lập bảng thuật ngữ ({len(cands)} tên/thuật ngữ)..."})
            try:
                entries, _, _ = adapter.extract_glossary(
                    _build_glossary_prompt(cands, meta.title, target_label), model=model_name
                )
                valid = {t for t, _ in cands}
                glossary = [
                    {"source": e["source"], "target": e["target"].strip(), "category": e.get("category", "")}
                    for e in entries
                    if e.get("source") in valid and str(e.get("target", "")).strip()
                ]
                atomic_write_json(glossary_path, {"entries": glossary})
            except Exception:
                glossary = []  # glossary is best-effort; never block translation
    glossary_sig = hashlib.sha1(
        json.dumps(glossary, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:8] if glossary else ""
    chapters = _split_into_chapters(merged.blocks)
    chapter_batches = [_make_batches(ch) for ch in chapters]
    total_batches = sum(len(b) for b in chapter_batches)

    if total_batches == 0:
        out_doc = TranslatedDocument(
            book_id=workspace.book_id,
            source_language=merged.detected_language,
            target_language=target_code,
            provider=provider_name,
            model=model_name,
            cover_rel_path=merged.cover_rel_path,
            translation_id=translation_id or uuid.uuid4().hex[:12],
            translation_style=translation_style,
            resolved_translation_style=resolved_style,
            source_fingerprint=merged.content_fingerprint or document_fingerprint(merged.blocks),
            blocks=merged.blocks,
        )
        output_path = (
            workspace.translation_run_document_path(out_doc.translation_id)
            if translation_id
            else workspace.translated_doc_path(target_code)
        )
        atomic_write_json(output_path, out_doc.model_dump())
        return out_doc

    progress_lock = threading.Lock()
    done_batches = 0
    total_in_tokens = 0
    total_out_tokens = 0
    translated_map: dict[str, tuple[str, list[list[str]]]] = {}

    if progress_cb:
        progress_cb(
            {
                "phase": "translating",
                "message": f"Đang dịch sang {target_label} bằng {provider_name}/{model_name} ({total_batches} cụm đoạn)...",
                "done": 0,
                "total": total_batches,
                "input_tokens": 0,
                "output_tokens": 0,
            }
        )

    def _translate_chapter(batches: list[list[DocumentBlock]]) -> None:
        nonlocal done_batches, total_in_tokens, total_out_tokens
        rolling_ctx: list[tuple[str, str]] = []

        for batch in batches:
            if stop_event and stop_event.is_set():
                raise RuntimeError("Đã dừng tiến trình dịch theo yêu cầu.")

            ckey = _batch_cache_key(
                batch,
                target_code,
                model_name,
                glossary_sig,
                provider=provider_name,
                translation_style=resolved_style,
            )
            cfile: Path = cache_dir / f"batch_{ckey}.json"
            cached_items: list[dict[str, Any]] | None = None

            if not force and cfile.exists():
                try:
                    loaded = json.loads(cfile.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and len(loaded.get("items", [])) == len(batch):
                        cached_items = loaded["items"]
                except Exception:
                    cached_items = None

            in_tok = 0
            out_tok = 0
            if cached_items is None:
                prompt = _build_translation_prompt(
                    batch=batch,
                    target_lang_label=target_label,
                    book_title=meta.title,
                    rolling_context=rolling_ctx,
                    glossary=_glossary_for_batch(glossary, batch),
                    translation_style=resolved_style,
                )
                items, in_tok, out_tok = adapter.translate_batch(prompt, model=model_name)
                by_id = {str(it.get("id", "")): it for it in items}
                missing_ids = [b.id for b in batch if b.id not in by_id]
                if missing_ids:
                    # Retry once if model skipped an ID
                    items, in_tok2, out_tok2 = adapter.translate_batch(prompt, model=model_name)
                    in_tok += in_tok2
                    out_tok += out_tok2
                    by_id = {str(it.get("id", "")): it for it in items}
                    missing_ids = [b.id for b in batch if b.id not in by_id]
                    if missing_ids:
                        raise AIError(
                            f"Model làm thiếu ID đoạn khi dịch: {', '.join(missing_ids)}"
                        )
                ordered_items = [by_id[b.id] for b in batch]
                atomic_write_json(cfile, {"items": ordered_items})
                cached_items = ordered_items

            with progress_lock:
                for src_blk, tr_item in zip(batch, cached_items):
                    tr_text = str(tr_item.get("text", "") or "").strip()
                    tr_rows = tr_item.get("table_rows") or []
                    translated_map[src_blk.id] = (tr_text, tr_rows)
                    if src_blk.text and tr_text:
                        rolling_ctx.append((src_blk.text, tr_text))

                done_batches += 1
                total_in_tokens += in_tok
                total_out_tokens += out_tok
                if progress_cb:
                    progress_cb(
                        {
                            "phase": "translating",
                            "message": f"Đã dịch {done_batches}/{total_batches} cụm đoạn sang {target_label}",
                            "done": done_batches,
                            "total": total_batches,
                            "input_tokens": total_in_tokens,
                            "output_tokens": total_out_tokens,
                        }
                    )

    non_empty_chapters = [b for b in chapter_batches if b]
    with ThreadPoolExecutor(max_workers=min(max_workers, len(non_empty_chapters))) as pool:
        futs = [pool.submit(_translate_chapter, ch_b) for ch_b in non_empty_chapters]
        for f in as_completed(futs):
            f.result()

    final_blocks: list[DocumentBlock] = []
    for blk in merged.blocks:
        if blk.id in translated_map:
            tr_text, tr_rows = translated_map[blk.id]
            final_blocks.append(
                blk.model_copy(
                    update={
                        "text": tr_text if tr_text else blk.text,
                        "table_rows": tr_rows if blk.type == "table" and tr_rows else blk.table_rows,
                    }
                )
            )
        else:
            final_blocks.append(blk)

    if glossary:
        normalize_name_variants(final_blocks, glossary)

    out_doc = TranslatedDocument(
        book_id=workspace.book_id,
        source_language=merged.detected_language,
        target_language=target_code,
        provider=provider_name,
        model=model_name,
        translation_id=translation_id or uuid.uuid4().hex[:12],
        translation_style=translation_style,
        resolved_translation_style=resolved_style,
        cover_rel_path=merged.cover_rel_path,
        source_fingerprint=merged.content_fingerprint or document_fingerprint(merged.blocks),
        glossary=glossary,
        blocks=final_blocks,
    )
    output_path = (
        workspace.translation_run_document_path(out_doc.translation_id)
        if translation_id
        else workspace.translated_doc_path(target_code)
    )
    atomic_write_json(output_path, out_doc.model_dump())
    return out_doc
