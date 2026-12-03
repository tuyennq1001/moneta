from __future__ import annotations

import json
import threading
import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from kindle_export.autopilot_web import AmazonAuthExpiredError
from kindle_export.batch_queue import BatchQueueManager, classify_book_action
from kindle_export.jobs import JobManager
from kindle_export.models import (
    CachedPageOCR,
    DocumentBlock,
    MergedDocument,
    OCRBlock,
    TranslatedDocument,
)
from kindle_export.server import app
from kindle_export.storage import (
    BookWorkspace,
    atomic_write_json,
    document_fingerprint,
    save_cover_image,
)


def _sample_img(label: str) -> bytes:
    img = Image.new("RGB", (600, 800), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.text((50, 50), label, fill=(0, 0, 0))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for condition")


def test_classify_book_action_covers_all_local_states(tmp_path: Path) -> None:
    # 1. Brand-new book -> capture_and_process
    ws_new = BookWorkspace(tmp_path / "asin-b000000001")
    assert classify_book_action(ws_new, mode="original", target_lang="vi")[0] == "capture_and_process"

    # 2. Partial capture -> resume_capture
    ws_partial = BookWorkspace(tmp_path / "asin-b000000002")
    ws_partial.ensure_dirs()
    (ws_partial.pages_dir / "page_0001.png").write_bytes(_sample_img("p1"))
    meta_p = ws_partial.load_metadata()
    meta_p.source_type = "autopilot"
    meta_p.capture_complete = False
    ws_partial.save_metadata(meta_p)
    assert classify_book_action(ws_partial, mode="translated", target_lang="vi")[0] == "resume_capture"

    # 3. Complete capture with merged doc -> translate_only in translated mode
    ws_orig = BookWorkspace(tmp_path / "asin-b000000003")
    ws_orig.ensure_dirs()
    (ws_orig.pages_dir / "page_0001.png").write_bytes(_sample_img("p1"))
    meta_o = ws_orig.load_metadata()
    meta_o.source_type = "autopilot"
    meta_o.capture_complete = True
    meta_o.capture_start_verified = True
    ws_orig.save_metadata(meta_o)
    merged = MergedDocument(
        book_id=ws_orig.book_id,
        detected_language="ja",
        total_pages=1,
        blocks=[DocumentBlock(id="b1", type="paragraph", text="本文。")],
    )
    atomic_write_json(ws_orig.merged_path, merged.model_dump())
    assert classify_book_action(ws_orig, mode="translated", target_lang="vi")[0] == "translate_only"

    # 4. Already has translated doc + epub -> already_done
    tr = TranslatedDocument(
        book_id=ws_orig.book_id,
        source_language="ja",
        target_language="vi",
        translated_title="Bản dịch",
        source_book_title=meta_o.title,
        translation_id="tr1",
        source_fingerprint=document_fingerprint(merged.blocks),
        blocks=[DocumentBlock(id="b1", type="paragraph", text="Nội dung đã dịch.")],
    )
    atomic_write_json(ws_orig.translated_doc_path("vi"), tr.model_dump())
    epub_path = ws_orig.exports_dir / "book_vi_tr1.epub"
    epub_path.write_bytes(b"epub")
    atomic_write_json(
        epub_path.with_suffix(".json"),
        {
            "mode": "translated",
            "language": "vi",
            "source_fingerprint": tr.source_fingerprint,
            "edition_fingerprint": document_fingerprint(tr.blocks),
            "cover_fingerprint": "",
        },
    )
    assert classify_book_action(ws_orig, mode="translated", target_lang="vi")[0] == "already_done"


def test_two_stage_pipeline_runs_capture_concurrently_with_processing(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    books_dir.mkdir()
    queue_path = tmp_path / "batch_queue.json"

    book1_processing_started = threading.Event()
    book2_capture_started = threading.Event()
    allow_book1_process_finish = threading.Event()

    def _capture(item, stop_event):
        if item["asin"] == "B000000002":
            book2_capture_started.set()
        return {"stopped": False, "reached_end": True, "total_pages": 2}

    def _process(item, stop_event):
        if item["asin"] == "B000000001":
            book1_processing_started.set()
            assert book2_capture_started.wait(3.0), (
                "Stage 1 must start capturing Book 2 while Stage 2 is processing Book 1"
            )
            allow_book1_process_finish.set()
        else:
            assert allow_book1_process_finish.wait(3.0)
        return {"output_epub": f"{item['asin']}.epub", "message": f"Done {item['asin']}"}

    mgr = BatchQueueManager(
        queue_path=queue_path,
        books_dir=books_dir,
        capture_runner=_capture,
        process_runner=_process,
        today_stats_fn=lambda: {"date": "2026-12-03", "count": 0, "asins": []},
        cooldown_ranges={"safe": (0.01, 0.01), "balanced": (0.01, 0.01), "fast": (0.01, 0.01)},
    )
    mgr.enqueue(
        [
            {"asin": "B000000001", "title": "Book 1"},
            {"asin": "B000000002", "title": "Book 2"},
        ],
        {"mode": "original", "speed_profile": "safe"},
    )

    _wait_until(lambda: mgr.get_state()["status"] == "idle" and mgr.get_state()["counts"]["completed"] == 2)
    assert book1_processing_started.is_set()
    assert book2_capture_started.is_set()


def test_safe_mode_daily_quota_pauses_persists_across_restart_and_resumes_next_day(
    tmp_path: Path,
) -> None:
    books_dir = tmp_path / "books"
    books_dir.mkdir()
    queue_path = tmp_path / "batch_queue.json"

    day_state = {"date": "2026-12-03", "asins": []}
    captured_order: list[str] = []

    def _capture(item, stop_event):
        asin = item["asin"]
        captured_order.append(asin)
        if asin not in day_state["asins"]:
            day_state["asins"].append(asin)
        return {"stopped": False, "reached_end": True, "total_pages": 1}

    def _process(item, stop_event):
        return {"output_epub": f"{item['asin']}.epub", "message": f"Done {item['asin']}"}

    mgr1 = BatchQueueManager(
        queue_path=queue_path,
        books_dir=books_dir,
        capture_runner=_capture,
        process_runner=_process,
        today_stats_fn=lambda: {
            "date": day_state["date"],
            "count": len(day_state["asins"]),
            "asins": list(day_state["asins"]),
        },
        cooldown_ranges={"safe": (0.0, 0.0)},
    )
    mgr1.enqueue(
        [{"asin": f"B00000000{i}", "title": f"Book {i}"} for i in range(1, 6)],
        {"mode": "original", "speed_profile": "safe"},
    )

    _wait_until(lambda: mgr1.get_state()["status"] == "paused_quota")
    st1 = mgr1.get_state()
    assert st1["counts"]["completed"] == 3
    assert st1["counts"]["paused"] == 2
    assert st1["quota_ready_to_resume"] is False
    assert captured_order == ["B000000001", "B000000002", "B000000003"]
    assert queue_path.is_file()

    # Simulate app restart on the next day -> must load paused state without auto-starting
    day_state["date"] = "2026-12-04"
    day_state["asins"] = []

    mgr2 = BatchQueueManager(
        queue_path=queue_path,
        books_dir=books_dir,
        capture_runner=_capture,
        process_runner=_process,
        today_stats_fn=lambda: {
            "date": day_state["date"],
            "count": len(day_state["asins"]),
            "asins": list(day_state["asins"]),
        },
        cooldown_ranges={"safe": (0.0, 0.0)},
    )
    st2 = mgr2.get_state()
    assert st2["status"] == "paused_quota"
    assert st2["quota_ready_to_resume"] is True
    assert len(captured_order) == 3  # Did NOT auto-launch Chrome on restart

    mgr2.resume()
    _wait_until(lambda: mgr2.get_state()["status"] == "idle")
    st_final = mgr2.get_state()
    assert st_final["counts"]["completed"] == 5
    assert captured_order == [f"B00000000{i}" for i in range(1, 6)]


def test_balanced_mode_does_not_pause_at_three_books_per_day(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    books_dir.mkdir()
    queue_path = tmp_path / "batch_queue.json"
    asins_today = ["B100000001", "B100000002", "B100000003"]

    mgr = BatchQueueManager(
        queue_path=queue_path,
        books_dir=books_dir,
        capture_runner=lambda item, _ev: {"stopped": False, "reached_end": True, "total_pages": 1},
        process_runner=lambda item, _ev: {"output_epub": f"{item['asin']}.epub", "message": "ok"},
        today_stats_fn=lambda: {"date": "2026-12-03", "count": 3, "asins": list(asins_today)},
        cooldown_ranges={"balanced": (0.0, 0.0)},
    )
    mgr.enqueue(
        [{"asin": "B000000009", "title": "Book 9"}],
        {"mode": "original", "speed_profile": "balanced"},
    )
    _wait_until(lambda: mgr.get_state()["status"] == "idle")
    assert mgr.get_state()["counts"]["completed"] == 1


def test_translate_only_skips_capture_and_ignores_daily_capture_quota(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    ws = BookWorkspace(books_dir / "asin-b0873zp491")
    ws.ensure_dirs()
    (ws.pages_dir / "page_0001.png").write_bytes(_sample_img("P1"))
    meta = ws.load_metadata()
    meta.source_type = "autopilot"
    meta.capture_complete = True
    meta.capture_start_verified = True
    ws.save_metadata(meta)
    atomic_write_json(
        ws.merged_path,
        MergedDocument(
            book_id=ws.book_id,
            detected_language="ja",
            total_pages=1,
            blocks=[DocumentBlock(id="b1", type="paragraph", text="本文。")],
        ).model_dump(),
    )

    capture_calls: list[str] = []
    process_actions: list[str] = []

    mgr = BatchQueueManager(
        queue_path=tmp_path / "batch_queue.json",
        books_dir=books_dir,
        capture_runner=lambda item, _ev: capture_calls.append(item["asin"]) or {},
        process_runner=lambda item, _ev: (
            process_actions.append(item["action"])
            or {"output_epub": "translated.epub", "message": "Translated"}
        ),
        # Quota already 3/3 today, yet translate_only still runs in safe mode!
        today_stats_fn=lambda: {
            "date": "2026-12-03",
            "count": 3,
            "asins": ["B1", "B2", "B3"],
        },
    )
    mgr.enqueue(
        [{"asin": "B0873ZP491", "title": "Already Captured"}],
        {"mode": "translated", "target_lang": "vi", "speed_profile": "safe"},
    )
    _wait_until(lambda: mgr.get_state()["status"] == "idle")
    assert capture_calls == []
    assert process_actions == ["translate_only"]
    assert mgr.get_state()["counts"]["completed"] == 1


def test_error_isolation_vs_auth_expiry_pause(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    books_dir.mkdir()

    # 1. Per-book error does not stop subsequent books
    mgr_err = BatchQueueManager(
        queue_path=tmp_path / "q1.json",
        books_dir=books_dir,
        capture_runner=lambda item, _ev: (
            (_ for _ in ()).throw(RuntimeError("book error"))
            if item["asin"] == "B000000001"
            else {"stopped": False, "reached_end": True, "total_pages": 1}
        ),
        process_runner=lambda item, _ev: {"output_epub": f"{item['asin']}.epub", "message": "ok"},
        today_stats_fn=lambda: {"date": "2026-12-03", "count": 0, "asins": []},
        cooldown_ranges={"safe": (0.0, 0.0)},
    )
    mgr_err.enqueue(
        [{"asin": "B000000001"}, {"asin": "B000000002"}],
        {"mode": "original", "speed_profile": "safe"},
    )
    _wait_until(lambda: mgr_err.get_state()["status"] == "idle")
    st_err = mgr_err.get_state()
    assert st_err["counts"]["failed"] == 1
    assert st_err["counts"]["completed"] == 1

    # 2. AmazonAuthExpiredError pauses entire queue and blocks remaining captures
    attempted: list[str] = []

    def _auth_fail(item, _ev):
        attempted.append(item["asin"])
        raise AmazonAuthExpiredError("Phiên đăng nhập Amazon đã hết hạn.")

    mgr_auth = BatchQueueManager(
        queue_path=tmp_path / "q2.json",
        books_dir=books_dir,
        capture_runner=_auth_fail,
        process_runner=lambda item, _ev: {"output_epub": "ok.epub", "message": "ok"},
        today_stats_fn=lambda: {"date": "2026-12-03", "count": 0, "asins": []},
        cooldown_ranges={"safe": (0.0, 0.0)},
    )
    mgr_auth.enqueue(
        [{"asin": "B000000003"}, {"asin": "B000000004"}],
        {"mode": "original", "speed_profile": "safe"},
    )
    _wait_until(lambda: mgr_auth.get_state()["status"] == "paused_auth")
    assert attempted == ["B000000003"]
    assert all(it["status"] == "paused_auth" for it in mgr_auth.get_state()["items"])


def test_batch_queue_api_endpoints_and_ui_elements(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.batch_queue as bq_mod
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "job_manager", JobManager())

    queue_tmp = tmp_path / "batch_queue.json"
    monkeypatch.setattr(bq_mod, "BATCH_QUEUE_PATH", queue_tmp)
    # Reset singleton state on server's batch_queue for test isolation
    srv.batch_queue._items = []
    srv.batch_queue._loaded = False
    srv.batch_queue._queue_status = "idle"
    srv.batch_queue._pause_reason = ""
    srv.batch_queue._paused_date = ""
    srv.batch_queue._cooldown_ranges = {"safe": (0.0, 0.0)}

    def _fake_capture(workspace: BookWorkspace, asin: str, **kwargs):
        workspace.ensure_dirs()
        (workspace.pages_dir / "page_0001.png").write_bytes(_sample_img("P1"))
        save_cover_image(workspace, _sample_img("COVER"))
        meta = workspace.load_metadata()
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
                blocks=[OCRBlock(type="paragraph", text="テスト本文。")],
            ).model_dump(),
        )
        return merge_pages_into_document(workspace)

    monkeypatch.setattr(srv, "run_web_autopilot_capture", _fake_capture)
    monkeypatch.setattr(srv, "run_ocr_pipeline", _fake_ocr)

    client = TestClient(app)

    # Check UI HTML has redesigned shelf + batch queue + headless checked + hidden .com button
    html_res = client.get("/")
    assert html_res.status_code == 200
    html = html_res.text
    for expected in (
        'id="amazonShelfList"',
        'id="batchQueueCard"',
        'id="shelfSearchInput"',
        'id="shelfShowExtrasCheck"',
        'id="autoHeadlessCheck" type="checkbox" checked',
        'id="setLoginAmazonComBtn" type="button" class="btn btn-secondary btn-sm" hidden',
    ):
        assert expected in html, f"Missing expected UI markup: {expected}"

    # Enqueue 2 books via HTTP API
    enq = client.post(
        "/api/batch-queue/enqueue",
        json={
            "books": [
                {"asin": "B0873ZP491", "title": "Book One", "author": "Author 1"},
                {"asin": "B07GYMDBCM", "title": "Book Two", "author": "Author 2"},
            ],
            "mode": "original",
            "speed_profile": "safe",
        },
    )
    assert enq.status_code == 200
    assert enq.json()["added_count"] == 2

    _wait_until(
        lambda: client.get("/api/batch-queue").json()["status"] == "idle"
        and client.get("/api/batch-queue").json()["counts"]["completed"] == 2
    )
    state = client.get("/api/batch-queue").json()
    assert len(state["items"]) == 2
    assert all(it["output_epub"].endswith(".epub") for it in state["items"])

    # Remove single finished item
    first_id = state["items"][0]["item_id"]
    removed = client.delete(f"/api/batch-queue/items/{first_id}")
    assert removed.status_code == 200
    assert len(removed.json()["items"]) == 1

    # Clear remaining finished
    cleared = client.post("/api/batch-queue/clear-finished")
    assert cleared.status_code == 200
    assert cleared.json()["items"] == []

    # Stop endpoint returns idle cleanly
    stopped = client.post("/api/batch-queue/stop", json={"cancel_remaining": False})
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "idle"


def test_batch_queue_ui_idle_status_and_home_button() -> None:
    import subprocess
    from pathlib import Path

    html = Path("kindle_export/static/index.html").read_text(encoding="utf-8")
    assert 'id="navNewBookBtn"' in html and 'data-tooltip="Home"' in html

    node_script = """
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync("kindle_export/static/app.js", "utf8");
const start = src.indexOf("function renderBatchQueue()");
const end = src.indexOf("async function loadBooks(");
const snippet = src.slice(start, end);

const elements = {};
for (const id of [
  "batchQueueCard", "batchQueueStatusPill", "batchQueueSummary",
  "batchQueueNotice", "batchQueueResumeBtn", "batchQueueLoginBtn",
  "batchQueueStopBtn", "batchQueueClearBtn", "batchQueueList"
]) {
  elements[id] = { hidden: false, textContent: "", className: "", innerHTML: "", title: "", dataset: {}, setAttribute() {}, removeAttribute() {} };
}
const ctx = {
  $: (id) => elements[id],
  escapeHtml: (s) => String(s || ""),
  getLocalBookByAsin: () => null,
  batchQueueState: null,
};
vm.runInNewContext(snippet + "; this._render = renderBatchQueue;", ctx);

// Case 1: 0 completed, 4 failed -> failed pill + Xóa mục lỗi
ctx.batchQueueState = {
  status: "idle",
  counts: { total: 4, completed: 0, failed: 4, paused: 0 },
  today_captured_books: { count: 3 },
  safe_daily_limit: 3,
  items: [{ item_id: "1", asin: "A1", title: "Book 1", status: "failed", error: "err" }]
};
ctx._render();
if (elements.batchQueueStatusPill.textContent !== "Thất bại" || elements.batchQueueStatusPill.className !== "status-pill failed") {
  throw new Error("Expected failed pill, got " + JSON.stringify(elements.batchQueueStatusPill));
}
if (elements.batchQueueClearBtn.dataset.tooltip !== "Xóa mục lỗi") {
  throw new Error("Expected Xóa mục lỗi, got " + elements.batchQueueClearBtn.dataset.tooltip);
}

// Case 2: 2 completed, 2 failed -> stopped pill + Xóa mục đã xong / lỗi
ctx.batchQueueState = {
  status: "idle",
  counts: { total: 4, completed: 2, failed: 2, paused: 0 },
  today_captured_books: { count: 3 },
  safe_daily_limit: 3,
  items: [{ item_id: "1", asin: "A1", title: "Book 1", status: "completed", message: "ok" }]
};
ctx._render();
if (elements.batchQueueStatusPill.textContent !== "Xong một phần" || elements.batchQueueStatusPill.className !== "status-pill stopped") {
  throw new Error("Expected stopped pill, got " + JSON.stringify(elements.batchQueueStatusPill));
}
if (elements.batchQueueClearBtn.dataset.tooltip !== "Xóa mục đã xong / lỗi") {
  throw new Error("Expected Xóa mục đã xong / lỗi, got " + elements.batchQueueClearBtn.dataset.tooltip);
}

// Case 3: all completed -> completed pill + Xóa mục đã xong
ctx.batchQueueState = {
  status: "idle",
  counts: { total: 2, completed: 2, failed: 0, paused: 0 },
  today_captured_books: { count: 2 },
  safe_daily_limit: 3,
  items: [{ item_id: "1", asin: "A1", title: "Book 1", status: "completed", message: "ok" }]
};
ctx._render();
if (elements.batchQueueStatusPill.textContent !== "Hoàn tất" || elements.batchQueueStatusPill.className !== "status-pill completed") {
  throw new Error("Expected completed pill, got " + JSON.stringify(elements.batchQueueStatusPill));
}
if (elements.batchQueueClearBtn.dataset.tooltip !== "Xóa mục đã xong") {
  throw new Error("Expected Xóa mục đã xong, got " + elements.batchQueueClearBtn.dataset.tooltip);
}
"""
    run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout
