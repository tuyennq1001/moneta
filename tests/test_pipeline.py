from __future__ import annotations

import base64
import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from kindle_export.capture_mac import PageIngestTracker
from kindle_export.config import AppSettings
from kindle_export.epub_builder import build_epub_file
from kindle_export.models import CachedPageOCR, OCRBlock, TranslatedDocument
from kindle_export.ocr_pipeline import merge_pages_into_document, should_merge_paragraphs
from kindle_export.server import app
from kindle_export.storage import (
    BookWorkspace,
    analyze_page_image,
    atomic_write_json,
    document_fingerprint,
    save_cover_image,
)


def _make_page_png(
    size: tuple[int, int] = (1200, 800),
    bg: tuple[int, int, int] = (255, 255, 255),
    center_marker: str = "A",
    header_clock: str = "10:00",
) -> bytes:
    img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(img)
    # Draw changing clock in top 5% (outside central 76% region)
    draw.rectangle((10, 10, 220, 50), fill=(220, 220, 220))
    draw.text((20, 20), header_clock, fill=(0, 0, 0))
    # Draw bottom progress bar in bottom 5% (outside central 76% region)
    draw.rectangle((10, size[1] - 45, size[0] - 10, size[1] - 10), fill=(230, 230, 230))
    draw.text((30, size[1] - 35), header_clock, fill=(20, 20, 20))

    # Draw content in the middle
    if center_marker:
        for i, ch in enumerate(center_marker):
            x = 200 + (i * 35) % 700
            y = 200 + ((i * 53) % 350)
            draw.rectangle((x, y, x + 22, y + 22), fill=(20, 20, 20))
            draw.text((x + 4, y + 4), ch, fill=(255, 255, 255))

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_md5_ignores_top_and_bottom_bars(tmp_path: Path) -> None:
    p1 = _make_page_png(center_marker="PAGE_ONE", header_clock="11:41 AM - 12%")
    p2 = _make_page_png(center_marker="PAGE_ONE", header_clock="11:42 AM - Notification!")
    p3 = _make_page_png(center_marker="PAGE_TWO", header_clock="11:42 AM - 13%")

    info1 = analyze_page_image(p1)
    info2 = analyze_page_image(p2)
    info3 = analyze_page_image(p3)

    assert not info1["is_black_drm"]
    assert info1["md5"] == info2["md5"]
    assert info1["md5"] != info3["md5"]


def test_black_drm_frame_detected() -> None:
    buf = BytesIO()
    Image.new("RGB", (1200, 800), (0, 0, 0)).save(buf, format="PNG")
    info = analyze_page_image(buf.getvalue())
    assert info["is_black_drm"] is True

    ws = BookWorkspace(Path("/tmp/test_drm_ws_check"))
    tracker = PageIngestTracker(ws, same_limit=3, resume=False)
    try:
        try:
            tracker.ingest(buf.getvalue())
            assert False, "Expected RuntimeError on solid black DRM screen"
        except RuntimeError as exc:
            assert "màn hình đen" in str(exc)
    finally:
        import shutil
        shutil.rmtree(ws.root, ignore_errors=True)


def test_japanese_cross_page_merge_and_epub_validity(tmp_path: Path) -> None:
    ws = BookWorkspace(tmp_path / "kaeru-book")
    ws.ensure_dirs()
    meta = ws.load_metadata()
    meta.title = "カエルの楽園 & <Special> \x0cTitle"
    meta.author = "百田尚樹"
    ws.save_metadata(meta)

    # Create 4 pages: Cover, Page 2 (ends mid-sentence), Page 3 (full-page illustration), Page 4 (completes sentence + table)
    for idx in range(1, 5):
        img_bytes = _make_page_png(center_marker=f"P{idx}")
        (ws.pages_dir / f"page_{idx:04d}.png").write_bytes(img_bytes)

    # Page 1: Cover
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0001.png"),
        CachedPageOCR(
            page_name="page_0001.png",
            is_cover=True,
            detected_language="ja",
            blocks=[
                OCRBlock(type="heading", level=1, text="カエルの楽園"),
                OCRBlock(type="heading", level=2, text="百田尚樹"),
            ],
        ).model_dump(),
    )

    # Page 2: Chapter 1 + broken Japanese sentence at end (no terminal punctuation, plus full-width space test)
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0002.png"),
        CachedPageOCR(
            page_name="page_0002.png",
            is_cover=False,
            detected_language="ja",
            blocks=[
                OCRBlock(type="heading", level=1, text="第一章　旅立ち"),
                OCRBlock(
                    type="paragraph",
                    text="沼に集まったカエルたちは、「そうだ、その通り！」と声を上げました。　",
                ),
                OCRBlock(
                    type="paragraph",
                    text="プロメテウスは以前、元老会議でウシガエルと戦おうという",
                ),
            ],
        ).model_dump(),
    )

    # Page 3: Full-page illustration sitting right between the split sentence!
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0003.png"),
        CachedPageOCR(
            page_name="page_0003.png",
            is_cover=False,
            detected_language="ja",
            blocks=[
                OCRBlock(
                    type="illustration",
                    text="ナパージュの地図",
                    bbox=[150, 150, 850, 850],
                )
            ],
        ).model_dump(),
    )

    # Page 4: Continuation of Page 2's broken sentence + XML special chars + table
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0004.png"),
        CachedPageOCR(
            page_name="page_0004.png",
            is_cover=False,
            detected_language="ja",
            blocks=[
                OCRBlock(
                    type="paragraph",
                    text="言語道断なことを主張しました <テスト & '引用'>\x0c。",
                ),
                OCRBlock(
                    type="table",
                    text="戦力比較",
                    table_rows=[["陣営", "兵力"], ["カエル", "100"], ["ウシガエル", "50"]],
                ),
            ],
        ).model_dump(),
    )

    merged = merge_pages_into_document(ws)
    assert merged.cover_rel_path == "assets/cover.jpg"
    assert merged.content_fingerprint
    assert (ws.root / merged.cover_rel_path).is_file()
    assert merged.merged_sentence_count == 1
    assert all(block.text not in {"カエルの楽園", "百田尚樹"} for block in merged.blocks)

    prose_blocks = [b for b in merged.blocks if b.type == "paragraph"]
    assert len(prose_blocks) == 2
    assert (
        prose_blocks[1].text
        == "プロメテウスは以前、元老会議でウシガエルと戦おうという言語道断なことを主張しました <テスト & '引用'>\x0c。"
    )

    # Build Original EPUB and validate every XML/XHTML/OPF file inside the archive!
    epub_path = build_epub_file(ws, mode="original")
    assert epub_path.is_file()
    assert epub_path.with_suffix(".json").is_file()
    assert ws.status_summary()["editions"]["original"]["ready"] is True

    save_cover_image(ws, _make_page_png(center_marker="UPDATED_COVER"))
    assert ws.status_summary()["editions"]["original"]["ready"] is False
    epub_path = build_epub_file(ws, mode="original")
    assert ws.status_summary()["editions"]["original"]["ready"] is True

    translated_blocks = [block.model_copy(deep=True) for block in merged.blocks]
    translated_blocks[0].text = "Thiên đường của loài ếch"
    translated = TranslatedDocument(
        book_id=ws.book_id,
        target_language="vi",
        translated_title="Thiên đường của loài ếch",
        source_book_title=meta.title,
        source_fingerprint=merged.content_fingerprint,
        blocks=translated_blocks,
    )
    atomic_write_json(ws.translated_doc_path("vi"), translated.model_dump())
    translated_epub = build_epub_file(ws, mode="translated", target_lang="vi")
    assert translated_epub.is_file()
    assert ws.status_summary()["editions"]["vi"]["ready"] is True
    with zipfile.ZipFile(translated_epub, "r") as zf:
        opf_name = next(name for name in zf.namelist() if name.endswith(".opf"))
        opf_root = ET.fromstring(zf.read(opf_name))
        dc_titles = [
            element.text
            for element in opf_root.iter()
            if element.tag.rsplit("}", 1)[-1] == "title"
        ]
        assert "Thiên đường của loài ếch" in dc_titles
    translated.blocks[0].text = "Nội dung bản dịch đã thay đổi"
    atomic_write_json(ws.translated_doc_path("vi"), translated.model_dump())
    assert ws.status_summary()["editions"]["vi"]["ready"] is False

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = set(zf.namelist())
        assert "EPUB/images/cover.jpg" in names
        assert "EPUB/cover.xhtml" in names
        assert any(n.startswith("EPUB/images/img_page_0003") for n in names)

        # Ensure every XML / XHTML / OPF / NCX parses strictly with ElementTree (zero XML breakage!)
        xhtml_checked = 0
        for name in names:
            if name.endswith((".xhtml", ".opf", ".ncx", ".xml")):
                raw_xml = zf.read(name)
                assert b"\x0c" not in raw_xml
                ET.fromstring(raw_xml)
                if name.endswith("chap_001.xhtml"):
                    xhtml_checked += 1
                    txt = raw_xml.decode("utf-8")
                    assert 'lang="ja"' in txt and 'xml:lang="ja"' in txt
                    assert "&lt;テスト &amp;" in txt
                    assert '<table class="book-table">' in txt
                    # Ensure stylesheet is linked ONLY ONCE
                    assert txt.count("style/main.css") == 1
        assert xhtml_checked == 1

    merged.blocks[0].text = "Changed source title"
    merged.content_fingerprint = document_fingerprint(merged.blocks)
    atomic_write_json(ws.merged_path, merged.model_dump())
    assert ws.status_summary()["editions"]["original"]["ready"] is False

    stale_translation = TranslatedDocument(
        book_id=ws.book_id,
        target_language="vi",
        source_fingerprint="stale-source-fingerprint",
        blocks=merged.blocks,
    )
    atomic_write_json(ws.translated_doc_path("vi"), stale_translation.model_dump())
    try:
        build_epub_file(ws, mode="translated", target_lang="vi")
        assert False, "Expected stale translation to be rejected"
    except RuntimeError as exc:
        assert "không khớp" in str(exc)


def test_sentence_merge_edge_cases() -> None:
    # Full-width space after Japanese exclamation should NOT merge
    assert should_merge_paragraphs("本当ですか！？　", "次の段落です。", "ja") is False
    # Heading/short label should NOT merge
    assert should_merge_paragraphs("目次", "第一章", "ja") is False
    # Bullet list on next page should NOT merge
    assert should_merge_paragraphs("以下の項目がある", "・項目A", "ja") is False
    # Genuine incomplete sentence SHOULD merge
    assert should_merge_paragraphs("彼は昨日東京へ行くつもりだったと誰にも", "言わなかった。", "ja") is True


def test_web_extension_ingest_api_flow(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    client = TestClient(app)
    r = client.post(
        "/api/books",
        json={"title": "Test Web Book", "author": "Author", "reading_direction": "left", "source_type": "web"},
    )
    assert r.status_code == 200
    book_id = r.json()["book_id"]

    r_start = client.post(f"/api/books/{book_id}/web-capture/start", json={"same_limit": 3, "resume": False})
    assert r_start.status_code == 200

    p1_b64 = base64.b64encode(_make_page_png(center_marker="WEB_P1")).decode("ascii")
    p2_b64 = base64.b64encode(_make_page_png(center_marker="WEB_P2")).decode("ascii")

    res1 = client.post(f"/api/books/{book_id}/web-capture/ingest", json={"image_base64": p1_b64}).json()
    assert res1["status"] == "saved"
    assert res1["total_pages"] == 1

    res2 = client.post(f"/api/books/{book_id}/web-capture/ingest", json={"image_base64": p2_b64}).json()
    assert res2["status"] == "saved"
    assert res2["total_pages"] == 2

    # Simulate end of book: 3 consecutive identical pages
    for dup_i in range(1, 4):
        dup_res = client.post(f"/api/books/{book_id}/web-capture/ingest", json={"image_base64": p2_b64}).json()
        assert dup_res["status"] == "duplicate"
        assert dup_res["consecutive_duplicates"] == dup_i
        assert dup_res["done"] is (dup_i == 3)
        # Ensure duplicate frames are NOT polluting saved pages!
        assert dup_res["total_pages"] == 2


def test_cover_upload_is_shared_with_preview_and_survives_recapture(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)
    client = TestClient(app)

    created = client.post("/api/books", json={"title": "Test Cover", "author": "Author"})
    book_id = created.json()["book_id"]
    uploaded = client.post(
        f"/api/books/{book_id}/cover",
        files={"file": ("cover.png", _make_page_png(center_marker="COVER"), "image/png")},
    )
    assert uploaded.status_code == 200

    preview = client.get(f"/api/books/{book_id}/preview?mode=images").json()
    assert preview["cover_url"] == uploaded.json()["cover_url"]
    assert client.get(preview["cover_url"]).status_code == 200

    workspace = BookWorkspace(books_tmp / book_id)
    workspace.assets_dir.mkdir(parents=True, exist_ok=True)
    (workspace.assets_dir / "cover.jpg").write_bytes(_make_page_png(center_marker="AUTO_COVER"))
    atomic_write_json(workspace.translated_doc_path("vi"), {"book_id": book_id})
    workspace.clear_pages_and_cache()
    assert not workspace.translated_doc_path("vi").exists()
    assert (workspace.assets_dir / "custom_cover.jpg").is_file()
    assert (workspace.assets_dir / "cover.jpg").is_file()
    atomic_write_json(workspace.translated_doc_path("vi"), {"book_id": book_id})
    workspace.reset_for_full_recapture()
    assert not workspace.translated_doc_path("vi").exists()
    assert (workspace.assets_dir / "custom_cover.jpg").is_file()
    assert (workspace.assets_dir / "cover.jpg").is_file()
