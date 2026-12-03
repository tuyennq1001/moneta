from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

BlockType = Literal["heading", "paragraph", "table", "illustration"]
DirectionType = Literal["left", "right"]
OutputMode = Literal["original", "translated"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OCRBlock(BaseModel):
    type: BlockType
    level: int = Field(default=0, description="Heading level 1-3 if heading, else 0")
    text: str = Field(default="", description="Extracted clean text or caption")
    table_rows: list[list[str]] = Field(
        default_factory=list, description="2D table cells if type=='table', else []"
    )
    bbox: list[int] = Field(
        default_factory=list,
        description="[ymin, xmin, ymax, xmax] normalized 0-1000 if type=='illustration', else []",
    )


class PageOCRPayload(BaseModel):
    is_cover: bool = Field(
        default=False, description="True only if this page is a book cover page"
    )
    detected_language: str = Field(
        default="ja", description="Primary ISO 639-1 language code of page text"
    )
    blocks: list[OCRBlock] = Field(default_factory=list)


class CachedPageOCR(BaseModel):
    page_name: str
    is_cover: bool = False
    detected_language: str = "ja"
    blocks: list[OCRBlock] = Field(default_factory=list)
    provider: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


class DocumentBlock(BaseModel):
    id: str
    type: BlockType
    level: int = 0
    text: str = ""
    table_rows: list[list[str]] = Field(default_factory=list)
    image_rel_path: str = ""
    source_pages: list[str] = Field(default_factory=list)


class MergedDocument(BaseModel):
    book_id: str
    detected_language: str = "ja"
    cover_rel_path: str = ""
    content_fingerprint: str = ""
    source_version_id: str = ""
    source_label: str = ""
    source_format: Literal["ocr", "markdown", "epub"] = "ocr"
    ocr_provider: str = ""
    ocr_model: str = ""
    ocr_models: list[str] = Field(default_factory=list)
    created_at: str = ""
    total_pages: int = 0
    merged_sentence_count: int = 0
    blocks: list[DocumentBlock] = Field(default_factory=list)


class TranslatedDocument(BaseModel):
    book_id: str
    source_language: str = "ja"
    target_language: str = "vi"
    translated_title: str = ""
    source_book_title: str = ""
    provider: str = ""
    model: str = ""
    translation_id: str = ""
    translation_style: str = "natural"
    resolved_translation_style: str = "natural"
    translation_style_name: str = ""
    translation_notes: str = ""
    prompt_hash: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    cover_rel_path: str = ""
    source_fingerprint: str = ""
    source_version_id: str = ""
    source_format: Literal["ocr", "markdown", "epub"] = "ocr"
    glossary: list[dict[str, str]] = Field(default_factory=list)
    quality_scan: dict[str, Any] = Field(default_factory=dict)
    blocks: list[DocumentBlock] = Field(default_factory=list)


class BookMetadata(BaseModel):
    book_id: str
    title: str
    author: str = "Unknown"
    reading_direction: DirectionType = "left"
    source_type: str = "mac"
    asin: str = ""
    domain: str = "read.amazon.co.jp"
    capture_complete: bool = False
    started_from_beginning: bool = False
    capture_start_verified: bool = False
    translation_style: str = ""
    translation_notes: str = ""
    last_autopilot_request: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
