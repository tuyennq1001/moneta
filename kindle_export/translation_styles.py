from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from typing import Any

from pydantic import BaseModel

_PLACEHOLDER_RE = re.compile(r"\{\{([a-z_]+)\}\}")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


class TranslationStyleDefinition(BaseModel):
    """Definition of a built-in or user-defined translation style."""

    id: str
    name: str
    description: str = ""
    style_prompt: str = ""
    examples: str = ""
    is_builtin: bool = False


BUILTIN_TRANSLATION_STYLES: tuple[TranslationStyleDefinition, ...] = (
    TranslationStyleDefinition(
        id="natural",
        name="Tự nhiên",
        description="Cân bằng, rõ nghĩa, phù hợp hầu hết sách phi hư cấu và tổng hợp.",
        style_prompt="Dùng câu văn tự nhiên, rõ nghĩa và trung thành với sắc thái của nguyên tác.",
        examples="",
        is_builtin=True,
    ),
    TranslationStyleDefinition(
        id="novel",
        name="Tiểu thuyết",
        description="Giữ giọng kể, nhịp văn, hội thoại và xưng hô nhất quán.",
        style_prompt=(
            "Giữ giọng kể, nhịp văn, hội thoại và cá tính nhân vật. "
            "Chọn cách xưng hô theo quan hệ nhân vật và giữ nhất quán xuyên suốt."
        ),
        examples="",
        is_builtin=True,
    ),
    TranslationStyleDefinition(
        id="technical",
        name="Khoa học / kỹ thuật",
        description="Chính xác thuật ngữ, số liệu, công thức, đơn vị và cấu trúc bảng.",
        style_prompt=(
            "Ưu tiên độ chính xác. Giữ nguyên ý nghĩa thuật ngữ, số liệu, đơn vị, "
            "công thức, chú thích và cấu trúc bảng."
        ),
        examples="",
        is_builtin=True,
    ),
    TranslationStyleDefinition(
        id="guide",
        name="Giáo trình / hướng dẫn",
        description="Câu văn mạch lạc, dễ làm theo, giữ đúng thứ tự thao tác và lưu ý.",
        style_prompt=(
            "Ưu tiên câu rõ, dễ làm theo. Giữ nguyên thứ tự thao tác, ví dụ, "
            "cảnh báo và quan hệ giữa các bước."
        ),
        examples="",
        is_builtin=True,
    ),
)

BUILTIN_STYLE_IDS: frozenset[str] = frozenset(style.id for style in BUILTIN_TRANSLATION_STYLES)
RESERVED_STYLE_IDS: frozenset[str] = BUILTIN_STYLE_IDS | {"auto"}
_BUILTIN_STYLE_MAP: dict[str, TranslationStyleDefinition] = {
    style.id: style for style in BUILTIN_TRANSLATION_STYLES
}

DEFAULT_SYSTEM_PROMPT_TEMPLATE: str = """You are an expert book translator.
Translate the following structured book blocks from "{{book_title}}" ({{source_lang}}) into natural, fluent, publication-grade {{target_lang}}.

TRANSLATION STYLE: {{style_name}}
{{style_prompt}}
{{style_examples}}
{{book_notes}}

STRICT RULES:
1. Return EVERY item in `items` with the EXACT SAME `id` and in the EXACT SAME order ({{item_count}} items total). Never drop, merge, or summarize items.
2. Keep character pronouns, tone, register, and proper-noun transcriptions strictly consistent with the previous context.
3. For `table` blocks: translate every cell in `table_rows` preserving exact row/column counts, and translate `text` if non-empty. For non-table blocks, keep `table_rows` as `[]`.
4. Output ONLY the target language ({{target_lang}}) in `text` and `table_rows` (this is a single-language translated edition, NOT bilingual).
{{markdown_rule}}
{{glossary}}
{{rolling_context}}"""

SYSTEM_PROMPT_VARIABLES: list[dict[str, Any]] = [
    {
        "name": "style_prompt",
        "description": "Nội dung hướng dẫn phong cách dịch (giọng văn, xưng hô, quy tắc riêng).",
        "recommended": True,
    },
    {
        "name": "style_examples",
        "description": "Các ví dụ dịch mẫu (few-shot) của phong cách đang chọn.",
        "recommended": False,
    },
    {
        "name": "book_notes",
        "description": "Ghi chú riêng cho từng cuốn sách (xưng hô nhân vật, bối cảnh).",
        "recommended": True,
    },
    {
        "name": "glossary",
        "description": "Bảng thuật ngữ & tên riêng bắt buộc dùng nhất quán.",
        "recommended": True,
    },
    {
        "name": "source_lang",
        "description": "Tên ngôn ngữ gốc của sách.",
        "recommended": False,
    },
    {
        "name": "target_lang",
        "description": "Tên ngôn ngữ đích cần dịch sang.",
        "recommended": True,
    },
    {
        "name": "book_title",
        "description": "Tiêu đề cuốn sách.",
        "recommended": False,
    },
    {
        "name": "style_name",
        "description": "Tên phong cách dịch đang áp dụng.",
        "recommended": False,
    },
    {
        "name": "item_count",
        "description": "Số lượng block trong batch hiện tại.",
        "recommended": False,
    },
    {
        "name": "rolling_context",
        "description": "Ngữ cảnh các câu đã dịch liền trước trong chương.",
        "recommended": False,
    },
    {
        "name": "markdown_rule",
        "description": "Quy tắc giữ nguyên định dạng Markdown khi nguồn là Markdown.",
        "recommended": False,
    },
    {
        "name": "input_blocks_json",
        "description": "JSON các đoạn cần dịch (nếu bỏ qua biến này, hệ thống sẽ tự gắn ở cuối prompt).",
        "recommended": False,
    },
]


def _slugify_style_id(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    if not slug:
        slug = "style"
    return f"custom-{slug[:28]}-{uuid.uuid4().hex[:4]}"


def sanitize_custom_styles(raw_styles: list[Any]) -> list[TranslationStyleDefinition]:
    """Validate and normalize user-defined translation styles."""
    if not isinstance(raw_styles, list):
        raise ValueError("Danh sách phong cách tùy chỉnh không hợp lệ.")

    sanitized: list[TranslationStyleDefinition] = []
    seen_ids: set[str] = set()
    for raw in raw_styles:
        data = raw.model_dump() if isinstance(raw, TranslationStyleDefinition) else dict(raw or {})
        name = str(data.get("name", "") or "").strip()
        if not name:
            raise ValueError("Tên phong cách dịch không được để trống.")

        raw_id = str(data.get("id", "") or "").strip().lower()
        if raw_id:
            clean_id = re.sub(r"[^a-z0-9_-]", "-", raw_id).strip("-")
            if not clean_id:
                raise ValueError("Mã phong cách không hợp lệ.")
            if clean_id in RESERVED_STYLE_IDS:
                raise ValueError("Không được dùng mã trùng với phong cách mặc định.")
            style_id = clean_id
        else:
            style_id = _slugify_style_id(name)
            while style_id in seen_ids or style_id in RESERVED_STYLE_IDS:
                style_id = _slugify_style_id(name)

        if style_id in seen_ids:
            raise ValueError(f"Mã phong cách bị trùng: {style_id}")
        seen_ids.add(style_id)

        sanitized.append(
            TranslationStyleDefinition(
                id=style_id,
                name=name,
                description=str(data.get("description", "") or "").strip(),
                style_prompt=str(data.get("style_prompt", "") or "").strip(),
                examples=str(data.get("examples", "") or "").strip(),
                is_builtin=False,
            )
        )
    return sanitized


def _custom_styles_from_settings(settings: Any) -> list[TranslationStyleDefinition]:
    raw_custom = getattr(settings, "custom_translation_styles", None) if settings is not None else None
    if not raw_custom:
        return []
    result: list[TranslationStyleDefinition] = []
    for item in raw_custom:
        try:
            if isinstance(item, TranslationStyleDefinition):
                result.append(item.model_copy(update={"is_builtin": False}))
            elif isinstance(item, dict):
                result.append(
                    TranslationStyleDefinition.model_validate({**item, "is_builtin": False})
                )
        except Exception:
            continue
    return result


def list_all_styles(settings: Any = None) -> list[TranslationStyleDefinition]:
    """Return all built-in styles followed by custom user styles."""
    return [*BUILTIN_TRANSLATION_STYLES, *_custom_styles_from_settings(settings)]


def get_style_by_id(style_id: str, settings: Any = None) -> TranslationStyleDefinition | None:
    """Find a built-in or custom style by ID, or None if not found."""
    key = (style_id or "").strip()
    if not key:
        return None
    if key in _BUILTIN_STYLE_MAP:
        return _BUILTIN_STYLE_MAP[key]
    for custom in _custom_styles_from_settings(settings):
        if custom.id == key:
            return custom
    return None


def resolve_effective_style(style_id: str, settings: Any = None) -> TranslationStyleDefinition:
    """Resolve a style ID to a concrete definition, falling back to 'natural'."""
    return get_style_by_id(style_id, settings) or _BUILTIN_STYLE_MAP["natural"]


def normalize_default_style_id(style_id: str, settings: Any = None) -> str:
    """Ensure default style ID is either 'auto' or an existing style ID."""
    key = (style_id or "").strip()
    if not key or key == "auto":
        return "auto"
    return key if get_style_by_id(key, settings) is not None else "auto"


def validate_system_prompt_template(template: str) -> list[dict[str, str]]:
    """Validate a custom Global System Prompt Template and return non-blocking warnings."""
    text = (template or "").strip()
    if not text:
        return []

    warnings: list[dict[str, str]] = []
    checks = (
        (
            "{{style_prompt}}",
            "missing_style_prompt",
            "Thiếu biến {{style_prompt}} — hướng dẫn của từng phong cách dịch sẽ không được đưa vào prompt.",
        ),
        (
            "{{glossary}}",
            "missing_glossary",
            "Thiếu biến {{glossary}} — bảng thuật ngữ tự động sẽ không được áp dụng.",
        ),
        (
            "{{target_lang}}",
            "missing_target_lang",
            "Thiếu biến {{target_lang}} — AI có thể không biết rõ ngôn ngữ đích.",
        ),
        (
            "{{book_notes}}",
            "missing_book_notes",
            "Thiếu biến {{book_notes}} — ghi chú riêng theo từng cuốn sách sẽ bị bỏ qua.",
        ),
    )
    for token, code, message in checks:
        if token not in text:
            warnings.append({"level": "warning", "code": code, "message": message})

    lowered = text.lower()
    has_json_contract = ("items" in lowered and "id" in lowered) or ("json" in lowered)
    if not has_json_contract:
        warnings.append(
            {
                "level": "warning",
                "code": "missing_json_contract",
                "message": "Không thấy ràng buộc định dạng JSON (`items` và `id`) — output có thể làm hỏng cấu trúc bản dịch.",
            }
        )
    return warnings


def effective_system_prompt_template(template: str = "") -> str:
    """Return the active system prompt template (custom or default)."""
    cleaned = (template or "").strip()
    if not cleaned or cleaned == DEFAULT_SYSTEM_PROMPT_TEMPLATE.strip():
        return DEFAULT_SYSTEM_PROMPT_TEMPLATE
    return cleaned


def compute_prompt_config_hash(
    system_template: str,
    style: TranslationStyleDefinition,
    book_notes: str = "",
    preserve_markdown: bool = False,
) -> str:
    """Compute a deterministic hash representing all prompt-shaping settings."""
    payload = {
        "system_template": effective_system_prompt_template(system_template),
        "style_id": style.id,
        "style_name": style.name.strip(),
        "style_prompt": style.style_prompt.strip(),
        "style_examples": style.examples.strip(),
        "book_notes": (book_notes or "").strip(),
        "preserve_markdown": bool(preserve_markdown),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def compile_translation_prompt(
    *,
    payload_items: list[dict[str, Any]],
    target_lang_label: str,
    book_title: str,
    style: TranslationStyleDefinition,
    source_lang_label: str = "",
    rolling_context: list[tuple[str, str]] | None = None,
    glossary: list[dict[str, str]] | None = None,
    book_notes: str = "",
    preserve_markdown: bool = False,
    system_prompt_template: str = "",
) -> tuple[str, str]:
    """Compile the final prompt sent to the LLM and return (compiled_prompt, prompt_hash)."""
    template = effective_system_prompt_template(system_prompt_template)
    prompt_hash = compute_prompt_config_hash(
        system_template=template,
        style=style,
        book_notes=book_notes,
        preserve_markdown=preserve_markdown,
    )

    examples_section = (
        f"STYLE EXAMPLES (match this tone and phrasing):\n{style.examples.strip()}"
        if style.examples.strip()
        else ""
    )
    notes_section = (
        f"BOOK-SPECIFIC TRANSLATION NOTES (follow strictly for this book):\n{book_notes.strip()}"
        if (book_notes or "").strip()
        else ""
    )
    glossary_section = ""
    if glossary:
        gl_lines = "\n".join(
            f"- {entry['source']} => {entry['target']}"
            for entry in glossary
            if entry.get("source") and entry.get("target")
        )
        if gl_lines:
            glossary_section = (
                "MANDATORY GLOSSARY (always use EXACTLY these renderings for names/terms, never vary spelling):\n"
                + gl_lines
            )
    rolling_section = ""
    if rolling_context:
        ctx_lines = [f"- Source: {src}\n  Translated: {dst}" for src, dst in rolling_context[-3:]]
        rolling_section = (
            "PREVIOUS SENTENCES FOR PRONOUN / TERMINOLOGY CONSISTENCY (DO NOT INCLUDE IN OUTPUT):\n"
            + "\n".join(ctx_lines)
        )
    markdown_rule = (
        "5. Preserve Markdown emphasis, inline code, links, and link destinations from the source."
        if preserve_markdown
        else ""
    )
    blocks_json = json.dumps(payload_items, ensure_ascii=False)

    values: dict[str, str] = {
        "book_title": book_title or "",
        "source_lang": source_lang_label or "source language",
        "target_lang": target_lang_label,
        "style_name": style.name,
        "style_prompt": style.style_prompt.strip(),
        "style_examples": examples_section,
        "book_notes": notes_section,
        "item_count": str(len(payload_items)),
        "markdown_rule": markdown_rule,
        "glossary": glossary_section,
        "rolling_context": rolling_section,
        "input_blocks_json": blocks_json,
    }

    has_inline_blocks = "{{input_blocks_json}}" in template
    rendered = _PLACEHOLDER_RE.sub(
        lambda match: values[match.group(1)] if match.group(1) in values else match.group(0),
        template,
    )
    rendered = _MULTI_NEWLINE_RE.sub("\n\n", rendered).strip()
    if not has_inline_blocks:
        rendered = f"{rendered}\n\nINPUT BLOCKS JSON:\n{blocks_json}\n"
    else:
        rendered = f"{rendered}\n"
    return rendered, prompt_hash
