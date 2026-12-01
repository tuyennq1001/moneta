from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from kindle_export.capture_validation import validate_capture_coverage
from kindle_export.models import DocumentBlock, MergedDocument
from kindle_export import server
from kindle_export.server import (
    _is_confirmed_incomplete_epub,
    _require_verified_autopilot_capture,
    _start_translation_job,
    TranslationRequest,
)
from kindle_export.storage import BookWorkspace, atomic_write_json
from kindle_export.toc_utils import group_blocks_into_chapters


def _heading(text: str, idx: int) -> dict[str, str | int]:
    return DocumentBlock(
        id=f"h{idx}", type="heading", level=1, text=text
    ).model_dump()


def test_capture_validation_detects_missing_early_chapters() -> None:
    publisher = {
        "toc": [
            {
                "label": "CHAPTER 1 Smart Caregiver Overview",
                "entries": [{"label": "Caregiving today"}],
            },
            {"label": "CHAPTER 2 Care Technology"},
            {"label": "CHAPTER 3 Scientific Care"},
        ]
    }
    merged = {"blocks": [_heading("CHAPTER 3 Scientific Care", 1)]}

    result = validate_capture_coverage(publisher, merged)

    assert result == {
        "status": "incomplete",
        "missing_sections": [
            "CHAPTER 1 Smart Caregiver Overview",
            "CHAPTER 2 Care Technology",
        ],
    }


def test_capture_validation_passes_when_chapter_headings_are_present() -> None:
    publisher = {
        "toc": [
            {"label": "CHAPTER 1 Smart Caregiver Overview"},
            {"label": "CHAPTER 2 Care Technology"},
        ]
    }
    merged = {
        "blocks": [
            _heading("CHAPTER 1 Smart Caregiver Overview", 1),
            _heading("CHAPTER 2 Care Technology", 2),
        ]
    }

    assert validate_capture_coverage(publisher, merged) == {
        "status": "verified",
        "missing_sections": [],
    }


def test_capture_validation_matches_chapter_title_after_standalone_marker() -> None:
    publisher = {
        "toc": [
            {"label": "第６章 女の子について"},
            {"label": "第７章 中学受験、する？ しない？"},
            {"label": "第８章 塾選び"},
        ]
    }
    merged = {
        "blocks": [
            _heading("第6章 女の子について", 1),
            _heading("第7章", 2),
            DocumentBlock(
                id="p2", type="paragraph", text="中学受験、する？しない？"
            ).model_dump(),
            _heading("第8章 塾選び", 3),
        ]
    }

    assert validate_capture_coverage(publisher, merged) == {
        "status": "verified",
        "missing_sections": [],
    }


def test_capture_validation_accepts_single_character_ocr_error_in_heading() -> None:
    publisher = {
        "toc": [{"label": "序章 子育て方針は「1人で生きる力をつける」"}]
    }
    merged = {
        "blocks": [
            _heading("子育て方針は「1人で生ききる力をつける」", 1)
        ]
    }

    assert validate_capture_coverage(publisher, merged) == {
        "status": "verified",
        "missing_sections": [],
    }


def test_capture_validation_is_unknown_without_chapter_toc_entries() -> None:
    result = validate_capture_coverage(
        {"toc": [{"label": "はじめに"}]},
        {"blocks": [_heading("はじめに", 1)]},
    )

    assert result == {"status": "unknown", "missing_sections": []}


def test_status_summary_does_not_trust_legacy_started_from_beginning_flag(
    tmp_path,
) -> None:
    ws = BookWorkspace(tmp_path / "asin-example123")
    ws.ensure_dirs()
    (ws.pages_dir / "page_0001.png").write_bytes(b"page")
    meta = ws.load_metadata()
    meta.source_type = "autopilot"
    meta.capture_complete = True
    meta.started_from_beginning = True
    ws.save_metadata(meta)
    atomic_write_json(
        ws.cache_dir / "publisher_meta.json",
        {
            "toc": [
                {"label": "CHAPTER 1 Overview"},
                {"label": "CHAPTER 2 Foundations"},
                {"label": "CHAPTER 3 Practice"},
            ]
        },
    )
    atomic_write_json(
        ws.merged_path,
        {"blocks": [_heading("CHAPTER 3 Practice", 1)]},
    )

    summary = ws.status_summary()

    assert summary["capture_state"] == "incomplete"
    assert summary["capture_integrity"] == "incomplete"
    assert summary["capture_missing_sections"] == [
        "CHAPTER 1 Overview",
        "CHAPTER 2 Foundations",
    ]
    with pytest.raises(HTTPException) as exc_info:
        _require_verified_autopilot_capture(ws)
    assert exc_info.value.status_code == 409


def test_confirmed_incomplete_epub_allows_translation_source_guard(tmp_path) -> None:
    ws = BookWorkspace(tmp_path / "asin-confirmed123")
    ws.ensure_dirs()
    (ws.pages_dir / "page_0001.png").write_bytes(b"page")
    meta = ws.load_metadata()
    meta.source_type = "autopilot"
    meta.capture_complete = True
    ws.save_metadata(meta)
    atomic_write_json(
        ws.cache_dir / "publisher_meta.json",
        {"toc": [{"label": "CHAPTER 1 Overview"}, {"label": "CHAPTER 2 Practice"}]},
    )
    atomic_write_json(
        ws.merged_path,
        {"blocks": [_heading("CHAPTER 2 Practice", 1)]},
    )
    source_info = {
        "source_version_id": "epub-confirmed123",
        "source_format": "epub",
        "artifact_filename": "confirmed.epub",
    }
    (ws.exports_dir / "confirmed.epub").write_bytes(b"epub")
    atomic_write_json(
        ws.exports_dir / "confirmed.json",
        {
            "capture_warning_accepted": True,
            "source_version_id": "epub-confirmed123",
        },
    )

    assert _is_confirmed_incomplete_epub(ws, source_info)
    _require_verified_autopilot_capture(ws, allow_confirmed_incomplete_epub=True)
    with pytest.raises(HTTPException) as exc_info:
        _require_verified_autopilot_capture(ws)
    assert exc_info.value.status_code == 409

    source_info["source_version_id"] = "epub-other123"
    assert not _is_confirmed_incomplete_epub(ws, source_info)


def test_translation_job_accepts_selected_confirmed_incomplete_epub(tmp_path, monkeypatch) -> None:
    ws = BookWorkspace(tmp_path / "asin-translation123")
    ws.ensure_dirs()
    (ws.pages_dir / "page_0001.png").write_bytes(b"page")
    meta = ws.load_metadata()
    meta.source_type = "autopilot"
    meta.capture_complete = True
    ws.save_metadata(meta)
    atomic_write_json(
        ws.cache_dir / "publisher_meta.json",
        {"toc": [{"label": "CHAPTER 1 Overview"}, {"label": "CHAPTER 2 Practice"}]},
    )
    atomic_write_json(
        ws.merged_path,
        {"blocks": [_heading("CHAPTER 2 Practice", 1)]},
    )

    source = MergedDocument(
        book_id=ws.book_id,
        detected_language="ja",
        source_format="epub",
        blocks=[DocumentBlock(id="p1", type="paragraph", text="本文です。")],
    )
    source_id = "epub-confirmed123"
    filename = "confirmed.epub"
    ws.save_source_version(
        source,
        "epub",
        "Confirmed EPUB",
        source_version_id=source_id,
        is_complete=True,
        artifact_filename=filename,
    )
    (ws.exports_dir / filename).write_bytes(b"epub")
    atomic_write_json(
        ws.exports_dir / "confirmed.json",
        {"capture_warning_accepted": True, "source_version_id": source_id},
    )

    class JobManagerStub:
        def get_active_for_book(self, book_id):
            return None

        def start_job(self, *args, **kwargs):
            return SimpleNamespace(to_dict=lambda: {"job_id": "translation-job"})

    monkeypatch.setattr(server, "job_manager", JobManagerStub())

    result = _start_translation_job(
        ws,
        TranslationRequest(target_lang="vi", source_version_id=source_id),
    )

    assert result["job_id"] == "translation-job"


def test_nested_publisher_toc_uses_captured_heading_not_book_title() -> None:
    blocks = [
        DocumentBlock(id="h1", type="heading", level=2, text="6. Phần ICT ④: Bảo mật"),
        DocumentBlock(id="p1", type="paragraph", text="Nội dung đã lấy được."),
        DocumentBlock(id="h2", type="heading", level=1, text="CHƯƠNG 3 Cơ sở lý luận"),
        DocumentBlock(id="p2", type="paragraph", text="Nội dung chương 3."),
    ]
    source_blocks = [
        DocumentBlock(id="h1", type="heading", level=2, text="6 ICT編④ セキュリティ"),
        DocumentBlock(id="p1", type="paragraph", text="取得できた本文。"),
        DocumentBlock(id="h2", type="heading", level=1, text="CHAPTER 3 科学的介護基礎論"),
        DocumentBlock(id="p2", type="paragraph", text="本文。"),
    ]
    publisher_toc = [
        {
            "label": "CHAPTER 1 概論",
            "tocPositionId": 21,
            "entries": [{"label": "第1章の項目", "tocPositionId": 25}],
        },
        {
            "label": "CHAPTER 2 基礎論",
            "tocPositionId": 119,
            "entries": [
                {
                    "label": "ICT編",
                    "tocPositionId": 238,
                    "entries": [{"label": "セキュリティ", "tocPositionId": 319}],
                }
            ],
        },
        {"label": "CHAPTER 3 科学的介護基礎論", "tocPositionId": 357},
    ]

    chapters = group_blocks_into_chapters(
        blocks,
        fallback_title="四訂版 スマート介護士資格 公式テキスト",
        book_title="四訂版 スマート介護士資格 公式テキスト",
        pub_title="四訂版 スマート介護士資格 公式テキスト",
        publisher_toc=publisher_toc,
        source_blocks=source_blocks,
    )

    assert chapters[0][0] == "6. Phần ICT ④: Bảo mật"
    assert [title for title, _ in chapters] == [
        "6. Phần ICT ④: Bảo mật",
        "CHƯƠNG 3 Cơ sở lý luận",
    ]


def test_publisher_toc_keeps_split_chapter_title_together() -> None:
    blocks = [
        DocumentBlock(id="h6", type="heading", level=1, text="第6章 女の子について"),
        DocumentBlock(id="h7", type="heading", level=1, text="第7章"),
        DocumentBlock(id="p7", type="paragraph", text="中学受験、する？しない？"),
        DocumentBlock(id="h8", type="heading", level=1, text="第8章 塾選び"),
    ]
    publisher_toc = [
        {"label": "第６章 女の子について"},
        {"label": "第７章 中学受験、する？ しない？"},
        {"label": "第８章 塾選び"},
    ]

    chapters = group_blocks_into_chapters(blocks, publisher_toc=publisher_toc)

    assert [title for title, _ in chapters] == [
        "第6章 女の子について",
        "第7章 中学受験、する？しない？",
        "第8章 塾選び",
    ]


def test_translated_publisher_toc_uses_translated_split_chapter_title() -> None:
    translated = [
        DocumentBlock(id="h6", type="heading", level=1, text="Chương 6: Con gái"),
        DocumentBlock(id="h7", type="heading", level=1, text="Chương 7"),
        DocumentBlock(id="p7", type="paragraph", text="Thi vào cấp hai, nên hay không?"),
        DocumentBlock(id="h8", type="heading", level=1, text="Chương 8: Chọn lớp học"),
    ]
    source = [
        DocumentBlock(id="h6", type="heading", level=1, text="第6章 女の子について"),
        DocumentBlock(id="h7", type="heading", level=1, text="第7章"),
        DocumentBlock(id="p7", type="paragraph", text="中学受験、する？しない？"),
        DocumentBlock(id="h8", type="heading", level=1, text="第8章 塾選び"),
    ]
    publisher_toc = [
        {"label": "第６章 女の子について"},
        {"label": "第７章 中学受験、する？ しない？"},
        {"label": "第８章 塾選び"},
    ]

    chapters = group_blocks_into_chapters(
        translated,
        publisher_toc=publisher_toc,
        source_blocks=source,
    )

    assert [title for title, _ in chapters] == [
        "Chương 6: Con gái",
        "Chương 7 Thi vào cấp hai, nên hay không?",
        "Chương 8: Chọn lớp học",
    ]
