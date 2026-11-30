from __future__ import annotations

import pytest

from kindle_export.ai_providers import AIError
from kindle_export.models import DocumentBlock
from kindle_export.translator import audit_and_repair_japanese_residuals


class _FakeAuditAdapter:
    def __init__(self, responses: list[list[dict[str, object]]]) -> None:
        self.responses = responses
        self.prompts: list[str] = []

    def translate_batch(self, prompt: str, model: str = ""):
        self.prompts.append(prompt)
        response = self.responses[len(self.prompts) - 1]
        return response, 10, 2


def _block(text: str) -> DocumentBlock:
    return DocumentBlock(id="b1", type="paragraph", text=text)


def test_japanese_audit_repairs_only_ai_confirmed_translation_residue() -> None:
    source = [_block("とんねるずのみなさんのおかげです")]
    translated = [_block("Tonneruzu no Minasanのおかげです")]
    adapter = _FakeAuditAdapter(
        [
            [{"id": "b1", "text": "REPAIR", "table_rows": []}],
            [{"id": "b1", "text": "Tonneruzu no Minasan no Okage desu", "table_rows": []}],
        ]
    )

    repaired, stats = audit_and_repair_japanese_residuals(
        source_blocks=source,
        translated_blocks=translated,
        adapter=adapter,
        model="test-model",
        target_lang_label="Vietnamese",
        book_title="Test book",
    )

    assert repaired[0].text == "Tonneruzu no Minasan no Okage desu"
    assert translated[0].text == "Tonneruzu no Minasanのおかげです"
    assert stats["candidate_blocks"] == 1
    assert stats["repair_candidates"] == 1
    assert stats["repaired_blocks"] == 1
    assert len(adapter.prompts) == 2


def test_japanese_audit_keeps_markdown_formatting_during_repair() -> None:
    source = [_block("**日本語の文章**")]
    translated = [_block("**日本語の文章**")]
    adapter = _FakeAuditAdapter(
        [
            [{"id": "b1", "text": "REPAIR", "table_rows": []}],
            [{"id": "b1", "text": "**Văn bản tiếng Nhật**", "table_rows": []}],
        ]
    )

    repaired, _ = audit_and_repair_japanese_residuals(
        source_blocks=source,
        translated_blocks=translated,
        adapter=adapter,
        model="test-model",
        target_lang_label="Vietnamese",
        book_title="Test book",
        preserve_markdown=True,
    )

    assert repaired[0].text == "**Văn bản tiếng Nhật**"
    assert "Preserve Markdown emphasis" in adapter.prompts[1]


def test_japanese_audit_keeps_intentional_japanese_when_ai_classifies_it_as_keep() -> None:
    source = [_block("日本語の例を紹介する")]
    translated = [_block("Ví dụ tiếng Nhật: 日本語")]
    adapter = _FakeAuditAdapter(
        [[{"id": "b1", "text": "KEEP", "table_rows": []}]]
    )

    repaired, stats = audit_and_repair_japanese_residuals(
        source_blocks=source,
        translated_blocks=translated,
        adapter=adapter,
        model="test-model",
        target_lang_label="Vietnamese",
        book_title="Test book",
    )

    assert repaired[0].text == translated[0].text
    assert stats["candidate_blocks"] == 1
    assert stats["repaired_blocks"] == 0
    assert len(adapter.prompts) == 1


def test_japanese_audit_skips_blocks_without_japanese_script() -> None:
    source = [_block("こんにちは")]
    translated = [_block("Xin chào")]
    adapter = _FakeAuditAdapter([])

    repaired, stats = audit_and_repair_japanese_residuals(
        source_blocks=source,
        translated_blocks=translated,
        adapter=adapter,
        model="test-model",
        target_lang_label="Vietnamese",
        book_title="Test book",
    )

    assert repaired[0].text == "Xin chào"
    assert stats["candidate_blocks"] == 0
    assert stats["scanned_blocks"] == 1
    assert adapter.prompts == []


def test_japanese_audit_rejects_repair_that_drops_table_cells() -> None:
    source = [
        DocumentBlock(
            id="b1",
            type="table",
            table_rows=[["氏名", "説明"]],
        )
    ]
    translated = [
        DocumentBlock(
            id="b1",
            type="table",
            table_rows=[["Tên", "日本語の説明"]],
        )
    ]
    adapter = _FakeAuditAdapter(
        [
            [{"id": "b1", "text": "REPAIR", "table_rows": []}],
            [{"id": "b1", "text": "", "table_rows": []}],
        ]
    )

    with pytest.raises(AIError, match="bỏ thiếu ô bảng"):
        audit_and_repair_japanese_residuals(
            source_blocks=source,
            translated_blocks=translated,
            adapter=adapter,
            model="test-model",
            target_lang_label="Vietnamese",
            book_title="Test book",
        )

    assert translated[0].table_rows == [["Tên", "日本語の説明"]]
