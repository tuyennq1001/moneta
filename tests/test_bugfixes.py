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
    assert _match_pub_toc_entry("第一章", [_h(2, "第一章旅立ち")], {}, 0, set()) == 0


def test_publisher_toc_rejoins_heading_fragments_without_joining_next_chapter():
    blocks = [
        _h(1, "第1章"),
        _h(2, "旅立ち"),
        _h(3, "第2章 次の旅"),
    ]

    chapters = group_blocks_into_chapters(
        blocks,
        publisher_toc=[
            {"label": "第1章旅立ち"},
            {"label": "第2章 次の旅"},
        ],
    )

    assert [title for title, _ in chapters] == ["第1章 旅立ち", "第2章 次の旅"]


def test_publisher_toc_preserves_repeated_titles_at_distinct_positions():
    blocks = [
        _h(1, "Introduction"),
        _p(2, "First introduction." * 10),
        _h(3, "Introduction"),
        _p(4, "Second introduction." * 10),
    ]

    chapters = group_blocks_into_chapters(
        blocks,
        publisher_toc=[{"label": "Introduction"}, {"label": "Introduction"}],
    )

    assert len(chapters) == 2
    assert [chapter[1][0].id for chapter in chapters] == ["b1", "b3"]


def test_translated_book_title_replaces_japanese_frontmatter_and_toc_root():
    source = [
        _h(1, "公立小・中・高から東大に合格した３兄弟の母は何をしたのか？", page="page_0001.png"),
        _h(2, "はじめに", page="page_0002.png"),
        _p(3, "前書きの本文。" * 8).model_copy(update={"source_pages": ["page_0002.png"]}),
        _h(4, "第1章 本で学ばせてから", page="page_0005.png"),
        _p(5, "第一章の本文。" * 8).model_copy(update={"source_pages": ["page_0005.png"]}),
        _h(6, "第2章 上手に誘導する", page="page_0010.png"),
    ]
    translated = [
        block.model_copy(
            update={
                "text": {
                    "はじめに": "Lời mở đầu",
                    "第1章 本で学ばせてから": "Chương 1: Học qua sách trước",
                    "第2章 上手に誘導する": "Chương 2: Định hướng khéo léo",
                }.get(block.text, block.text)
            }
        )
        for block in source
    ]
    localized_title = "Người mẹ có ba con trai đỗ Đại học Tokyo"

    chapters = group_blocks_into_chapters(
        translated,
        fallback_title=localized_title,
        book_title="公立小・中・高から東大に合格した３兄弟の母は何をしたのか？",
        pub_title="公立小・中・高から東大に合格した３兄弟の母は何をしたのか？",
        publisher_toc=[
            {"label": "公立小・中・高から東大に合格した３兄弟の母は何をしたのか？"},
            {"label": "第1章 本で学ばせてから"},
            {"label": "第2章 上手に誘導する"},
        ],
        source_blocks=source,
        preferred_frontmatter_title=localized_title,
    )

    assert chapters[0][0] == localized_title
    assert all("公立小" not in title for title, _ in chapters)
    assert "Lời mở đầu" in [title for title, _ in chapters]


def test_publisher_positions_restore_chapters_when_ocr_misses_their_titles():
    first = _h(1, "第1章 はじめの一歩")
    first_body = _p(2, "第一章の本文。" * 12)
    missed = _h(3, "OCRで読み取れなかった見出し")
    missed_body = _p(4, "第二章の本文。" * 12)
    last = _h(5, "第3章 次の一歩")
    last_body = _p(6, "第三章の本文。" * 12)
    blocks = [first, first_body, missed, missed_body, last, last_body]
    offsets = [0]
    for block in blocks[:-1]:
        offsets.append(offsets[-1] + len(block.text))

    publisher_toc = [
        {"label": "第1章 はじめの一歩", "tocPositionId": offsets[0] + 100},
        {"label": "第2章 OCRでは失われた正式な見出し", "tocPositionId": offsets[2] + 100},
        {"label": "第3章 次の一歩", "tocPositionId": offsets[4] + 100},
    ]

    chapters = group_blocks_into_chapters(blocks, publisher_toc=publisher_toc)

    assert [title for title, _ in chapters] == [
        "第1章 はじめの一歩",
        "第2章 OCRでは失われた正式な見出し",
        "第3章 次の一歩",
    ]
    assert [chapter[1][0].id for chapter in chapters] == ["b1", "b3", "b5"]


def test_position_matched_missing_source_heading_keeps_translated_heading():
    source = [
        _h(1, "第1章 はじめに"),
        _p(2, "本文一" * 40),
        _h(3, "OCR誤認識された日本語見出し"),
        _p(4, "本文二" * 40),
        _h(5, "第3章 おわり"),
    ]
    translated = [
        block.model_copy(
            update={
                "text": {
                    "第1章 はじめに": "Chương 1: Bắt đầu",
                    "OCR誤認識された日本語見出し": "Chương 2: Tiêu đề đã dịch",
                    "第3章 おわり": "Chương 3: Kết thúc",
                }.get(block.text, block.text)
            }
        )
        for block in source
    ]
    offsets = [0]
    for block in source[:-1]:
        offsets.append(offsets[-1] + len(block.text))
    publisher_toc = [
        {"label": "第1章 はじめに", "tocPositionId": offsets[0] + 50},
        {"label": "第2章 別の見出し", "tocPositionId": offsets[2] + 50},
        {"label": "第3章 おわり", "tocPositionId": offsets[4] + 50},
    ]

    chapters = group_blocks_into_chapters(
        translated, publisher_toc=publisher_toc, source_blocks=source
    )

    assert [title for title, _ in chapters] == [
        "Chương 1: Bắt đầu",
        "Chương 2: Tiêu đề đã dịch",
        "Chương 3: Kết thúc",
    ]


def test_publisher_offsets_can_align_remaining_entries_from_one_text_anchor():
    blocks = [
        _h(1, "第1章 はじめに"),
        _p(2, "第一章の内容。" * 20),
        _h(3, "OCRの誤認識"),
        _p(4, "第二章の内容。" * 20),
        _h(5, "判読できない見出し"),
        _p(6, "第三章の内容。" * 20),
    ]
    offsets = [0]
    for block in blocks[:-1]:
        offsets.append(offsets[-1] + len(block.text))
    end_position = offsets[-1] + len(blocks[-1].text)
    publisher_toc = [
        {"label": "第1章 はじめに", "tocPositionId": offsets[0] + 100},
        {"label": "第2章 OCRで失われた章題", "tocPositionId": offsets[2] + 100},
        {"label": "第3章 判読不能", "tocPositionId": offsets[4] + 100},
        {"label": "終章", "tocPositionId": end_position + 100},
    ]

    chapters = group_blocks_into_chapters(blocks, publisher_toc=publisher_toc)

    assert [title for title, _ in chapters] == [
        "第1章 はじめに",
        "第2章 OCRで失われた章題",
        "第3章 判読不能",
    ]


def test_explicit_chapter_headings_split_even_when_nested_at_level_two():
    blocks = [
        _h(1, "はじめに", lvl=1),
        _p(2, "Mở đầu và giới thiệu." * 10),
        _h(3, "第1章 学習の準備", lvl=2),
        _p(4, "Chương một." * 10),
        _h(5, "第2章 学習の開始", lvl=2),
        _p(6, "Chương hai." * 10),
    ]

    chapters = group_blocks_into_chapters(blocks)

    assert [title for title, _ in chapters] == [
        "はじめに",
        "第1章 学習の準備",
        "第2章 学習の開始",
    ]


def test_printed_toc_without_contents_heading_does_not_capture_body_boundaries():
    blocks = [
        _h(1, "第1章 はじめに", page="page_0001.png"),
        _h(2, "第2章 学ぶ", page="page_0001.png"),
        _h(3, "第3章 まとめ", page="page_0001.png"),
        _h(4, "第1章 はじめに", page="page_0005.png"),
        _p(5, "本文一" * 20),
        _h(6, "第2章 学ぶ", page="page_0010.png"),
        _p(7, "本文二" * 20),
        _h(8, "第3章 まとめ", page="page_0015.png"),
        _p(9, "本文三" * 20),
    ]
    publisher_toc = [
        {"label": "第1章 はじめに"},
        {"label": "第2章 学ぶ"},
        {"label": "第3章 まとめ"},
    ]

    chapters = group_blocks_into_chapters(blocks, publisher_toc=publisher_toc)

    assert [title for title, _ in chapters] == [
        "Book",
        "第1章 はじめに",
        "第2章 学ぶ",
        "第3章 まとめ",
    ]
    assert [chapter[1][0].id for chapter in chapters[1:]] == ["b4", "b6", "b8"]


def test_document_fingerprint_includes_page_position():
    block = _h(1, "第一章　旅立ち", page="page_0005.png")
    moved_block = block.model_copy(update={"source_pages": ["page_0006.png"]})
    assert document_fingerprint([block]) != document_fingerprint([moved_block])


def test_ocr_failure_summary_is_grouped():
    failed = [(f"page_{i:04d}.png", "Thất bại: ChatGPT lỗi") for i in range(2, 103)]
    msg = _format_ocr_failure_summary(failed, aborted_early=False)
    assert msg.count("ChatGPT lỗi") == 1 and "101 trang" in msg


def test_near_duplicate_signature_tolerates_tiny_pixel_noise(tmp_path):
    from PIL import Image, ImageDraw

    from kindle_export.storage import analyze_page_image, signatures_match

    base = Image.new("RGB", (800, 600), "white")
    ImageDraw.Draw(base).text((100, 200), "Hello Kindle page", fill="black")
    noisy = base.copy()
    noisy.putpixel((400, 300), (64, 64, 64))
    other = Image.new("RGB", (800, 600), "white")
    ImageDraw.Draw(other).rectangle((100, 100, 700, 500), fill="black")
    a, b, c = (analyze_page_image(_png_bytes(i)) for i in (base, noisy, other))
    assert a["md5"] != b["md5"]
    assert signatures_match(a["signature"], b["signature"])
    assert not signatures_match(a["signature"], c["signature"])
    from kindle_export.storage import near_duplicate_images

    assert near_duplicate_images(_png_bytes(base), _png_bytes(noisy))
    assert not near_duplicate_images(_png_bytes(base), _png_bytes(other))


def _png_bytes(image):
    from io import BytesIO

    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_publisher_toc_ignores_printed_toc_page_entries():
    from kindle_export.models import DocumentBlock
    from kindle_export.toc_utils import group_blocks_into_chapters

    def blk(i, type_, text, page):
        return DocumentBlock(id=f"b{i}", type=type_, level=1 if type_ == "heading" else 0,
                             text=text, source_pages=[page])

    long = "This is a long body paragraph that clearly belongs to real content and not the TOC. " * 2
    blocks = [
        blk(0, "heading", "Table of Contents", "page_0001.png"),
        blk(1, "paragraph", "Introduction", "page_0001.png"),
        blk(2, "paragraph", "Ch 1 - First chapter", "page_0001.png"),
        blk(3, "heading", "Introduction", "page_0002.png"),
        blk(4, "paragraph", long, "page_0002.png"),
        blk(5, "heading", "1 First chapter", "page_0003.png"),
        blk(6, "paragraph", long, "page_0003.png"),
    ]
    toc = [
        {"label": "Introduction", "tocPositionId": 10},
        {"label": "Ch 1 - First chapter", "tocPositionId": 500},
    ]
    chapters = group_blocks_into_chapters(
        blocks=blocks, fallback_title="Book", book_title="Book", pub_title="Book",
        book_author="", publisher_toc=toc,
    )
    sizes = {title: len(items) for title, items in chapters}
    assert all(n >= 2 for title, n in sizes.items() if "First" in title or title == "Introduction"), sizes


def test_edition_more_menu_survives_detail_poll_refresh():
    import subprocess
    from pathlib import Path

    app_js = Path("kindle_export/static/app.js")
    syntax = subprocess.run(["node", "--check", str(app_js)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    src = app_js.read_text(encoding="utf-8")
    assert "const editionMenuIsOpen = hasOpenEditionMenu();" in src
    assert "if (!translationPanelVisible && !sourceSelectIsActive && !editionMenuIsOpen)" in src
    assert "else if (editionMenuIsOpen)" in src
    assert "closeActiveEditionMenu(false);" in src

    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");
const start = src.indexOf("const openEditionHistoryKeys");
const end = src.indexOf("function renderEditionMoreMenu");
const snippet = src.slice(start, end);

let triggerAttrs = {};
const trigger = {
  setAttribute(k, v) { triggerAttrs[k] = v; },
  getBoundingClientRect() { return { right: 500, bottom: 200, top: 170 }; },
};
const popover = {
  hidden: true,
  style: {},
  contains() { return false; },
  getBoundingClientRect() { return { width: 180, height: 120 }; },
};
let renderCalls = 0;
let timers = [];
const ctx = {
  $: (id) => id === "editionsMatrix" ? { contains: (el) => el === trigger } : null,
  currentView: "detail",
  currentBookDetail: { book_id: "b1" },
  renderDetailView() { renderCalls += 1; },
  window: {
    innerWidth: 1200,
    innerHeight: 800,
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout() {},
    addEventListener() {},
  },
  document: { addEventListener() {} },
};
vm.runInNewContext(
  snippet + "; this._api = { openEditionMenu, closeActiveEditionMenu, hasOpenEditionMenu, setDeferred: (v) => { editionsMatrixRenderDeferred = v; } };",
  ctx
);
ctx._api.openEditionMenu(trigger, popover);
if (!ctx._api.hasOpenEditionMenu() || popover.hidden) throw new Error("Menu should be open");
ctx._api.setDeferred(true);
ctx._api.closeActiveEditionMenu();
if (ctx._api.hasOpenEditionMenu() || !popover.hidden) throw new Error("Menu should close");
while (timers.length) timers.shift()();
if (renderCalls !== 1) throw new Error("Expected 1 deferred render after menu close, got " + renderCalls);
"""
    run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout


def test_sidebar_syncs_current_book_and_background_running_books():
    import subprocess

    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");
const syncStart = src.indexOf("function syncBookSummaryIntoSidebar(");
const syncEnd = src.indexOf("async function refreshCurrentBook()");
const syncSnippet = src.slice(syncStart, syncEnd);
const pollStart = src.indexOf("async function pollLoop()");
const pollEnd = src.indexOf("(async function bootstrap()");
const pollSnippet = src.slice(pollStart, pollEnd);

let sidebarCalls = 0;
let booksFetchCalls = 0;
const ctx = {
  books: [
    { book_id: "b1", title: "Book 1", page_count: 10, capture_state: "complete", exports: [], latest_job: { status: "running" } },
    { book_id: "b2", title: "Book 2", page_count: 0, capture_state: "empty", exports: [], latest_job: { status: "running" } },
  ],
  currentBookId: "b1",
  currentBookDetail: { book_id: "b1", title: "Book 1", page_count: 10, capture_state: "complete", exports: [], latest_job: { status: "completed" } },
  currentView: "detail",
  renderSidebar() { sidebarCalls += 1; },
  async loadAmazonStatus() {},
  async refreshCurrentBook() {},
  async loadPreviewData() {},
  async api(url) {
    if (url === "/api/books") {
      booksFetchCalls += 1;
      return {
        books: [
          { book_id: "b1", title: "Book 1", page_count: 10, capture_state: "complete", exports: [], latest_job: { status: "completed" } },
          { book_id: "b2", title: "Book 2", page_count: 0, capture_state: "empty", exports: [], latest_job: { status: "failed" } },
        ],
      };
    }
    return {};
  },
};
vm.runInNewContext(syncSnippet + "\\n" + pollSnippet + "; this._sync = syncBookSummaryIntoSidebar; this._poll = pollLoop;", ctx);
ctx._sync(ctx.currentBookDetail);
if (ctx.books[0].latest_job.status !== "completed" || sidebarCalls !== 1) {
  throw new Error("Expected syncBookSummaryIntoSidebar to clear running status and renderSidebar");
}
(async () => {
  await ctx._poll();
  if (booksFetchCalls !== 1 || ctx.books[1].latest_job.status !== "failed" || sidebarCalls !== 2) {
    throw new Error("Expected pollLoop to refresh /api/books while another book is running");
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""
    run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout


def test_sample_reader_url_and_wait_diagnostics(tmp_path, monkeypatch):
    import json
    import threading
    import pytest
    import kindle_export.autopilot_web as aw

    cache_path = tmp_path / "kindle_library.json"
    cache_path.write_text(
        json.dumps(
            {
                "domain": "read.amazon.co.jp",
                "books": [
                    {
                        "asin": "B00C7PU87G",
                        "origin_type": "PURCHASE",
                        "resource_type": "EBOOK_SAMPLE",
                        "is_sample": False,
                        "cover_url": "https://m.media-amazon.com/images/I/test.jpg",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(aw, "KINDLE_LIBRARY_CACHE", cache_path)
    entry = aw._cached_library_entry("B00C7PU87G", "read.amazon.co.jp")
    assert entry is not None and entry["is_sample"] is True
    assert aw._build_reader_url("read.amazon.co.jp", "B00C7PU87G", is_sample=True) == (
        "https://read.amazon.co.jp/?asin=B00C7PU87G&isSample=true"
    )
    assert aw._build_reader_url("read.amazon.co.jp", "B00C7PU87G", is_sample=False) == (
        "https://read.amazon.co.jp/?asin=B00C7PU87G"
    )

    class _TimeoutError(Exception):
        pass

    TimeoutErrorCls = type("TimeoutError", (_TimeoutError,), {})

    class _FakeLoc:
        def __init__(self, count=0):
            self._count = count

        @property
        def first(self):
            return self

        def count(self):
            return self._count

        def is_visible(self):
            return False

        def locator(self, _sel):
            return _FakeLoc(0)

    class _FakePage:
        url = "https://read.amazon.co.jp/?asin=B00C7PU87G&isSample=true"

        def wait_for_selector(self, _selector, timeout=0):
            raise TimeoutErrorCls("timeout")

        def locator(self, _sel):
            return _FakeLoc(0)

    with pytest.raises(RuntimeError, match="EBOOK_SAMPLE"):
        aw._wait_for_selector_interruptibly(
            _FakePage(),
            "#kr-renderer",
            0,
            threading.Event(),
            is_sample=True,
            expected_asin="B00C7PU87G",
        )


def test_render_amazon_login_state_disables_settings_login_when_logged_in():
    import subprocess
    from pathlib import Path

    app_js = (
        Path(__file__).resolve().parents[1]
        / "kindle_export"
        / "static"
        / "app.js"
    ).read_text(encoding="utf-8")

    start = app_js.index("function isAmazonLoginBusy()")
    end = app_js.index("async function loadAmazonStatus()")
    snippet = app_js[start:end]

    node_script = f"""
const vm = require("vm");
const elements = new Map();
function el(id) {{
  if (!elements.has(id)) {{
    elements.set(id, {{ id, hidden: false, disabled: false, textContent: "", className: "", title: "" }});
  }}
  return elements.get(id);
}}
const ctx = {{
  $: (id) => el(id),
  document: {{ querySelector: () => null }},
  amazonLoginPending: false,
  amazonStopPending: false,
  amazonLibraryPending: false,
  amazonLoginRequired: false,
  amazonLoginError: "",
  currentBookDetail: null,
  amazonStatus: {{ has_profile: false, auth_job: null, browser_session: null }},
}};
vm.runInNewContext({snippet!r} + "; this._render = renderAmazonLoginState;", ctx);

ctx._render();
if (el("setLoginAmazonJpBtn").disabled !== false) {{
  throw new Error("Expected setLoginAmazonJpBtn enabled when not logged in");
}}

ctx.amazonStatus = {{ has_profile: true, auth_job: null, browser_session: null }};
ctx._render();
if (el("setLoginAmazonJpBtn").disabled !== true) {{
  throw new Error("Expected setLoginAmazonJpBtn disabled when already logged in");
}}

ctx.amazonLoginRequired = true;
ctx._render();
if (el("setLoginAmazonJpBtn").disabled !== false) {{
  throw new Error("Expected setLoginAmazonJpBtn re-enabled when loginRequired is true");
}}

ctx.amazonLoginRequired = false;
ctx.amazonStatus = {{
  has_profile: true,
  auth_job: {{ status: "completed", updated_at: "2026-12-01T00:00:00Z" }},
  library_job: {{
    status: "failed",
    updated_at: "2026-12-15T05:51:35Z",
    error: "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
  }},
  browser_session: null
}};
ctx._render();
if (el("amazonLoginBtn").hidden !== false || el("setLoginAmazonJpBtn").disabled !== false) {{
  throw new Error("Expected login controls re-enabled when latest library_job failed with auth expiry");
}}

ctx.amazonStatus.auth_job = {{ status: "completed", updated_at: "2026-12-15T06:00:00Z" }};
ctx._render();
if (el("amazonLoginBtn").hidden !== true || el("setLoginAmazonJpBtn").disabled !== true) {{
  throw new Error("Expected login controls restored after newer auth_job completed");
}}
"""
    run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout


def test_settings_save_keeps_modal_open_and_css_controls_aligned():
    from pathlib import Path

    static_dir = Path(__file__).resolve().parents[1] / "kindle_export" / "static"
    css = (static_dir / "styles.css").read_text(encoding="utf-8")
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")

    assert 'id="settingsSaveStatus"' in html
    assert ".translation-panel-fields .translation-style-select-row select" in css
    assert "white-space: nowrap; flex-shrink: 0; height: 36px;" in css
    assert "height: 36px;\n  min-height: 36px;" in css

    save_start = app_js.index("async function persistSettingsModal()")
    save_end = app_js.index("// Background Poll", save_start)
    save_block = app_js[save_start:save_end]
    assert "closeSettingsModal()" not in save_block
    assert 'setSettingsSaveStatus("✅ Đã tự động lưu", "saved")' in save_block
    assert "syncDraftDefaultStyleSelect();" in save_block
    assert 'id="saveSettingsBtn"' not in html
    assert 'id="cancelSettingsBtn"' not in html


def test_sparse_credit_page_does_not_merge_into_next_chapter(tmp_path):
    from PIL import Image

    from kindle_export.models import CachedPageOCR, OCRBlock
    from kindle_export.ocr_pipeline import merge_pages_into_document, should_merge_paragraphs
    from kindle_export.storage import BookWorkspace, atomic_write_json

    assert should_merge_paragraphs("底本装画　loundraw", "先生、頭がおかしくなっちゃったので。", "ja") is False

    ws = BookWorkspace(tmp_path / "book")
    ws.ensure_dirs()
    for idx, blocks in [
        (1, [OCRBlock(type="paragraph", text="底本装丁　bookwall"), OCRBlock(type="paragraph", text="底本装画　loundraw")]),
        (2, [OCRBlock(type="paragraph", text="先生、頭がおかしくなっちゃったので、今日の体育を休ませてください。")]),
    ]:
        p = ws.pages_dir / f"page_{idx:04d}.png"
        Image.new("RGB", (400, 600), "white").save(p)
        atomic_write_json(
            ws.ocr_cache_path(p),
            CachedPageOCR(page_name=p.name, detected_language="ja", blocks=blocks).model_dump(),
        )

    doc = merge_pages_into_document(ws)
    assert [b.text for b in doc.blocks] == [
        "底本装丁　bookwall",
        "底本装画　loundraw",
        "先生、頭がおかしくなっちゃったので、今日の体育を休ませてください。",
    ]


def test_numeric_novel_sections_split_separately_from_frontmatter_disclaimer():
    blocks = [
        _p(0, "また、同じ夢を見ていた").model_copy(update={"source_pages": ["page_0002.png"]}),
        _p(1, "住野よる").model_copy(update={"source_pages": ["page_0002.png"]}),
        _h(2, "お断り", lvl=2, page="page_0003.png"),
        _p(3, "電子書籍化に関するお断り文です。").model_copy(update={"source_pages": ["page_0003.png"]}),
        _p(4, "底本装画　loundraw").model_copy(update={"source_pages": ["page_0004.png"]}),
        _p(5, "先生、頭がおかしくなっちゃったので。" * 8).model_copy(update={"source_pages": ["page_0005.png"]}),
        _h(6, "2", lvl=1, page="page_0023.png"),
        _p(7, "二番目の章の本文。" * 8).model_copy(update={"source_pages": ["page_0023.png"]}),
        _h(8, "3", lvl=1, page="page_0032.png"),
        _p(9, "三番目の章の本文。" * 8).model_copy(update={"source_pages": ["page_0032.png"]}),
        _h(10, "4", lvl=1, page="page_0050.png"),
        _p(11, "四番目の章の本文。" * 8).model_copy(update={"source_pages": ["page_0050.png"]}),
    ]
    offsets = [0]
    for blk in blocks[:-1]:
        offsets.append(offsets[-1] + len(blk.text))
    last_pos = offsets[-1] + len(blocks[-1].text)
    publisher_toc = [
        {"label": "表紙", "tocPositionId": 0},
        {"label": "本文", "tocPositionId": offsets[5] + 5},
        {"label": "奥付", "tocPositionId": last_pos},
    ]

    chapters = group_blocks_into_chapters(
        blocks,
        fallback_title="また、同じ夢を見ていた",
        book_title="また、同じ夢を見ていた",
        pub_title="また、同じ夢を見ていた",
        publisher_toc=publisher_toc,
        pub_last_position=last_pos,
    )
    assert [title for title, _ in chapters] == ["また、同じ夢を見ていた", "お断り", "1", "2", "3", "4"]
    assert len(chapters[1][1]) == 3  # お断り + disclaimer + credit only, not the novel!


def test_translation_advanced_ui_spacing_and_focus_rings():
    from pathlib import Path
    import re

    root = Path(__file__).resolve().parents[1]
    html = (root / "kindle_export" / "static" / "index.html").read_text(encoding="utf-8")
    css = (root / "kindle_export" / "static" / "styles.css").read_text(encoding="utf-8")

    # Home "Phong cách" select must use explicit wrapper + label[for] so label-to-control
    # gap separates the label from the 2px focus outline + 2px offset.
    assert '<div class="auto-translation-style-field">' in html
    assert '<label for="autoTranslationStyle">Phong cách</label>' in html
    assert not re.search(r"<label>\s*Phong cách\s*<select id=\"autoTranslationStyle\"", html)
    assert ".auto-translation-advanced { margin-top: 12px; }" in css
    assert ".auto-translation-model-field, .auto-translation-style-field, .translation-model-field { display: grid; gap: 8px; }" in css
    assert ".translation-advanced-options { display: grid; gap: 14px; margin-top: 12px; }" in css
    assert ".translation-panel-fields > .translation-advanced-check { margin-top: calc(1.35em + 8px); min-height: 36px; line-height: 1.35; }" in css
    assert "textarea:focus-visible" in css


def test_resume_ocr_uses_provider_selected_in_ui():
    from pathlib import Path

    app_js = (
        Path(__file__).resolve().parents[1] / "kindle_export" / "static" / "app.js"
    ).read_text(encoding="utf-8")
    start = app_js.index("async function resumeOcrFromSavedPages()")
    block = app_js[start : app_js.index("/* ================= IN-APP READER", start)]
    assert block.index('$("detailProviderSelect").value') < block.index(
        "last_autopilot_request?.provider"
    )
    assert "isProviderReady(provider)" in block


def test_modals_dismiss_on_backdrop_esc_header_and_fit_viewport():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    static_dir = root / "kindle_export" / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    css = (static_dir / "styles.css").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")

    # Single header close button on settings modal, single close button on reader cover & new book modals
    assert 'id="closeSettingsHeaderBtn"' in html
    assert 'id="cancelNewBookBtn"' in html
    assert 'id="readerCoverCloseBtn"' in html
    assert '$("closeSettingsHeaderBtn")?.addEventListener("click", closeSettingsModal);' in app_js
    assert '$("cancelNewBookBtn").addEventListener("click", closeNewBookModal);' in app_js

    # Settings auto-save schedules/persists changes directly without requiring a Save button
    assert "scheduleSettingsAutoSave(450);" in app_js
    assert "scheduleSettingsAutoSave(0);" in app_js

    # Every modal backdrop closes on outside click (and Escape)
    assert 'bindModalBackdropClose($("settingsModal"), closeSettingsModal);' in app_js
    assert 'bindModalBackdropClose($("newBookModal"), closeNewBookModal);' in app_js
    assert 'bindModalBackdropClose($("readerCoverDialog"), closeReaderCoverDialog);' in app_js
    assert 'e.key === "Escape" && $("newBookModal")?.style.display !== "none"' in app_js
    assert "closeNewBookModal();" in app_js

    # Settings modal uses flex-column sizing inside viewport so header and footer never overflow off-screen
    assert "max-height: calc(100vh - 32px);" in css
    assert "max-height: calc(100dvh - 32px);" in css
    assert ".settings-modal-body { flex: 1 1 auto; min-height: 0; overflow-y: auto;" in css
    assert ".settings-modal-footer {\n  flex: 0 0 auto;" in css


def test_amazon_shelf_empty_state_shows_login_when_session_expired():
    import subprocess
    from pathlib import Path

    app_js = (
        Path(__file__).resolve().parents[1]
        / "kindle_export"
        / "static"
        / "app.js"
    ).read_text(encoding="utf-8")

    auth_helpers = app_js[
        app_js.index("function isAmazonSessionError(message)") : app_js.index(
            "function syncAmazonCaptureButtons()"
        )
    ]
    shelf_start = app_js.index("function renderAmazonShelf()")
    shelf_end = app_js.index("emptyEl.hidden = true;", shelf_start)
    shelf_snippet = app_js[shelf_start:shelf_end] + "\n}\n"

    node_script = f"""
const vm = require("vm");
const elements = new Map();
function el(id) {{
  if (!elements.has(id)) {{
    elements.set(id, {{ id, hidden: false, disabled: false, textContent: "" }});
  }}
  return elements.get(id);
}}
const ctx = {{
  $: (id) => el(id),
  amazonLoginRequired: false,
  amazonLoginError: "",
  amazonStatus: {{
    has_profile: true,
    library: {{ books: [] }},
    auth_job: null,
    library_job: {{
      status: "failed",
      error: "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
    }}
  }},
}};
vm.runInNewContext({(auth_helpers + shelf_snippet)!r} + "; this._renderShelf = renderAmazonShelf;", ctx);
ctx._renderShelf();
if (el("shelfEmptyLoginBtn").hidden !== false) {{
  throw new Error("Expected shelfEmptyLoginBtn visible when session expired despite has_profile=true");
}}
if (el("shelfEmptySyncBtn").hidden !== true) {{
  throw new Error("Expected shelfEmptySyncBtn hidden when login is required");
}}
if (!el("shelfEmptyText").textContent.includes("hết hạn")) {{
  throw new Error("Expected expired-session hint in shelfEmptyText");
}}
"""
    run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout




