from __future__ import annotations

import pytest

from kindle_export.ai_providers import AIError
from kindle_export.config import AppSettings
from kindle_export.models import DocumentBlock, MergedDocument
from kindle_export.storage import BookWorkspace, document_fingerprint
from kindle_export.translator import (
    audit_and_repair_japanese_residuals,
    run_translation_pipeline,
    translate_book_title,
)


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


def test_book_title_translation_uses_the_structured_target_language_contract() -> None:
    adapter = _FakeAuditAdapter(
        [[{"id": "book-title", "text": "Chiến lược của người mẹ"}]]
    )

    title = translate_book_title(
        adapter=adapter,
        book_title="「勉強が得意な子」をつくるお母さんの戦略",
        target_lang="vi",
        model="test-model",
    )

    assert title == "Chiến lược của người mẹ"
    assert "Translate readable Japanese wording" in adapter.prompts[0]
    assert '"id": "book-title"' in adapter.prompts[0]
    assert "Vietnamese" in adapter.prompts[0]


def test_translation_pipeline_stores_localized_title_with_the_edition(tmp_path, monkeypatch) -> None:
    import kindle_export.translator as translator

    class _FakeTranslationAdapter:
        def translate_batch(self, prompt: str, model: str = ""):
            if '"id": "book-title"' in prompt:
                return [{"id": "book-title", "text": "Chiến lược của người mẹ"}], 10, 2
            return [{"id": "b1", "text": "Nội dung đã dịch."}], 20, 4

    workspace = BookWorkspace(tmp_path / "title-pipeline-book")
    workspace.ensure_dirs()
    metadata = workspace.load_metadata()
    metadata.title = "お母さんの戦略"
    workspace.save_metadata(metadata)
    blocks = [DocumentBlock(id="b1", type="paragraph", text="本文です。")]
    source = MergedDocument(
        book_id=workspace.book_id,
        detected_language="ja",
        content_fingerprint=document_fingerprint(blocks),
        blocks=blocks,
    )
    monkeypatch.setattr(
        translator, "build_ai_adapter", lambda *_: (_FakeTranslationAdapter(), "openai")
    )

    translated = run_translation_pipeline(
        workspace,
        AppSettings(),
        target_lang="vi",
        translation_style="natural",
        source_document=source,
    )

    assert translated.translated_title == "Chiến lược của người mẹ"
    assert translated.source_book_title == metadata.title
    assert translated.blocks[0].text == "Nội dung đã dịch."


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
