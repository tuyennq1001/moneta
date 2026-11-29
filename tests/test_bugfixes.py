from __future__ import annotations

from kindle_export.models import DocumentBlock
from kindle_export.ocr_pipeline import _format_ocr_failure_summary
from kindle_export.toc_utils import group_blocks_into_chapters, is_noise_heading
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


def test_ocr_failure_summary_is_grouped():
    failed = [(f"page_{i:04d}.png", "Thất bại: ChatGPT lỗi") for i in range(2, 103)]
    msg = _format_ocr_failure_summary(failed, aborted_early=False)
    assert msg.count("ChatGPT lỗi") == 1 and "101 trang" in msg
