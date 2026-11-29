from __future__ import annotations

from kindle_export.models import DocumentBlock
from kindle_export.ocr_pipeline import _format_ocr_failure_summary
from kindle_export.storage import document_fingerprint
from kindle_export.toc_utils import (
    _match_pub_toc_entry,
    group_blocks_into_chapters,
    is_noise_heading,
)
from kindle_export.translator import _collect_term_candidates, normalize_name_variants


def _h(i, text, lvl=1, page="page_0001.png"):
    return DocumentBlock(id=f"b{i}", type="heading", level=lvl, text=text, source_pages=[page])


def _p(i, text):
    return DocumentBlock(id=f"b{i}", type="paragraph", text=text, source_pages=["page_0009.png"])


def test_name_variants_are_unified():
    blocks = [_p(i, "Laura nói chuyện ở Napage.") for i in range(10)]
    blocks += [_p(100, "Lora đến Napaju."), _p(101, "Napaj rất đẹp.")]
    gl = [
        {"source": "ローラ", "target": "Laura", "category": "person"},
        {"source": "ナパージュ", "target": "Napage", "category": "place"},
    ]
    assert normalize_name_variants(blocks, gl) >= 3
    joined = " ".join(b.text for b in blocks)
    assert "Lora" not in joined and "Napaju" not in joined and "Napaj " not in joined


def test_term_candidates_find_katakana():
    blocks = [_p(i, "ナパージュのカエルたち") for i in range(4)]
    terms = [t for t, _ in _collect_term_candidates(blocks)]
    assert "ナパージュ" in terms


def test_toc_drops_numbers_and_duplicate_titles():
    assert is_noise_heading("7") and is_noise_heading("１")
    blocks = [
        _h(1, "Thiên đường của loài ếch"),
        _h(2, "Thiên đường của loài ếch", page="page_0004.png"),
        _h(3, "Chương 1", page="page_0006.png"),
        _h(4, "1", 2, "page_0006.png"),
        _p(5, "Nội dung " * 20),
        _h(6, "4", 1, "page_0032.png"),
        _p(7, "Nội dung tiếp " * 20),
        _h(8, "Chương 2", page="page_0058.png"),
        _p(9, "Nội dung chương hai " * 20),
    ]
    chapters = group_blocks_into_chapters(
        blocks, fallback_title="Thiên đường của loài ếch", book_title="Thiên đường của loài ếch"
    )
    titles = [t for t, _ in chapters]
    assert titles == ["Thiên đường của loài ếch", "Chương 1", "Chương 2"]


def test_translated_toc_uses_publisher_chapter_boundaries():
    source = [
        _h(1, "カエルの楽園", page="page_0002.png"),
        _h(9, "カエルの楽園", page="page_0003.png"),
        _h(2, "第一章　旅立ち", page="page_0005.png"),
        _h(3, "1", lvl=2, page="page_0005.png"),
        _p(4, "Nội dung chương một " * 20),
        _h(5, "第二章", page="page_0010.png"),
        _p(6, "Nội dung chương hai " * 20),
        _h(7, "エピローグ", page="page_0015.png"),
        _p(8, "Lời kết " * 20),
    ]
    translated = [
        block.model_copy(
            update={
                "text": {
                    "カエルの楽園": "Thiên đường của loài ếch",
                    "第一章　旅立ち": "Chương 1: Khởi hành",
                    "第二章": "Chương 2",
                    "エピローグ": "Lời kết",
                }.get(block.text, block.text)
            }
        )
        for block in source
    ]
    publisher_toc = [
        {"label": "表紙"},
        {"label": "カエルの楽園"},
        {"label": "カエルの楽園"},
        {"label": "第一章"},
        {"label": "第二章"},
        {"label": "エピローグ"},
        {"label": "奥付"},
    ]

    chapters = group_blocks_into_chapters(
        translated,
        fallback_title="asin-b0873zp491",
        book_title="カエルの楽園",
        pub_title="カエルの楽園",
        publisher_toc=publisher_toc,
        source_blocks=source,
    )

    assert [title for title, _ in chapters] == [
        "Thiên đường của loài ếch",
        "Chương 1: Khởi hành",
        "Chương 2",
        "Lời kết",
    ]


def test_publisher_toc_does_not_use_ambiguous_substring_match():
    blocks = [_h(1, "第一章の前書き"), _h(2, "第一章の本文", page="page_0002.png")]
    assert _match_pub_toc_entry("第一章", blocks, {}, 0, set()) is None


def test_publisher_toc_matches_chapter_marker_before_heading_title():
    blocks = [_h(1, "第一章　旅立ち")]
    assert _match_pub_toc_entry("第一章", blocks, {}, 0, set()) == 0


def test_document_fingerprint_includes_page_position():
    block = _h(1, "第一章　旅立ち", page="page_0005.png")
    moved_block = block.model_copy(update={"source_pages": ["page_0006.png"]})
    assert document_fingerprint([block]) != document_fingerprint([moved_block])


def test_ocr_failure_summary_is_grouped():
    failed = [(f"page_{i:04d}.png", "Thất bại: ChatGPT lỗi") for i in range(2, 103)]
    msg = _format_ocr_failure_summary(failed, aborted_early=False)
    assert msg.count("ChatGPT lỗi") == 1 and "101 trang" in msg
