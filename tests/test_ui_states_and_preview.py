from __future__ import annotations

import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from kindle_export.capture_mac import PageIngestTracker
from kindle_export.models import CachedPageOCR, DocumentBlock, MergedDocument, OCRBlock, TranslatedDocument
from kindle_export.server import app
from kindle_export.storage import BookWorkspace, atomic_write_json, document_fingerprint, save_cover_image


def _make_img(marker: str) -> bytes:
    img = Image.new("RGB", (800, 1000), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle((200, 250, 500, 450), fill=(30, 30, 30))
    d.text((220, 270), marker, fill=(255, 255, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_resume_tracker_skips_existing_and_tracks_partial_vs_complete(tmp_path: Path) -> None:
    ws = BookWorkspace(tmp_path / "asin-b0873zp491")
    ws.ensure_dirs()
    assert ws.status_summary()["capture_state"] == "empty"
    assert ws.status_summary()["asin"] == "B0873ZP491"

    t1 = PageIngestTracker(ws, same_limit=3, resume=False)
    r1 = t1.ingest(_make_img("PAGE_1"))
    r2 = t1.ingest(_make_img("PAGE_2"))
    assert r1["status"] == "saved" and r2["status"] == "saved"
    assert ws.status_summary()["capture_state"] == "partial"

    # Resume session sees PAGE_1 and PAGE_2 again -> skips without stopping early
    t2 = PageIngestTracker(ws, same_limit=3, resume=True)
    s1 = t2.ingest(_make_img("PAGE_1"))
    s2 = t2.ingest(_make_img("PAGE_2"))
    assert s1["status"] == "skipped_existing" and s1["done"] is False
    assert s2["status"] == "skipped_existing" and s2["done"] is False

    # Then encounters new PAGE_3 -> saves as page_0003.png
    s3 = t2.ingest(_make_img("PAGE_3"))
    assert s3["status"] == "saved"
    assert s3["page_name"] == "page_0003.png"
    assert s3["total_pages"] == 3

    meta = ws.load_metadata()
    meta.capture_complete = True
    meta.capture_start_verified = True
    ws.save_metadata(meta)
    assert ws.status_summary()["capture_state"] == "complete"


def test_translated_autopilot_auto_builds_original_and_supports_live_preview(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    def _fake_capture(workspace: BookWorkspace, asin: str, **kwargs):
        workspace.ensure_dirs()
        (workspace.pages_dir / "page_0001.png").write_bytes(_make_img("P1"))
        (workspace.pages_dir / "page_0002.png").write_bytes(_make_img("P2"))
        save_cover_image(workspace, _make_img("COVER"))
        meta = workspace.load_metadata()
        meta.title = "カエルの楽園"
        meta.author = "百田尚樹"
        meta.capture_complete = True
        meta.capture_start_verified = True
        workspace.save_metadata(meta)
        return {"stopped": False, "reached_end": True, "start_verified": True, "saved_pages": 2, "total_pages": 2}

    def _fake_ocr(workspace: BookWorkspace, settings, **kwargs):
        from kindle_export.ocr_pipeline import merge_pages_into_document

        for idx, text in enumerate(["第一章の本文。", "二ページ目の本文。"], start=1):
            p = workspace.pages_dir / f"page_{idx:04d}.png"
            atomic_write_json(
                workspace.ocr_cache_path(p),
                CachedPageOCR(
                    page_name=p.name,
                    detected_language="ja",
                    blocks=[
                        *(
                            [OCRBlock(type="heading", level=1, text="第一章")]
                            if idx == 1
                            else []
                        ),
                        OCRBlock(type="paragraph", text=text),
                    ],
                ).model_dump(),
            )
        return merge_pages_into_document(workspace)

    def _fake_translate(workspace: BookWorkspace, settings, target_lang: str, *, translation_id: str, **kwargs):
        tr = TranslatedDocument(
            book_id=workspace.book_id,
            source_language="ja",
            target_language=target_lang,
            translated_title="Thiên đường của loài ếch",
            source_book_title=workspace.load_metadata().title,
            translation_id=translation_id,
            source_fingerprint=document_fingerprint(
                MergedDocument.model_validate_json(
                    workspace.merged_path.read_text(encoding="utf-8")
                ).blocks
            ),
            blocks=[
                DocumentBlock(id="b00001", type="heading", level=1, text="Chương 1"),
                DocumentBlock(id="b00002", type="paragraph", text="Nội dung trang 1 và 2."),
            ],
        )
        atomic_write_json(workspace.translation_run_document_path(translation_id), tr.model_dump())
        return tr

    monkeypatch.setattr(srv, "run_web_autopilot_capture", _fake_capture)
    monkeypatch.setattr(srv, "run_ocr_pipeline", _fake_ocr)
    monkeypatch.setattr(srv, "run_translation_pipeline", _fake_translate)

    client = TestClient(app)

    # Test capture_only=True first (works without AI)
    r_cap = client.post(
        "/api/autopilot/run",
        json={
            "kindle_input": "B0873ZP491",
            "capture_only": True,
        },
    )
    assert r_cap.status_code == 200
    jid_cap = r_cap.json()["job"]["job_id"]
    for _ in range(50):
        st = client.get(f"/api/jobs/{jid_cap}").json()["status"]
        if st in ("completed", "failed", "stopped"):
            break
        time.sleep(0.03)
    assert client.get(f"/api/jobs/{jid_cap}").json()["status"] == "completed"

    # Now simulate partial OCR cache BEFORE merged.json exists -> test Live Preview!
    ws = BookWorkspace(books_tmp / "asin-b0873zp491")
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0001.png"),
        CachedPageOCR(
            page_name="page_0001.png",
            detected_language="ja",
            blocks=[OCRBlock(type="paragraph", text="Đọc thử khi đang chạy dở trang 1。")],
        ).model_dump(),
    )
    prev_live = client.get("/api/books/asin-b0873zp491/preview?mode=original")
    assert prev_live.status_code == 200
    prev_json = prev_live.json()
    assert prev_json["is_partial_preview"] is True
    assert prev_json["processed_pages"] == 1
    assert "Đọc thử khi đang chạy dở trang 1" in prev_json["chapters"][0]["blocks"][0]["text"]

    # Now run translated mode -> must auto-produce BOTH original and vi EPUBs!
    r_tr = client.post(
        "/api/autopilot/run",
        json={
            "kindle_input": "B0873ZP491",
            "mode": "translated",
            "target_lang": "vi",
        },
    )
    assert r_tr.status_code == 200
    jid_tr = r_tr.json()["job"]["job_id"]
    for _ in range(50):
        st = client.get(f"/api/jobs/{jid_tr}").json()["status"]
        if st in ("completed", "failed", "stopped"):
            break
        time.sleep(0.03)
    translated_job = client.get(f"/api/jobs/{jid_tr}").json()
    assert translated_job["status"] == "completed", translated_job

    book_detail = client.get("/api/books/asin-b0873zp491").json()
    assert book_detail["editions"]["original"]["ready"] is True
    assert book_detail["editions"]["vi"]["ready"] is True
    assert book_detail["editions"]["en"]["ready"] is False
    assert book_detail["editions"]["ja"]["ready"] is False
    assert book_detail["source_lang"] == "ja"

    prev_vi = client.get("/api/books/asin-b0873zp491/preview?mode=vi").json()
    assert prev_vi["active_mode"] == "vi"
    assert prev_vi["title"] == "Thiên đường của loài ếch"
    assert prev_vi["chapters"][0]["title"] == "Chương 1"


def test_existing_translation_can_add_title_without_rerunning_book_translation(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    workspace = BookWorkspace(books_tmp / "book-title-only")
    workspace.ensure_dirs()
    meta = workspace.load_metadata()
    meta.title = "「勉強が得意な子」をつくるお母さんの戦略"
    workspace.save_metadata(meta)
    old_translation = TranslatedDocument(
        book_id=workspace.book_id,
        source_language="ja",
        target_language="vi",
        provider="openai",
        model="test-model",
        translation_id="old-version",
        blocks=[DocumentBlock(id="b1", type="paragraph", text="Nội dung đã dịch.")],
    )
    atomic_write_json(workspace.translated_doc_path("vi"), old_translation.model_dump())

    calls = []

    def _fake_translate_title(**kwargs):
        calls.append(kwargs["book_title"])
        return "Chiến lược của người mẹ tạo nên những đứa trẻ giỏi học"

    def _fake_publish(ws, translated):
        atomic_write_json(ws.translated_doc_path("vi"), translated.model_dump())
        return "translated-title.epub"

    monkeypatch.setattr(srv, "load_settings", lambda: object())
    monkeypatch.setattr(srv, "build_ai_adapter", lambda *_: (object(), "openai"))
    monkeypatch.setattr(srv, "translate_book_title", _fake_translate_title)
    monkeypatch.setattr(srv, "_publish_translation_version", _fake_publish)

    client = TestClient(srv.app)
    started = client.post(
        f"/api/books/{workspace.book_id}/translations/vi/translate-title"
    )
    assert started.status_code == 200
    job_id = started.json()["job"]["job_id"]
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.02)
    assert job["status"] == "completed", job
    assert job["result"]["output_epub"] == "translated-title.epub"
    saved = TranslatedDocument.model_validate_json(
        workspace.translated_doc_path("vi").read_text(encoding="utf-8")
    )
    assert saved.translated_title == "Chiến lược của người mẹ tạo nên những đứa trẻ giỏi học"
    assert saved.source_book_title == meta.title
    assert saved.translation_id != "old-version"
    assert calls == [meta.title]

    second = client.post(
        f"/api/books/{workspace.book_id}/translations/vi/translate-title"
    )
    assert second.status_code == 200
    assert second.json()["already_translated"] is True
    assert calls == [meta.title]


def test_md5_ocr_cache_reuse_on_recapture(tmp_path: Path, monkeypatch) -> None:
    from kindle_export.config import AppSettings
    from kindle_export.ocr_pipeline import run_ocr_pipeline

    ws = BookWorkspace(tmp_path / "asin-recap0001")
    ws.ensure_dirs()
    img_a = _make_img("CHAPTER_1_COVER")
    img_b = _make_img("CHAPTER_1_BODY")
    (ws.pages_dir / "page_0001.png").write_bytes(img_b)

    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0001.png"),
        CachedPageOCR(
            page_name="page_0001.png",
            detected_language="ja",
            blocks=[OCRBlock(type="paragraph", text="本文キャッシュ済み。")],
        ).model_dump(),
    )

    # Simulate reset_for_full_recapture where img_b shifts from page_0001 -> page_0002
    ws.reset_for_full_recapture()
    assert list(ws.pages_dir.glob("*.png")) == []
    assert list((ws.cache_dir / "ocr_md5").glob("*.json"))

    (ws.pages_dir / "page_0001.png").write_bytes(img_a)
    (ws.pages_dir / "page_0002.png").write_bytes(img_b)
    atomic_write_json(
        ws.ocr_cache_path(ws.pages_dir / "page_0001.png"),
        CachedPageOCR(
            page_name="page_0001.png",
            is_cover=True,
            detected_language="ja",
            blocks=[],
        ).model_dump(),
    )

    def _fail_if_called(*args, **kwargs):
        raise AssertionError("AI adapter should NOT be called when page_0002 matches ocr_md5!")

    monkeypatch.setattr("kindle_export.ocr_pipeline.build_ai_adapter", _fail_if_called)

    merged = run_ocr_pipeline(ws, AppSettings(), force=False)
    assert merged.total_pages == 2
    assert any("本文キャッシュ済み。" in b.text for b in merged.blocks)


def test_autopilot_ocr_failure_keeps_new_capture_and_can_resume(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    def _fake_capture(workspace: BookWorkspace, asin: str, **kwargs):
        workspace.ensure_dirs()
        (workspace.pages_dir / "old_page.png").write_bytes(_make_img("OLD"))
        workspace.backup_capture_state()
        workspace.reset_for_full_recapture()
        (workspace.pages_dir / "page_0001.png").write_bytes(_make_img("NEW"))
        meta = workspace.load_metadata()
        meta.source_type = "autopilot"
        meta.capture_complete = True
        meta.capture_start_verified = True
        workspace.save_metadata(meta)
        return {"stopped": False, "reached_end": True, "saved_pages": 1, "total_pages": 1}

    ocr_calls = []

    def _fake_ocr(workspace: BookWorkspace, settings, **kwargs):
        ocr_calls.append([page.name for page in workspace.list_pages()])
        if len(ocr_calls) == 1:
            raise RuntimeError("quota exhausted")
        return None

    def _fake_build(workspace: BookWorkspace, mode: str = "original", **kwargs):
        output = workspace.exports_dir / "resume-original.epub"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"epub")
        return output

    monkeypatch.setattr(srv, "run_web_autopilot_capture", _fake_capture)
    monkeypatch.setattr(srv, "run_ocr_pipeline", _fake_ocr)
    monkeypatch.setattr(srv, "validate_capture_files", lambda *args: {"status": "verified"})
    monkeypatch.setattr(srv, "build_epub_file", _fake_build)
    monkeypatch.setattr(srv, "load_settings", lambda: object())

    client = TestClient(app)
    capture = client.post(
        "/api/autopilot/run",
        json={"kindle_input": "B0873ZP491", "resume": True},
    )
    assert capture.status_code == 200
    capture_job_id = capture.json()["job"]["job_id"]
    for _ in range(100):
        capture_job = client.get(f"/api/jobs/{capture_job_id}").json()
        if capture_job["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.01)
    assert capture_job["status"] == "failed"

    ws = BookWorkspace(books_tmp / "asin-b0873zp491")
    assert [page.name for page in ws.list_pages()] == ["page_0001.png"]
    assert not (ws.cache_dir / "_capture_backup").exists()

    resume = client.post(
        "/api/books/asin-b0873zp491/resume-ocr",
        json={"provider": "chatgpt_sub", "mode": "original"},
    )
    assert resume.status_code == 200
    resume_job_id = resume.json()["job_id"]
    for _ in range(100):
        resume_job = client.get(f"/api/jobs/{resume_job_id}").json()
        if resume_job["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.01)
    assert resume_job["status"] == "completed", resume_job
    assert resume_job["result"]["output_epub"] == "resume-original.epub"
    assert ocr_calls == [["page_0001.png"], ["page_0001.png"]]
    assert [page.name for page in ws.list_pages()] == ["page_0001.png"]


def test_same_language_translation_guard(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    def _fake_capture(workspace: BookWorkspace, asin: str, **kwargs):
        workspace.ensure_dirs()
        (workspace.pages_dir / "page_0001.png").write_bytes(_make_img("JA_BOOK"))
        save_cover_image(workspace, _make_img("COVER"))
        meta = workspace.load_metadata()
        meta.title = "テスト書籍"
        meta.author = "著者"
        meta.capture_complete = True
        meta.capture_start_verified = True
        workspace.save_metadata(meta)
        return {"stopped": False, "reached_end": True, "start_verified": True, "saved_pages": 1, "total_pages": 1}

    def _fake_ocr(workspace: BookWorkspace, settings, **kwargs):
        from kindle_export.ocr_pipeline import merge_pages_into_document

        p = workspace.pages_dir / "page_0001.png"
        atomic_write_json(
            workspace.ocr_cache_path(p),
            CachedPageOCR(
                page_name=p.name,
                detected_language="ja",
                blocks=[OCRBlock(type="paragraph", text="日本語のテスト本文。")],
            ).model_dump(),
        )
        return merge_pages_into_document(workspace)

    translate_calls = []

    def _fail_translate(*args, **kwargs):
        translate_calls.append(True)
        raise AssertionError("Translation must be skipped when target_lang == source_lang")

    monkeypatch.setattr(srv, "run_web_autopilot_capture", _fake_capture)
    monkeypatch.setattr(srv, "run_ocr_pipeline", _fake_ocr)
    monkeypatch.setattr(srv, "run_translation_pipeline", _fail_translate)

    client = TestClient(app)
    r = client.post(
        "/api/autopilot/run",
        json={
            "kindle_input": "B0873ZP499",
            "mode": "translated",
            "target_lang": "ja",
        },
    )
    assert r.status_code == 200
    jid = r.json()["job"]["job_id"]
    final_job = None
    for _ in range(50):
        final_job = client.get(f"/api/jobs/{jid}").json()
        if final_job["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.03)

    assert final_job is not None
    assert final_job["status"] == "completed", final_job
    assert "không cần dịch lại" in final_job["message"]
    assert "_original" in final_job["output_epub"]
    assert translate_calls == []
    book_detail = client.get("/api/books/asin-b0873zp499").json()
    assert book_detail["editions"]["original"]["ready"] is True
    assert book_detail["editions"]["ja"]["ready"] is False


def test_clear_pages_and_cache_preserves_ocr_md5_and_pub_meta(tmp_path: Path) -> None:
    ws = BookWorkspace(tmp_path / "asin-preserve")
    ws.ensure_dirs()
    p1 = ws.pages_dir / "page_0001.png"
    p1.write_bytes(_make_img("PRESERVE_ME"))
    atomic_write_json(
        ws.ocr_cache_path(p1),
        CachedPageOCR(
            page_name="page_0001.png",
            detected_language="ja",
            blocks=[OCRBlock(type="paragraph", text="保持テキスト。")],
        ).model_dump(),
    )
    atomic_write_json(ws.cache_dir / "publisher_meta.json", {"title": "テスト", "lang": "ja"})

    ws.clear_pages_and_cache()
    assert ws.list_pages() == []
    assert (ws.cache_dir / "publisher_meta.json").is_file()
    assert len(list((ws.cache_dir / "ocr_md5").glob("*.json"))) == 1


def test_backup_and_restore_pages_if_recapture_gets_fewer_pages(tmp_path: Path) -> None:
    ws = BookWorkspace(tmp_path / "asin-backup")
    ws.ensure_dirs()
    for i in range(1, 6):
        (ws.pages_dir / f"page_{i:04d}.png").write_bytes(_make_img(f"OLD_{i}"))

    ws.backup_existing_pages()
    ws.clear_pages_and_cache()
    # Simulated failed recapture only got 2 pages
    for i in range(1, 3):
        (ws.pages_dir / f"page_{i:04d}.png").write_bytes(_make_img(f"NEW_{i}"))

    restored = ws.restore_pages_backup_if_better()
    assert restored is True
    assert len(ws.list_pages()) == 5
    assert not (ws.cache_dir / "_pages_backup").exists()

    # Now simulate full recapture getting 8 pages -> backup discarded, 8 pages kept
    ws.backup_existing_pages()
    ws.clear_pages_and_cache()
    for i in range(1, 9):
        (ws.pages_dir / f"page_{i:04d}.png").write_bytes(_make_img(f"FULL_{i}"))

    restored2 = ws.restore_pages_backup_if_better()
    assert restored2 is False
    assert len(ws.list_pages()) == 8
    assert not (ws.cache_dir / "_pages_backup").exists()


def test_safe_pacing_and_micro_breaks() -> None:
    import random
    from kindle_export.autopilot_web import compute_page_turn_pause_ms

    rng = random.Random(42)
    for _ in range(40):
        ms, is_break, nxt = compute_page_turn_pause_ms("safe", 5, 30, rng=rng)
        assert not is_break
        assert 1900 <= ms <= 4800
        assert nxt == 30

    ms_b, is_b, nxt_b = compute_page_turn_pause_ms("safe", 30, 30, rng=rng)
    assert is_b is True
    assert 8000 <= ms_b <= 15000
    assert 25 <= nxt_b <= 40

    for _ in range(20):
        ms_f, is_bf, _ = compute_page_turn_pause_ms("fast", 50, 30, rng=rng)
        assert is_bf is False
        assert 700 <= ms_f <= 1200


def test_daily_capture_activity_deduplicates_same_asin(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.autopilot_web as aw

    act_path = tmp_path / "capture_activity.json"
    monkeypatch.setattr(aw, "CAPTURE_ACTIVITY_PATH", act_path)

    st0 = aw.get_today_capture_stats()
    assert st0["count"] == 0

    st1 = aw.record_book_capture_today("b0873zp491")
    st2 = aw.record_book_capture_today("B0873ZP491")
    assert st1["count"] == 1
    assert st2["count"] == 1
    assert st2["asins"] == ["B0873ZP491"]

    aw.record_book_capture_today("B005ERYEGU")
    client = TestClient(app)
    res = client.get("/api/amazon/status")
    assert res.status_code == 200
    assert res.json()["today_captured_books"]["count"] == 2


def test_background_ocr_streamer_processes_during_capture(tmp_path: Path, monkeypatch) -> None:
    from kindle_export.config import AppSettings
    from kindle_export.models import PageOCRPayload
    from kindle_export.ocr_pipeline import BackgroundPageOCRStreamer, run_ocr_pipeline

    ws = BookWorkspace(tmp_path / "asin-stream")
    ws.ensure_dirs()
    p1 = ws.pages_dir / "page_0001.png"
    p2 = ws.pages_dir / "page_0002.png"
    p1.write_bytes(_make_img("STREAM_1"))
    p2.write_bytes(_make_img("STREAM_2"))

    ocr_calls: list[str] = []

    class _FakeAdapter:
        def ocr_page(self, image_path: Path, prompt: str, model: str = ""):
            ocr_calls.append(image_path.name)
            return (
                PageOCRPayload(
                    is_cover=False,
                    detected_language="ja",
                    blocks=[OCRBlock(type="paragraph", text=f"Text from {image_path.name}。")],
                ),
                100,
                25,
            )

    monkeypatch.setattr(
        "kindle_export.ocr_pipeline.build_ai_adapter",
        lambda settings, provider_override=None: (_FakeAdapter(), "gemini_sub"),
    )

    streamer = BackgroundPageOCRStreamer(ws, AppSettings())
    streamer.enqueue(p1)
    streamer.enqueue(p2)
    # Give worker thread a brief window (simulating capture pauses between page turns)
    for _ in range(100):
        if streamer.done_count >= 2:
            break
        time.sleep(0.01)
    stats = streamer.drain_and_join_current(timeout=5.0)
    assert stats["done"] == 2
    assert stats["input_tokens"] == 200
    assert stats["output_tokens"] == 50
    assert len(ocr_calls) == 2

    # Post-capture run_ocr_pipeline must see both pages cached and make ZERO extra AI calls
    merged = run_ocr_pipeline(ws, AppSettings())
    assert merged.total_pages == 2
    assert len(ocr_calls) == 2


def test_ui_language_chips_and_floating_job_status_bar() -> None:
    import subprocess

    html = Path("kindle_export/static/index.html").read_text(encoding="utf-8")
    assert 'id="floatingJobBar"' in html
    assert 'id="sidebarJobStatus"' not in html

    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");

function sliceBetween(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error("Missing marker: " + startMarker + " .. " + endMarker);
  return src.slice(s, e);
}

const langConstants = sliceBetween("const LANG_META =", "const SOURCE_VERSION_DATE_FORMATTER");
const langHelpers = sliceBetween("function getLocalBookByAsin(", "function getFilteredShelfBooks(");
const sidebarHelpers = sliceBetween("function renderSidebar()", "async function selectBook(");
const floatingHelpers = sliceBetween("let activeFloatingJobBookId = null;", "function renderJobBanner(");

const elements = {};
for (const id of [
  "bookList", "navNewBookBtn", "floatingJobBar", "floatingJobTitle",
  "floatingJobJumpBtn", "floatingJobMessage", "floatingJobMoreBadge",
  "floatingJobCounter", "floatingJobProgressBar", "floatingJobStopBtn"
]) {
  elements[id] = {
    hidden: false,
    disabled: false,
    textContent: "",
    title: "",
    className: "",
    innerHTML: "",
    style: {},
    classList: {
      set: new Set(),
      add(c) { this.set.add(c); },
      remove(c) { this.set.delete(c); },
      toggle(c, v) { if (v) this.set.add(c); else this.set.delete(c); }
    },
    querySelectorAll: () => []
  };
}

const bodyClasses = new Set();
const ctx = {
  $: (id) => elements[id],
  document: {
    body: {
      classList: {
        add(c) { bodyClasses.add(c); },
        remove(c) { bodyClasses.delete(c); }
      }
    }
  },
  escapeHtml: (s) => String(s || ""),
  books: [],
  amazonStatus: { library: { books: [] }, library_job: null },
  batchQueueState: null,
  currentView: "detail",
  currentBookId: "book-ja",
  currentBookDetail: null
};

vm.runInNewContext(
  [
    langConstants,
    langHelpers,
    sidebarHelpers,
    floatingHelpers,
    "this._infer = inferBookSourceLang;",
    "this._chips = renderBookLanguageChipsHtml;",
    "this._shelfStatus = getShelfBookStatus;",
    "this._renderSidebar = renderSidebar;",
    "this._renderFloating = renderFloatingJobBar;"
  ].join("\\n"),
  ctx
);

// 1. Inferred language for undownloaded shelf books
if (ctx._infer({ title: "Gakumon no susume (Japanese Edition)", author: "Yukichi Fukuzawa" }) !== "ja") {
  throw new Error("Expected Japanese Edition title to infer ja");
}
if (ctx._infer({ title: "Outbound Sales, No Fluff", author: "Rex Biberston" }) !== "en") {
  throw new Error("Expected English title to infer en");
}

// 2. Sidebar renders JA VI EN chips (distinct original vs translated vs running) instead of N tệp EPUB
ctx.books = [
  {
    book_id: "book-ja",
    title: "また、同じ夢を見ていた",
    page_count: 190,
    capture_state: "complete",
    source_lang: "ja",
    editions: {
      original: { ready: true },
      vi: { ready: false },
      en: { ready: false },
      ja: { ready: false }
    },
    exports: [{ filename: "a.epub" }, { filename: "b.epub" }, { filename: "c.epub" }],
    latest_job: {
      job_id: "j1",
      book_id: "book-ja",
      job_type: "translation",
      status: "running",
      phase: "translating",
      message: "Đã dịch 1/164 cụm đoạn sang Tiếng Việt",
      done: 1,
      total: 164,
      request: { target_lang: "vi" }
    }
  },
  {
    book_id: "book-en",
    title: "Outbound Sales",
    page_count: 59,
    capture_state: "complete",
    source_lang: "en",
    editions: {
      original: { ready: true },
      vi: { ready: true },
      en: { ready: false },
      ja: { ready: false }
    },
    exports: [{ filename: "orig.epub" }, { filename: "vi.epub" }],
    latest_job: null
  }
];

ctx._renderSidebar();
const sidebarHtml = elements.bookList.innerHTML;
if (sidebarHtml.includes("tệp EPUB")) {
  throw new Error("Sidebar should not display 'tệp EPUB'");
}
if (!sidebarHtml.includes("lang-chip is-original") || !sidebarHtml.includes("lang-chip is-running") || !sidebarHtml.includes("lang-chip is-translated")) {
  throw new Error("Sidebar missing expected language chip states: " + sidebarHtml);
}

// 3. Undownloaded shelf book gets inferred original pill + Chưa tải
const undownloaded = { asin: "B086YT8NR6", title: "ナミヤ雑貨店の奇蹟 (Japanese Edition)", author: "東野圭吾" };
const shelfChips = ctx._chips(null, { libBook: undownloaded });
if (!shelfChips.includes("lang-chip is-inferred")) {
  throw new Error("Undownloaded shelf book should mark inferred JA chip: " + shelfChips);
}
const shelfSt = ctx._shelfStatus(undownloaded);
if (!shelfSt.badges.some((b) => b.text === "Chưa tải")) {
  throw new Error("Undownloaded shelf book should keep 'Chưa tải' badge");
}

// 4. Floating job bar shows progress globally even when on Home view,
// and never lets a stale currentBookDetail overwrite fresher /api/books data
ctx.currentView = "new";
ctx.currentBookId = null;
ctx.currentBookDetail = {
  book_id: "book-ja",
  title: "また、同じ夢を見ていた",
  latest_job: {
    job_id: "j1",
    book_id: "book-ja",
    status: "running",
    message: "Đang lập bảng thuật ngữ (80 tên/thuật ngữ)...",
    done: 0,
    total: 0,
    updated_at: "2026-12-03T12:00:00Z"
  }
};
ctx._renderFloating();
if (elements.floatingJobBar.hidden !== false || !bodyClasses.has("has-floating-job")) {
  throw new Error("Floating job bar should be visible when a job is running");
}
if (elements.floatingJobCounter.textContent !== "1/164 (1%)") {
  throw new Error("Unexpected floating counter: " + elements.floatingJobCounter.textContent);
}
if (!elements.floatingJobMessage.textContent.includes("1/164")) {
  throw new Error("Unexpected floating message: " + elements.floatingJobMessage.textContent);
}

// 5. Floating job bar hides when no jobs are running
ctx.books[0].latest_job.status = "completed";
ctx.currentBookDetail = null;
ctx._renderFloating();
if (elements.floatingJobBar.hidden !== true || bodyClasses.has("has-floating-job")) {
  throw new Error("Floating job bar should hide when no job is running");
}
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr or res.stdout


def test_original_ocr_model_and_translation_history_preview(tmp_path: Path, monkeypatch) -> None:
    import json
    import os

    import kindle_export.config as cfg
    import kindle_export.server as srv
    from kindle_export.epub_builder import build_epub_file
    from kindle_export.ocr_pipeline import merge_pages_into_document

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    ws = BookWorkspace(books_tmp / "asin-hist0001")
    ws.ensure_dirs()
    save_cover_image(ws, _make_img("COVER"))
    meta = ws.load_metadata()
    meta.title = "テスト書籍"
    meta.author = "著者"
    meta.capture_complete = True
    meta.capture_start_verified = True
    ws.save_metadata(meta)

    p1 = ws.pages_dir / "page_0001.png"
    p2 = ws.pages_dir / "page_0002.png"
    p1.write_bytes(_make_img("P1"))
    p2.write_bytes(_make_img("P2"))
    atomic_write_json(
        ws.ocr_cache_path(p1),
        CachedPageOCR(
            page_name=p1.name,
            detected_language="ja",
            provider="gemini_sub",
            model="gemini-4-hydrogen-low",
            blocks=[OCRBlock(type="heading", level=1, text="第一章"), OCRBlock(type="paragraph", text="本文1。")],
        ).model_dump(),
    )
    atomic_write_json(
        ws.ocr_cache_path(p2),
        CachedPageOCR(
            page_name=p2.name,
            detected_language="ja",
            provider="gemini_sub",
            model="gemini-4-hydrogen-low",
            blocks=[OCRBlock(type="paragraph", text="本文2。")],
        ).model_dump(),
    )

    merged = merge_pages_into_document(ws)
    assert merged.ocr_provider == "gemini_sub"
    assert merged.ocr_model == "gemini-4-hydrogen-low"
    assert merged.ocr_models == ["gemini-4-hydrogen-low"]

    orig_epub = build_epub_file(workspace=ws, mode="original")
    manifest = json.loads(orig_epub.with_suffix(".json").read_text(encoding="utf-8"))
    assert manifest["ocr_model"] == "gemini-4-hydrogen-low"
    assert manifest["source_label"] == "OCR"

    source_info = ws.save_source_version(
        merged,
        "epub",
        f"Bản gốc EPUB · {orig_epub.name}",
        is_complete=True,
        artifact_filename=orig_epub.name,
        artifact_updated_at=orig_epub.stat().st_mtime,
    )
    src_fp = document_fingerprint(merged.blocks)

    doc_v1 = TranslatedDocument(
        book_id=ws.book_id,
        source_language="ja",
        target_language="vi",
        translated_title="Sách thử bản 1",
        source_book_title=meta.title,
        provider="gemini_sub",
        model="gemini-4-hydrogen-low",
        translation_id="trv1aaaa1111",
        translation_style="natural",
        resolved_translation_style="natural",
        translation_style_name="Tự nhiên",
        created_at="2026-12-03T07:00:00+00:00",
        source_fingerprint=src_fp,
        source_version_id=source_info["source_version_id"],
        source_format="epub",
        blocks=[
            DocumentBlock(id="b00001", type="heading", level=1, text="Chương 1"),
            DocumentBlock(id="b00002", type="paragraph", text="Nội dung bản dịch thứ nhất."),
        ],
    )
    atomic_write_json(ws.translation_run_document_path(doc_v1.translation_id), doc_v1.model_dump())
    file_v1 = srv._publish_translation_version(ws, doc_v1)

    doc_v2 = TranslatedDocument(
        book_id=ws.book_id,
        source_language="ja",
        target_language="vi",
        translated_title="Sách thử bản 2",
        source_book_title=meta.title,
        provider="chatgpt_sub",
        model="gpt-6-luna",
        translation_id="trv2bbbb2222",
        translation_style="auto",
        resolved_translation_style="guide",
        translation_style_name="Giáo trình / hướng dẫn",
        created_at="2026-12-03T08:00:00+00:00",
        source_fingerprint=src_fp,
        source_version_id=source_info["source_version_id"],
        source_format="epub",
        blocks=[
            DocumentBlock(id="b00001", type="heading", level=1, text="Chương 1"),
            DocumentBlock(id="b00002", type="paragraph", text="Nội dung bản dịch thứ hai."),
        ],
    )
    atomic_write_json(ws.translation_run_document_path(doc_v2.translation_id), doc_v2.model_dump())
    file_v2 = srv._publish_translation_version(ws, doc_v2)

    # Make v1's mtime artificially newer than v2's mtime to confirm status_summary
    # never drops history entries when is_current matches after an earlier file.
    now = time.time()
    os.utime(ws.exports_dir / file_v2, (now - 60, now - 60))
    os.utime(ws.exports_dir / file_v1, (now, now))

    summary = ws.status_summary()
    orig_edition = summary["editions"]["original"]
    assert orig_edition["ready"] is True
    assert orig_edition["model"] == "gemini-4-hydrogen-low"
    assert orig_edition["source_label"] == "OCR"
    assert orig_edition["updated_at"]

    vi_history = summary["editions"]["vi"]["history"]
    assert len(vi_history) == 2
    assert [entry["translation_id"] for entry in vi_history] == ["trv2bbbb2222", "trv1aaaa1111"]
    assert vi_history[0]["model"] == "gpt-6-luna"
    assert vi_history[0]["style_name"] == "Giáo trình / hướng dẫn"
    assert vi_history[1]["model"] == "gemini-4-hydrogen-low"
    assert vi_history[1]["style_name"] == "Tự nhiên"

    client = TestClient(app)
    p_v1 = client.get(f"/api/books/{ws.book_id}/preview?mode=vi&translation_id=trv1aaaa1111")
    assert p_v1.status_code == 200
    assert p_v1.json()["title"] == "Sách thử bản 1"
    assert p_v1.json()["active_translation_id"] == "trv1aaaa1111"
    assert p_v1.json()["active_translation_filename"] == file_v1
    chapter_text = " ".join(b.get("text", "") for b in p_v1.json()["chapters"][0]["blocks"])
    assert "Nội dung bản dịch thứ nhất" in chapter_text

    p_v2 = client.get(f"/api/books/{ws.book_id}/preview?mode=vi&translation_id=trv2bbbb2222")
    assert p_v2.status_code == 200
    assert p_v2.json()["title"] == "Sách thử bản 2"
    assert p_v2.json()["active_translation_id"] == "trv2bbbb2222"
    assert p_v2.json()["active_translation_filename"] == file_v2
    chapter_text_v2 = " ".join(b.get("text", "") for b in p_v2.json()["chapters"][0]["blocks"])
    assert "Nội dung bản dịch thứ hai" in chapter_text_v2

    p_missing = client.get(f"/api/books/{ws.book_id}/preview?mode=vi&translation_id=does-not-exist")
    assert p_missing.status_code == 404


def test_ui_editions_matrix_renders_subtables_and_collapses() -> None:
    import subprocess

    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");

function sliceBetween(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error("Missing marker: " + startMarker + " .. " + endMarker);
  return src.slice(s, e);
}

const iconConstants = sliceBetween("const APP_ICONS =", "function hydrateIconButtons(");
const langConstants = sliceBetween("const LANG_META =", "const SOURCE_VERSION_DATE_FORMATTER");
const dateFormatters = sliceBetween("const SOURCE_VERSION_DATE_FORMATTER =", "// Reader state");
const styleHelper = sliceBetween("function getStyleDisplayName(", "function populateStyleSelect(");
const matrixBlock = sliceBetween("const openEditionHistoryKeys =", "async function triggerProcessEdition(");

function makeButtonList(selector, html) {
  if (selector === "[data-history-collapse]") {
    const matches = [...html.matchAll(/data-history-collapse="([^"]+)"/g)];
    return matches.map((m) => ({
      dataset: { historyCollapse: m[1] },
      _listeners: {},
      addEventListener(ev, fn) { this._listeners[ev] = fn; },
      click() { this._listeners.click?.(); }
    }));
  }
  if (selector === ".ed-preview-btn") {
    const matches = [...html.matchAll(/<button[^>]*class="[^"]*ed-preview-btn[^"]*"[^>]*>/g)];
    return matches.map((m) => {
      const tag = m[0];
      const rmode = (tag.match(/data-rmode="([^"]*)"/) || [])[1] || "";
      const translationId = (tag.match(/data-translation-id="([^"]*)"/) || [])[1] || "";
      return {
        dataset: { rmode, translationId },
        _listeners: {},
        addEventListener(ev, fn) { this._listeners[ev] = fn; },
        click() { this._listeners.click?.(); }
      };
    });
  }
  return [];
}

const editionsEl = {
  innerHTML: "",
  scrollLeft: 0,
  querySelectorAll(sel) { return makeButtonList(sel, this.innerHTML); },
  querySelector() { return null; }
};

const openedReaders = [];
const ctx = {
  $: (id) => {
    if (id === "editionsMatrix") return editionsEl;
    if (id === "detailProviderSelect") return { value: "chatgpt_sub", disabled: false };
    return null;
  },
  document: {
    addEventListener() {},
    querySelectorAll: (sel) => makeButtonList(sel, editionsEl.innerHTML),
  },
  window: { addEventListener() {}, setTimeout() { return 1; }, clearTimeout() {} },
  requestAnimationFrame: () => {},
  escapeHtml: (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
  isProviderReady: () => true,
  settingsData: null,
  getAllStyles: () => [],
  translationStylesCatalog: [],
  translationPanelState: null,
  sourceVersionSelections: new Map(),
  openReader: (rmode, translationId) => openedReaders.push({ rmode, translationId }),
};

vm.runInNewContext(
  [iconConstants, langConstants, dateFormatters, styleHelper, matrixBlock, "this._render = renderEditionsMatrix;"].join("\\n"),
  ctx
);

const book = {
  book_id: "b1",
  title: "Book 1",
  source_lang: "ja",
  source_type: "autopilot",
  capture_state: "complete",
  page_count: 10,
  ocr_done_count: 10,
  exports: [],
  translation_runs: [],
  source_versions: [
    {
      source_version_id: "epub-1111",
      source_format: "epub",
      label: "Bản gốc EPUB · book_original-ja.epub",
      language: "ja",
      is_complete: true,
      is_current: true,
      artifact_filename: "book_original-ja.epub",
      artifact_updated_at: 1796284411,
    }
  ],
  editions: {
    original: {
      ready: true,
      filename: "book_original-ja.epub",
      size_kb: 500.1,
      source_label: "OCR",
      model: "gemini-4-hydrogen-low",
      updated_at: "2026-12-03T07:53:32Z",
    },
    vi: {
      ready: true,
      filename: "book_vi_tr1.epub",
      size_kb: 600.2,
      source_version_id: "epub-1111",
      history: [
        {
          translation_id: "tr1",
          filename: "book_vi_tr1.epub",
          model: "gpt-6-luna",
          style: "guide",
          style_name: "Giáo trình / hướng dẫn",
          source_version_label: "Bản gốc EPUB · book_original-ja.epub",
          updated_at: "2026-12-03T08:14:30Z",
          can_preview: true,
        }
      ],
    },
    en: { ready: false, filename: "", size_kb: 0 },
    ja: { ready: false, filename: "", size_kb: 0 },
  },
};

ctx._render(book, false);
const html = editionsEl.innerHTML;

// Both Bản gốc and Tiếng Việt sub-tables render automatically by default (even with 1 entry)
if (html.includes("undefined")) {
  throw new Error("Rendered editions matrix must not contain 'undefined': " + html);
}
if (!html.includes("Model OCR") || !html.includes("gemini-4-hydrogen-low")) {
  throw new Error("Original sub-table missing OCR model: " + html);
}
if (!html.includes("Nguồn dịch") || !html.includes("gpt-6-luna") || !html.includes("Giáo trình / hướng dẫn")) {
  throw new Error("Translated sub-table missing model/style: " + html);
}
if (html.includes("Lưu .EPUB")) {
  throw new Error("Main row should not duplicate Lưu .EPUB when sub-table is shown");
}

// Clicking preview in sub-table passes translationId
const previewBtns = makeButtonList(".ed-preview-btn", html);
if (previewBtns.length !== 2) {
  throw new Error("Expected 2 preview buttons (1 original + 1 vi), got " + previewBtns.length);
}
// Bind real listeners from document/editionsEl mocks and re-render:
const trackedButtons = [];
const trackedCollapseButtons = [];
editionsEl.querySelectorAll = (sel) => {
  const list = makeButtonList(sel, editionsEl.innerHTML);
  if (sel === "[data-history-collapse]") trackedCollapseButtons.push(...list);
  return list;
};
ctx.document.querySelectorAll = (sel) => {
  const list = makeButtonList(sel, editionsEl.innerHTML);
  if (sel === ".ed-preview-btn") trackedButtons.push(...list);
  return list;
};
ctx._render(book, false);
trackedButtons[1].click();
if (openedReaders.length !== 1 || openedReaders[0].rmode !== "vi" || openedReaders[0].translationId !== "tr1") {
  throw new Error("Preview click did not pass translationId: " + JSON.stringify(openedReaders));
}

// Collapsing translation-vi hides the sub-table, and clicking expand brings it back
const viCollapseBtn = trackedCollapseButtons.find((btn) => btn.dataset.historyCollapse === "translation-vi");
if (!viCollapseBtn) throw new Error("Missing translation-vi collapse button");
viCollapseBtn.click();
if (editionsEl.innerHTML.includes("Giáo trình / hướng dẫn")) {
  throw new Error("Sub-table should hide after clicking collapse toggle");
}
const viExpandBtn = trackedCollapseButtons.findLast((btn) => btn.dataset.historyCollapse === "translation-vi");
if (!viExpandBtn) throw new Error("Missing translation-vi expand button");
viExpandBtn.click();
if (!editionsEl.innerHTML.includes("Giáo trình / hướng dẫn")) {
  throw new Error("Sub-table should expand back after clicking expand toggle");
}
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr or res.stdout


def test_app_icon_buttons_and_global_tooltip() -> None:
    import re
    import subprocess

    html = Path("kindle_export/static/index.html").read_text(encoding="utf-8")
    assert 'id="appTooltip"' in html

    # Every [data-icon] button in index.html must define a non-empty data-tooltip and exist in APP_ICONS.
    icon_refs = re.findall(r'data-icon="([^"]+)"', html)
    assert len(icon_refs) >= 35
    for m in re.finditer(r'<[^>]+data-icon="([^"]+)"[^>]*>', html):
        tag = m.group(0)
        assert 'data-tooltip="' in tag, f"Missing data-tooltip on {tag}"

    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");

function sliceBetween(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error("Missing marker: " + startMarker + " .. " + endMarker);
  return src.slice(s, e);
}

const iconHelpers = sliceBetween("const APP_ICONS =", "function applyAppTheme(");
const tipEl = {
  id: "appTooltip",
  hidden: true,
  textContent: "",
  style: {},
  getBoundingClientRect: () => ({ width: 100, height: 26 }),
};
const btnEl = {
  dataset: { icon: "home", tooltip: "Home" },
  innerHTML: "",
  attrs: {},
  setAttribute(k, v) { this.attrs[k] = v; },
  getAttribute(k) { return this.attrs[k] || ""; },
  removeAttribute(k) { delete this.attrs[k]; },
  getBoundingClientRect: () => ({ left: 12, top: 20, right: 46, bottom: 54, width: 34, height: 34 }),
};
const ctx = {
  $: (id) => (id === "appTooltip" ? tipEl : null),
  document: {
    querySelectorAll: () => [btnEl],
    addEventListener() {},
  },
  window: { innerWidth: 1200, addEventListener() {} },
};
vm.runInNewContext(
  iconHelpers + "; this._APP_ICONS = APP_ICONS; this._hydrate = hydrateIconButtons; this._show = showGlobalTooltip; this._hide = hideGlobalTooltip;",
  ctx
);

const missingIcons = """ + repr(sorted(set(icon_refs))) + """.filter((name) => !ctx._APP_ICONS[name]);
if (missingIcons.length) {
  throw new Error("Missing APP_ICONS entries: " + missingIcons.join(", "));
}
ctx._hydrate(ctx.document);
if (!btnEl.innerHTML.includes("<svg") || btnEl.attrs["aria-label"] !== "Home") {
  throw new Error("hydrateIconButtons failed: " + JSON.stringify(btnEl));
}
ctx._show(btnEl);
if (tipEl.hidden !== false || tipEl.textContent !== "Home") {
  throw new Error("Tooltip should show Home: " + JSON.stringify(tipEl));
}
if (parseInt(tipEl.style.top, 10) < 54 || parseInt(tipEl.style.left, 10) < 8) {
  throw new Error("Tooltip should flip below top edge and clamp left: " + JSON.stringify(tipEl.style));
}
ctx._hide();
if (tipEl.hidden !== true) {
  throw new Error("Tooltip should hide");
}
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr or res.stdout


