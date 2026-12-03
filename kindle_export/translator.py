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
from .translation_styles import (
    BUILTIN_TRANSLATION_STYLES,
    TranslationStyleDefinition,
    compile_translation_prompt,
    compute_prompt_config_hash,
    get_style_by_id,
    resolve_effective_style,
    validate_system_prompt_template,
)

ProgressCallback = Callable[[dict[str, Any]], None]

TRANSLATION_STYLES = {
    style.id: style.name for style in BUILTIN_TRANSLATION_STYLES
}

TRANSLATION_STYLE_INSTRUCTIONS = {
    style.id: style.style_prompt for style in BUILTIN_TRANSLATION_STYLES
}


def resolve_translation_style(
    adapter: Any,
    blocks: list[DocumentBlock],
    book_title: str,
    model: str,
    requested_style: str,
    settings: Any = None,
) -> str:
    req = (requested_style or "").strip()
    if req and req != "auto":
        if get_style_by_id(req, settings) is not None:
            return req
        return "natural"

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
    preserve_markdown: bool = False,
    source_lang_label: str = "",
    settings: Any = None,
    style_def: TranslationStyleDefinition | None = None,
    book_notes: str = "",
    system_prompt_template: str | None = None,
) -> str:
    payload_items = [
        {
            "id": b.id,
            "type": b.type,
            "text": b.text,
            "table_rows": b.table_rows,
        }
        for b in batch
    ]
    resolved_def = style_def or resolve_effective_style(translation_style, settings)
    template = (
        system_prompt_template
        if system_prompt_template is not None
        else getattr(settings, "system_prompt_template", "")
    )
    compiled, _ = compile_translation_prompt(
        payload_items=payload_items,
        target_lang_label=target_lang_label,
        book_title=book_title,
        style=resolved_def,
        source_lang_label=source_lang_label,
        rolling_context=rolling_context,
        glossary=glossary,
        book_notes=book_notes,
        preserve_markdown=preserve_markdown,
        system_prompt_template=template,
    )
    return compiled


def translate_book_title(
    adapter: Any,
    book_title: str,
    target_lang: str,
    model: str,
    translation_style: str = "natural",
    glossary: list[dict[str, str]] | None = None,
    settings: Any = None,
    book_notes: str = "",
) -> str:
    """Translate only a book's title using the same structured provider contract."""
    source_title = (book_title or "").strip()
    if not source_title:
        raise AIError("Không có tên sách để dịch.")
    target_label = LANGUAGE_NAMES.get(target_lang.lower().strip(), target_lang)
    title_block = DocumentBlock(id="book-title", type="heading", level=1, text=source_title)
    prompt = (
        f"This single block is the book's title, not body text. Translate it into {target_label}. "
        "Translate readable Japanese wording instead of copying it unchanged. Preserve proper names "
        "and established brands with a natural target-language rendering. Return no explanation.\n\n"
        + _build_translation_prompt(
            batch=[title_block],
            target_lang_label=target_label,
            book_title=source_title,
            rolling_context=[],
            glossary=glossary,
            translation_style=translation_style,
            settings=settings,
            book_notes=book_notes,
        )
    )
    translated_items, _, _ = adapter.translate_batch(prompt, model=model)
    translated_title = next(
        (
            str(item.get("text", "") or "").strip()
            for item in translated_items
            if str(item.get("id", "")) == title_block.id
        ),
        "",
    )
    if not translated_title:
        raise AIError("AI không trả về tiêu đề sách đã dịch.")
    return translated_title


_JAPANESE_RUN_RE = re.compile(r"[ぁ-ゖァ-ヺ一-龯々〆ヵヶ]{2,}")


def _contains_japanese_text(value: str) -> bool:
    return bool(_JAPANESE_RUN_RE.search(value or ""))


def _japanese_audit_batches(
    records: list[dict[str, Any]], max_items: int = 12, max_chars: int = 10000
) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    char_count = 0
    for record in records:
        size = len(json.dumps(record, ensure_ascii=False))
        if current and (len(current) >= max_items or char_count + size > max_chars):
            batches.append(current)
            current = []
            char_count = 0
        current.append(record)
        char_count += size
    if current:
        batches.append(current)
    return batches


def audit_and_repair_japanese_residuals(
    *,
    source_blocks: list[DocumentBlock],
    translated_blocks: list[DocumentBlock],
    adapter: Any,
    model: str,
    target_lang_label: str,
    book_title: str,
    translation_style: str = "natural",
    glossary: list[dict[str, str]] | None = None,
    preserve_markdown: bool = False,
    settings: Any = None,
    book_notes: str = "",
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> tuple[list[DocumentBlock], dict[str, Any]]:
    """Find likely Japanese remnants, let AI classify intent, and repair confirmed misses."""
    source_by_id = {block.id: block for block in source_blocks}
    translated_by_id = {block.id: block for block in translated_blocks}
    ordered_ids = [block.id for block in translated_blocks]
    candidates: list[dict[str, Any]] = []

    for index, translated in enumerate(translated_blocks):
        source = source_by_id.get(translated.id)
        if not source:
            continue
        contains_residual = _contains_japanese_text(translated.text) or any(
            _contains_japanese_text(cell)
            for row in translated.table_rows
            for cell in row
        )
        if not contains_residual:
            continue

        def _context_at(offset: int) -> dict[str, str]:
            if offset < 0 or offset >= len(ordered_ids):
                return {}
            neighbor_id = ordered_ids[offset]
            neighbor_source = source_by_id.get(neighbor_id)
            neighbor_translation = translated_by_id.get(neighbor_id)
            if not neighbor_source or not neighbor_translation:
                return {}
            return {
                "source": (neighbor_source.text or "")[:350],
                "translation": (neighbor_translation.text or "")[:350],
            }

        candidates.append(
            {
                "id": translated.id,
                "type": translated.type,
                "source": source.text,
                "source_table_rows": source.table_rows,
                "translation": translated.text,
                "translation_table_rows": translated.table_rows,
                "previous_context": _context_at(index - 1),
                "next_context": _context_at(index + 1),
            }
        )

    if not candidates:
        return translated_blocks, {
            "status": "completed",
            "scanned_blocks": len(translated_blocks),
            "candidate_blocks": 0,
            "repaired_blocks": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }

    total_input_tokens = 0
    total_output_tokens = 0
    classifier_prompt = f"""You are auditing the {target_lang_label} translation of the Japanese book {book_title!r} for accidental untranslated Japanese.
For each candidate, compare the original source and current translation, using nearby context when needed.
Mark REPAIR only when ordinary source content was accidentally left in Japanese or a Japanese phrase was mixed into translated prose.
Mark KEEP for names, established romanizations, quotations intentionally teaching/discussing Japanese, culturally meaningful terms, sound effects, and any deliberate Japanese text. Do not treat Japanese characters alone as an error.
Return every candidate id exactly once. In each output item's `text`, return only REPAIR or KEEP; `table_rows` must be [].

CANDIDATES:
"""
    style_def = resolve_effective_style(translation_style, settings)
    notes_line = (
        f"\nBOOK-SPECIFIC TRANSLATION NOTES: {book_notes.strip()}"
        if (book_notes or "").strip()
        else ""
    )
    repair_prompt_prefix = f"""You are repairing confirmed omissions in the {target_lang_label} translation of the Japanese book {book_title!r}.
Only these blocks were classified as having accidental Japanese left untranslated. Translate from the original source and use the existing translation and nearby context to preserve the already-correct wording. Make the smallest necessary changes; do not rewrite unrelated sentences.
Keep personal/place names, approved glossary forms, deliberate Japanese quotations/examples, and meaningful sound effects as they are. Preserve paragraph meaning and table row/column counts. Follow this style: {style_def.name}.
{style_def.style_prompt}{notes_line}
{"Preserve Markdown emphasis, inline code, links, and link destinations from the existing translation." if preserve_markdown else ""}
"""
    glossary_entries = glossary or []
    if glossary_entries:
        glossary_lines = "\n".join(
            f"- {entry['source']} => {entry['target']}"
            for entry in glossary_entries
            if entry.get("source") and entry.get("target")
        )
        repair_prompt_prefix += f"\nMANDATORY GLOSSARY (use exact target forms):\n{glossary_lines}\n"

    repair_ids: set[str] = set()
    batches = _japanese_audit_batches(candidates)
    for batch_index, batch in enumerate(batches, start=1):
        if stop_event and stop_event.is_set():
            raise RuntimeError("Đã dừng rà soát theo yêu cầu.")
        prompt = (
            classifier_prompt
            + json.dumps(batch, ensure_ascii=False)
            + '\n\nReturn the requested structured format now.'
        )
        items, in_tok, out_tok = adapter.translate_batch(prompt, model=model)
        total_input_tokens += in_tok
        total_output_tokens += out_tok
        decisions = {str(item.get("id", "")): str(item.get("text", "")).strip().upper() for item in items}
        missing = [record for record in batch if record["id"] not in decisions]
        if missing:
            retry_prompt = (
                classifier_prompt
                + json.dumps(missing, ensure_ascii=False)
                + '\n\nReturn every requested id. Return only REPAIR or KEEP.'
            )
            retry_items, in_tok, out_tok = adapter.translate_batch(retry_prompt, model=model)
            total_input_tokens += in_tok
            total_output_tokens += out_tok
            decisions.update(
                {
                    str(item.get("id", "")): str(item.get("text", "")).strip().upper()
                    for item in retry_items
                }
            )
        if any(record["id"] not in decisions for record in batch):
            raise AIError("AI audit không trả đủ ID đoạn để phân loại an toàn.")
        repair_ids.update(
            record["id"]
            for record in batch
            if decisions.get(record["id"], "") == "REPAIR"
        )
        if progress_cb:
            progress_cb(
                {
                    "phase": "quality_scan",
                    "message": f"Đang rà chữ Nhật còn sót: {batch_index}/{len(batches)} nhóm",
                    "done": batch_index,
                    "total": len(batches),
                    "input_tokens": total_input_tokens,
                    "output_tokens": total_output_tokens,
                }
            )

    if not repair_ids:
        return translated_blocks, {
            "status": "completed",
            "scanned_blocks": len(translated_blocks),
            "candidate_blocks": len(candidates),
            "repaired_blocks": 0,
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
        }

    records_by_id = {record["id"]: record for record in candidates}
    repair_records = [records_by_id[block_id] for block_id in repair_ids]
    repaired_map: dict[str, dict[str, Any]] = {}
    repair_batches = _japanese_audit_batches(repair_records, max_items=8, max_chars=9000)
    for batch_index, batch in enumerate(repair_batches, start=1):
        if stop_event and stop_event.is_set():
            raise RuntimeError("Đã dừng rà soát theo yêu cầu.")
        prompt = (
            repair_prompt_prefix
            + "\nINPUT BLOCKS JSON (return the standard items with id, text, table_rows):\n"
            + json.dumps(batch, ensure_ascii=False)
            + "\n\nReturn every id exactly once and only the repaired target-language content."
        )
        items, in_tok, out_tok = adapter.translate_batch(prompt, model=model)
        total_input_tokens += in_tok
        total_output_tokens += out_tok
        expected_ids = {record["id"] for record in batch}
        repaired_map.update(
            {
                str(item.get("id", "")): item
                for item in items
                if item.get("id") and str(item.get("id")) in expected_ids
            }
        )
        missing = [record for record in batch if record["id"] not in repaired_map]
        if missing:
            retry_prompt = (
                repair_prompt_prefix
                + "\nReturn the following omitted IDs exactly once:\n"
                + json.dumps(missing, ensure_ascii=False)
            )
            retry_items, in_tok, out_tok = adapter.translate_batch(retry_prompt, model=model)
            total_input_tokens += in_tok
            total_output_tokens += out_tok
            repaired_map.update(
                {
                    str(item.get("id", "")): item
                    for item in retry_items
                    if item.get("id") and str(item.get("id")) in expected_ids
                }
            )
        if any(record["id"] not in repaired_map for record in batch):
            raise AIError("AI sửa thiếu ID đoạn; bản dịch hiện tại được giữ nguyên.")
        if progress_cb:
            progress_cb(
                {
                    "phase": "quality_repair",
                    "message": f"Đang dịch lại đoạn lỗi: {batch_index}/{len(repair_batches)} nhóm",
                    "done": batch_index,
                    "total": len(repair_batches),
                    "input_tokens": total_input_tokens,
                    "output_tokens": total_output_tokens,
                }
            )

    result: list[DocumentBlock] = []
    changed_ids: set[str] = set()
    for block in translated_blocks:
        item = repaired_map.get(block.id)
        if not item:
            result.append(block)
            continue
        returned_text = str(item.get("text", "") or "").strip()
        if block.text and not returned_text:
            raise AIError(f"AI trả về đoạn rỗng ở {block.id}; bản dịch hiện tại được giữ nguyên.")
        new_text = returned_text or block.text
        new_rows = item.get("table_rows") or []
        if block.type == "table" and new_rows:
            old_shape = [len(row) for row in block.table_rows]
            new_shape = [len(row) for row in new_rows]
            if new_shape != old_shape:
                raise AIError(f"AI làm đổi cấu trúc bảng ở đoạn {block.id}; bản dịch hiện tại được giữ nguyên.")
        elif block.type == "table" and block.table_rows:
            raise AIError(f"AI bỏ thiếu ô bảng ở đoạn {block.id}; bản dịch hiện tại được giữ nguyên.")
        else:
            new_rows = block.table_rows
        updated = block.model_copy(update={"text": new_text, "table_rows": new_rows})
        if updated.text != block.text or updated.table_rows != block.table_rows:
            changed_ids.add(block.id)
        result.append(updated)

    return result, {
        "status": "completed",
        "scanned_blocks": len(translated_blocks),
        "candidate_blocks": len(candidates),
        "repair_candidates": len(repair_ids),
        "repaired_blocks": len(changed_ids),
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
    }


def _batch_cache_key(
    batch: list[DocumentBlock],
    target_lang: str,
    model: str,
    glossary_sig: str = "",
    provider: str = "",
    translation_style: str = "natural",
    prompt_hash: str = "",
) -> str:
    raw = json.dumps(
        {
            "target": target_lang,
            "model": model,
            "provider": provider,
            "style": translation_style,
            "prompt_hash": prompt_hash,
            "glossary": glossary_sig,
            "items": [(b.id, b.text, b.table_rows) for b in batch],
        },
        ensure_ascii=False,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _shared_batch_cache_key(
    batch: list[DocumentBlock],
    target_lang: str,
    glossary_sig: str = "",
    translation_style: str = "natural",
    prompt_hash: str = "",
) -> str:
    """Provider- and model-agnostic batch key for resuming interrupted runs."""
    raw = json.dumps(
        {
            "target": target_lang,
            "style": translation_style,
            "prompt_hash": prompt_hash,
            "glossary": glossary_sig,
            "items": [(b.id, b.text, b.table_rows) for b in batch],
        },
        ensure_ascii=False,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _load_completed_run_tokens(cache_dir: Path) -> list[str]:
    marker = cache_dir / ".completed.json"
    if not marker.is_file():
        return []
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return [str(tok) for tok in data.get("completed_run_tokens", []) if tok]
    except Exception:
        return []
    return []


def _mark_run_completed(cache_dir: Path, tokens: set[str]) -> None:
    clean_tokens = [tok for tok in tokens if tok]
    if not clean_tokens:
        return
    existing = _load_completed_run_tokens(cache_dir)
    merged = existing + [tok for tok in clean_tokens if tok not in existing]
    atomic_write_json(
        cache_dir / ".completed.json",
        {"completed_run_tokens": merged[-200:]},
    )


def _read_valid_cached_batch(path: Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("items"), list):
            return loaded
    except Exception:
        return None
    return None


def _load_partial_shared_cache(
    workspace: BookWorkspace,
    cache_dir: Path,
    target_code: str,
    translation_id: str | None,
) -> dict[str, tuple[list[dict[str, Any]], str]]:
    """Load reusable cross-provider batches for this interrupted run or incomplete cache."""
    shared_map: dict[str, tuple[list[dict[str, Any]], str]] = {}

    if translation_id:
        run_batches_dir = workspace.translation_run_batches_dir(translation_id)
        if run_batches_dir.is_dir():
            for bf in sorted(run_batches_dir.glob("batch_*.json")):
                loaded = _read_valid_cached_batch(bf)
                if not loaded:
                    continue
                shared_key = str(loaded.get("shared_key") or bf.stem.removeprefix("batch_"))
                if shared_key:
                    shared_map[shared_key] = (
                        loaded["items"],
                        str(loaded.get("run_token") or ""),
                    )

    completed_tokens = set(_load_completed_run_tokens(cache_dir))
    doc_path = workspace.translated_doc_path(target_code)
    doc_mtime = doc_path.stat().st_mtime if doc_path.exists() else 0.0

    candidates: list[tuple[float, Path]] = []
    for bf in cache_dir.glob("batch_*.json"):
        try:
            candidates.append((bf.stat().st_mtime, bf))
        except OSError:
            continue
    candidates.sort(key=lambda item: item[0], reverse=True)

    for bf_mtime, bf in candidates:
        loaded = _read_valid_cached_batch(bf)
        if not loaded:
            continue
        file_token = str(loaded.get("run_token") or "")
        if file_token:
            if file_token in completed_tokens:
                continue
        elif doc_mtime > 0.0 and bf_mtime <= doc_mtime:
            continue
        shared_key = str(loaded.get("shared_key") or "")
        if shared_key and shared_key not in shared_map:
            shared_map[shared_key] = (loaded["items"], file_token)

    return shared_map


def _resolve_translation_model(
    settings: AppSettings, provider_name: str, model_override: str | None = None
) -> str:
    if model_override is not None:
        return model_override
    if provider_name == "gemini_sub":
        return settings.gemini_sub_model
    if provider_name == "chatgpt_sub":
        return settings.chatgpt_sub_model
    if provider_name == "gemini":
        return settings.gemini_translate_model
    return settings.openai_translate_model


def _latest_original_epub_source(workspace: BookWorkspace) -> MergedDocument | None:
    try:
        sources = [
            source
            for source in workspace.list_source_versions()
            if source.get("source_format") == "epub" and source.get("is_complete")
        ]
        if not sources:
            return None
        selected = next((source for source in sources if source.get("is_current")), sources[0])
        return workspace.load_source_version(str(selected["source_version_id"]))
    except (OSError, ValueError, KeyError):
        return None


def run_translation_preview(
    workspace: BookWorkspace,
    settings: AppSettings,
    target_lang: str,
    provider_override: str | None = None,
    model_override: str | None = None,
    translation_style: str = "natural",
    source_document: MergedDocument | None = None,
    book_notes: str = "",
) -> dict[str, Any]:
    source_document = source_document or _latest_original_epub_source(workspace)
    if source_document is None and not workspace.merged_path.exists():
        raise RuntimeError("Chưa có dữ liệu OCR đã ghép. Hãy hoàn tất Bản gốc trước.")

    merged = source_document or MergedDocument.model_validate(
        json.loads(workspace.merged_path.read_text(encoding="utf-8"))
    )
    meta = workspace.load_metadata()
    adapter, provider_name = build_ai_adapter(settings, provider_override)
    model_name = _resolve_translation_model(settings, provider_name, model_override)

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
        adapter, merged.blocks, meta.title, model_name, translation_style, settings=settings
    )
    style_def = resolve_effective_style(resolved_style, settings)
    source_code = (merged.detected_language or "").lower().strip()
    source_label = LANGUAGE_NAMES.get(source_code, merged.detected_language or "")
    target_code = target_lang.lower().strip()
    target_label = LANGUAGE_NAMES.get(target_code, target_lang)
    preserve_md = merged.source_format == "markdown"
    prompt_hash = compute_prompt_config_hash(
        getattr(settings, "system_prompt_template", ""),
        style_def,
        book_notes=book_notes,
        preserve_markdown=preserve_md,
    )
    prompt = _build_translation_prompt(
        batch=sample_blocks,
        target_lang_label=target_label,
        book_title=meta.title,
        rolling_context=[],
        translation_style=resolved_style,
        preserve_markdown=preserve_md,
        source_lang_label=source_label,
        settings=settings,
        style_def=style_def,
        book_notes=book_notes,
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
        "resolved_translation_style_name": style_def.name,
        "translation_notes": book_notes,
        "prompt_hash": prompt_hash,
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


def run_style_quick_test(
    settings: AppSettings,
    sample_text: str,
    target_lang: str = "vi",
    source_lang: str = "ja",
    style_def: TranslationStyleDefinition | None = None,
    system_prompt_template: str = "",
    book_notes: str = "",
    provider_override: str | None = None,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Run a quick sample translation in Settings to verify style tone and JSON contract."""
    paragraphs = [line.strip() for line in re.split(r"\n\s*\n|\n", sample_text or "") if line.strip()][:8]
    if not paragraphs:
        raise ValueError("Hãy nhập ít nhất 1 đoạn văn mẫu để thử dịch.")

    active_style = style_def or resolve_effective_style("natural", settings)
    source_code = (source_lang or "ja").lower().strip()
    source_label = LANGUAGE_NAMES.get(source_code, source_lang)
    target_code = (target_lang or "vi").lower().strip()
    target_label = LANGUAGE_NAMES.get(target_code, target_lang)

    blocks = [
        DocumentBlock(id=f"test_{idx}", type="paragraph", text=paragraph)
        for idx, paragraph in enumerate(paragraphs, start=1)
    ]
    payload_items = [
        {"id": b.id, "type": b.type, "text": b.text, "table_rows": []}
        for b in blocks
    ]
    compiled_prompt, prompt_hash = compile_translation_prompt(
        payload_items=payload_items,
        target_lang_label=target_label,
        book_title="Đoạn mẫu thử nghiệm",
        style=active_style,
        source_lang_label=source_label,
        book_notes=book_notes,
        system_prompt_template=system_prompt_template,
    )

    adapter, provider_name = build_ai_adapter(settings, provider_override)
    model_name = _resolve_translation_model(settings, provider_name, model_override)
    translated_items, in_tok, out_tok = adapter.translate_batch(compiled_prompt, model=model_name)

    by_id = {str(item.get("id", "")): item for item in translated_items}
    missing_ids = [
        b.id
        for b in blocks
        if b.id not in by_id or not str(by_id[b.id].get("text", "") or "").strip()
    ]
    result_items = [
        {
            "id": b.id,
            "source": b.text,
            "translated": str(by_id.get(b.id, {}).get("text", "") or "").strip(),
        }
        for b in blocks
    ]
    return {
        "provider": provider_name,
        "model": model_name,
        "style_id": active_style.id,
        "style_name": active_style.name,
        "prompt_hash": prompt_hash,
        "compiled_prompt": compiled_prompt,
        "warnings": validate_system_prompt_template(system_prompt_template),
        "json_valid": len(missing_ids) == 0,
        "missing_ids": missing_ids,
        "items": result_items,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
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
    source_document: MergedDocument | None = None,
    book_notes: str = "",
) -> TranslatedDocument:
    source_document = source_document or _latest_original_epub_source(workspace)
    if source_document is None and not workspace.merged_path.exists():
        raise RuntimeError("Chưa có dữ liệu OCR đã ghép câu (merged.json). Hãy chạy bước OCR trước.")

    merged = source_document or MergedDocument.model_validate(
        json.loads(workspace.merged_path.read_text(encoding="utf-8"))
    )
    meta = workspace.load_metadata()

    adapter, provider_name = build_ai_adapter(settings, provider_override)
    model_name = _resolve_translation_model(settings, provider_name, model_override)

    max_workers = max(1, workers or settings.translate_workers)
    if provider_name in ("gemini_sub", "chatgpt_sub"):
        max_workers = min(max_workers, 2)
    source_code = (merged.detected_language or "").lower().strip()
    source_label = LANGUAGE_NAMES.get(source_code, merged.detected_language or "")
    target_code = target_lang.lower().strip()
    target_label = LANGUAGE_NAMES.get(target_code, target_lang)
    resolved_style = resolved_translation_style or resolve_translation_style(
        adapter, merged.blocks, meta.title, model_name, translation_style, settings=settings
    )
    style_def = resolve_effective_style(resolved_style, settings)
    preserve_md = merged.source_format == "markdown"
    prompt_hash = compute_prompt_config_hash(
        getattr(settings, "system_prompt_template", ""),
        style_def,
        book_notes=book_notes,
        preserve_markdown=preserve_md,
    )

    cache_dir = workspace.translation_cache_dir(target_code)
    if merged.source_format in {"markdown", "epub"}:
        source_fingerprint = document_fingerprint(merged.blocks)
        cache_dir = cache_dir / "sources" / source_fingerprint[:16]
        cache_dir.mkdir(parents=True, exist_ok=True)
    run_token = translation_id or f"anon_{uuid.uuid4().hex[:12]}"
    run_batches_dir = (
        workspace.translation_run_batches_dir(translation_id) if translation_id else None
    )
    run_title_path = (
        workspace.translation_run_title_path(translation_id) if translation_id else None
    )
    if force and run_batches_dir and run_batches_dir.is_dir():
        for stale_batch in run_batches_dir.glob("batch_*.json"):
            try:
                stale_batch.unlink()
            except OSError:
                pass
    if force and run_title_path and run_title_path.is_file():
        try:
            run_title_path.unlink()
        except OSError:
            pass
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
    source_fingerprint = merged.content_fingerprint or document_fingerprint(merged.blocks)
    translated_title = ""
    existing_title_path = workspace.translated_doc_path(target_code)
    if existing_title_path.is_file():
        try:
            existing_translation = TranslatedDocument.model_validate(
                json.loads(existing_title_path.read_text(encoding="utf-8"))
            )
            if (
                existing_translation.target_language.lower() == target_code
                and existing_translation.source_fingerprint == source_fingerprint
                and existing_translation.source_book_title.strip() == meta.title.strip()
                and (
                    existing_translation.prompt_hash == prompt_hash
                    if existing_translation.prompt_hash
                    else (
                        (existing_translation.resolved_translation_style or existing_translation.translation_style)
                        == resolved_style
                    )
                )
            ):
                translated_title = existing_translation.translated_title.strip()
        except Exception:
            pass
    if not translated_title and not force and run_title_path and run_title_path.is_file():
        try:
            saved_title = json.loads(run_title_path.read_text(encoding="utf-8"))
            if (
                isinstance(saved_title, dict)
                and str(saved_title.get("source_book_title") or "").strip() == meta.title.strip()
                and str(saved_title.get("target_language") or "").lower() == target_code
                and str(saved_title.get("prompt_hash") or "") == prompt_hash
                and str(saved_title.get("glossary_sig") or "") == glossary_sig
            ):
                translated_title = str(saved_title.get("translated_title") or "").strip()
        except Exception:
            pass
    if not translated_title and meta.title.strip():
        if progress_cb:
            progress_cb(
                {
                    "phase": "translating",
                    "message": f"Đang dịch tên sách sang {target_label}...",
                }
            )
        try:
            translated_title = translate_book_title(
                adapter=adapter,
                book_title=meta.title,
                target_lang=target_code,
                model=model_name,
                translation_style=resolved_style,
                glossary=glossary,
                settings=settings,
                book_notes=book_notes,
            )
            if run_title_path and translated_title:
                run_title_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_json(
                    run_title_path,
                    {
                        "source_book_title": meta.title.strip(),
                        "target_language": target_code,
                        "prompt_hash": prompt_hash,
                        "glossary_sig": glossary_sig,
                        "translated_title": translated_title,
                    },
                )
        except Exception as exc:
            if progress_cb:
                progress_cb(
                    {
                        "phase": "translating",
                        "message": f"Không dịch được tên sách; có thể thử lại sau: {exc}",
                    }
                )
    chapters = _split_into_chapters(merged.blocks)
    chapter_batches = [_make_batches(ch) for ch in chapters]
    total_batches = sum(len(b) for b in chapter_batches)

    if total_batches == 0:
        out_doc = TranslatedDocument(
            book_id=workspace.book_id,
            source_language=merged.detected_language,
            target_language=target_code,
            translated_title=translated_title,
            source_book_title=meta.title.strip(),
            provider=provider_name,
            model=model_name,
            cover_rel_path=merged.cover_rel_path,
            translation_id=translation_id or uuid.uuid4().hex[:12],
            translation_style=translation_style,
            resolved_translation_style=resolved_style,
            translation_style_name=style_def.name,
            translation_notes=book_notes,
            prompt_hash=prompt_hash,
            source_fingerprint=source_fingerprint,
            source_version_id=merged.source_version_id,
            source_format=merged.source_format,
            quality_scan={"status": "not_applicable", "reason": "no_text_blocks"},
            blocks=merged.blocks,
        )
        output_path = (
            workspace.translation_run_document_path(out_doc.translation_id)
            if translation_id
            else workspace.translated_doc_path(target_code)
        )
        atomic_write_json(output_path, out_doc.model_dump())
        _mark_run_completed(cache_dir, {run_token})
        return out_doc

    partial_shared_cache = (
        {}
        if force
        else _load_partial_shared_cache(workspace, cache_dir, target_code, translation_id)
    )
    consumed_run_tokens: set[str] = {run_token}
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
                prompt_hash=prompt_hash,
            )
            shared_ckey = _shared_batch_cache_key(
                batch,
                target_code,
                glossary_sig,
                translation_style=resolved_style,
                prompt_hash=prompt_hash,
            )
            cfile: Path = cache_dir / f"batch_{ckey}.json"
            cached_items: list[dict[str, Any]] | None = None

            if not force and cfile.exists():
                loaded = _read_valid_cached_batch(cfile)
                if loaded and len(loaded["items"]) == len(batch):
                    cached_items = loaded["items"]
                    if loaded.get("run_token"):
                        with progress_lock:
                            consumed_run_tokens.add(str(loaded["run_token"]))
            if not force and cached_items is None and shared_ckey in partial_shared_cache:
                shared_items, source_token = partial_shared_cache[shared_ckey]
                if len(shared_items) == len(batch):
                    cached_items = shared_items
                    if source_token:
                        with progress_lock:
                            consumed_run_tokens.add(source_token)
                    if run_batches_dir is not None:
                        run_batches_dir.mkdir(parents=True, exist_ok=True)
                        atomic_write_json(
                            run_batches_dir / f"batch_{shared_ckey}.json",
                            {
                                "items": cached_items,
                                "shared_key": shared_ckey,
                                "translation_id": translation_id or "",
                                "run_token": run_token,
                            },
                        )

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
                    preserve_markdown=preserve_md,
                    source_lang_label=source_label,
                    settings=settings,
                    style_def=style_def,
                    book_notes=book_notes,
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
                batch_payload = {
                    "items": ordered_items,
                    "provider": provider_name,
                    "model": model_name,
                    "shared_key": shared_ckey,
                    "translation_id": translation_id or "",
                    "run_token": run_token,
                }
                atomic_write_json(cfile, batch_payload)
                if run_batches_dir is not None:
                    run_batches_dir.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(
                        run_batches_dir / f"batch_{shared_ckey}.json",
                        batch_payload,
                    )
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

    quality_scan: dict[str, Any] = {"status": "not_applicable"}
    if merged.detected_language.lower().startswith("ja"):
        try:
            def _quality_progress(event: dict[str, Any]) -> None:
                if progress_cb:
                    update = dict(event)
                    update["input_tokens"] = total_in_tokens + int(update.get("input_tokens", 0))
                    update["output_tokens"] = total_out_tokens + int(update.get("output_tokens", 0))
                    progress_cb(update)

            final_blocks, quality_scan = audit_and_repair_japanese_residuals(
                source_blocks=merged.blocks,
                translated_blocks=final_blocks,
                adapter=adapter,
                model=model_name,
                target_lang_label=target_label,
                book_title=meta.title,
                translation_style=resolved_style,
                glossary=glossary,
                preserve_markdown=preserve_md,
                settings=settings,
                book_notes=book_notes,
                stop_event=stop_event,
                progress_cb=_quality_progress if progress_cb else None,
            )
        except Exception as exc:
            if stop_event and stop_event.is_set():
                raise
            quality_scan = {"status": "failed", "error": str(exc)}
            if progress_cb:
                progress_cb(
                    {
                        "phase": "quality_scan",
                        "message": f"Không hoàn tất được bước rà chữ Nhật; bản dịch vẫn được giữ nguyên: {exc}",
                    }
                )

    out_doc = TranslatedDocument(
        book_id=workspace.book_id,
        source_language=merged.detected_language,
        target_language=target_code,
        translated_title=translated_title,
        source_book_title=meta.title.strip(),
        provider=provider_name,
        model=model_name,
        translation_id=translation_id or uuid.uuid4().hex[:12],
        translation_style=translation_style,
        resolved_translation_style=resolved_style,
        translation_style_name=style_def.name,
        translation_notes=book_notes,
        prompt_hash=prompt_hash,
        cover_rel_path=merged.cover_rel_path,
        source_fingerprint=source_fingerprint,
        source_version_id=merged.source_version_id,
        source_format=merged.source_format,
        glossary=glossary,
        quality_scan=quality_scan,
        blocks=final_blocks,
    )
    output_path = (
        workspace.translation_run_document_path(out_doc.translation_id)
        if translation_id
        else workspace.translated_doc_path(target_code)
    )
    atomic_write_json(output_path, out_doc.model_dump())
    _mark_run_completed(cache_dir, consumed_run_tokens)
    return out_doc
