from __future__ import annotations

import json
import tarfile
import time
import zipfile
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from kindle_export import autopilot_web
from kindle_export.autopilot_web import (
    BrowserProfileSessionManager,
    extract_render_tar_metadata,
    normalize_kindle_authors,
    parse_kindle_target,
)
from kindle_export.models import CachedPageOCR, OCRBlock
from kindle_export.server import app
from kindle_export.storage import BookWorkspace, atomic_write_json, save_cover_image


def _sample_png_bytes(label: str) -> bytes:
    img = Image.new("RGB", (800, 1000), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.text((100, 100), label, fill=(0, 0, 0))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.parametrize("outcome", ["completed", "closed", "cancelled"])
def test_amazon_login_processes_browser_events(tmp_path: Path, monkeypatch, outcome: str) -> None:
    stop_event = Event()

    class FakePage:
        url = "https://www.amazon.co.jp/ap/signin"
        closed = False

        def goto(self, *args, **kwargs):
            pass

        def is_closed(self):
            return self.closed

        def wait_for_timeout(self, ms):
            if outcome == "closed":
                self.closed = True
                raise RuntimeError("Page closed during wait")
            if outcome == "cancelled":
                stop_event.set()
            else:
                self.url = "https://read.amazon.co.jp/kindle-library"

    def unexpected_sleep(seconds):
        pytest.fail("Login must wait through Patchright to process browser events")

    context_closed = Event()
    context = SimpleNamespace(pages=[FakePage()], close=context_closed.set)
    chromium = SimpleNamespace(launch_persistent_context=lambda **kwargs: context)
    monkeypatch.setattr(autopilot_web, "CHROME_PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(
        autopilot_web, "_get_sync_playwright", lambda: lambda: nullcontext(SimpleNamespace(chromium=chromium))
    )
    monkeypatch.setattr(
        autopilot_web, "time", SimpleNamespace(monotonic=time.monotonic, sleep=unexpected_sleep)
    )

    result = autopilot_web.open_amazon_login(timeout_sec=1, stop_event=stop_event)

    assert result["authenticated"] is (outcome == "completed")
    assert bool(result.get("stopped")) is (outcome != "completed")
    assert context_closed.is_set()
    assert autopilot_web.get_browser_session_status()["active"] is False


def test_amazon_login_blocks_capture_and_library_until_cleanup(monkeypatch) -> None:
    import kindle_export.server as server
    from kindle_export.jobs import JobManager

    monkeypatch.setattr(server, "job_manager", JobManager())
    cleanup_started = Event()
    finish_cleanup = Event()

    def fake_login(*, stop_event, **kwargs):
        assert stop_event.wait(5)
        cleanup_started.set()
        assert finish_cleanup.wait(5)
        return {"authenticated": False, "stopped": True}

    def unexpected_book(**kwargs):
        pytest.fail("A request blocked by Amazon login must not create a book")

    monkeypatch.setattr(server, "open_amazon_login", fake_login)
    monkeypatch.setattr(server, "get_or_create_book", unexpected_book)
    monkeypatch.setattr(server, "sync_kindle_library", lambda **kwargs: [])

    with TestClient(app) as client:
        login = client.post("/api/amazon/login", json={"domain": "read.amazon.co.jp"})
        assert login.status_code == 200
        try:
            assert client.post("/api/amazon/login", json={}).status_code == 409
            capture = client.post("/api/autopilot/run", json={"kindle_input": "B0FP1S3SS3"})
            assert capture.status_code == 409
            assert "đăng nhập Amazon" in capture.json()["detail"]
            assert client.post("/api/amazon/library", json={}).status_code == 409

            assert client.post("/api/amazon/login/stop").json() == {"stopped": True}
            assert cleanup_started.wait(2)
            job = client.get("/api/amazon/status").json()["auth_job"]
            assert job["status"] == "running" and job["stop_requested"] is True
            assert client.post("/api/amazon/library", json={}).status_code == 409
        finally:
            client.post("/api/amazon/login/stop")
            finish_cleanup.set()

        for _ in range(100):
            job = client.get("/api/amazon/status").json()["auth_job"]
            if job["status"] != "running":
                break
            time.sleep(0.01)
        assert job["status"] == "stopped", job
        assert client.post("/api/amazon/library", json={}).status_code == 200
        assert client.post("/api/amazon/login/stop").json() == {"stopped": False}


def test_parse_kindle_target_variants() -> None:
    assert parse_kindle_target(
        "https://read.amazon.co.jp/?asin=B0873ZP491&_encoding=UTF8&ref=dbs_p_ebk_r00"
    ) == ("read.amazon.co.jp", "B0873ZP491")

    assert parse_kindle_target(
        "https://www.amazon.co.jp/dp/b0873zp491/ref=sr_1_1"
    ) == ("read.amazon.co.jp", "B0873ZP491")

    assert parse_kindle_target(
        "https://read.amazon.com/?asin=B0819W19WD"
    ) == ("read.amazon.com", "B0819W19WD")

    assert parse_kindle_target("B0873ZP491", default_domain="read.amazon.co.jp") == (
        "read.amazon.co.jp",
        "B0873ZP491",
    )

    with pytest.raises(ValueError):
        parse_kindle_target("https://example.com/no-book-here")


def test_reading_direction_uses_book_language_before_reader_shell_class() -> None:
    class FakePage:
        calls = 0

        def evaluate(self, _script: str):
            self.calls += 1
            return "" if self.calls == 1 else "left"

    page = FakePage()
    assert autopilot_web._detect_live_reading_direction(
        page,
        {"lang": "en"},
        "read.amazon.co.jp",
    ) == "right"
    assert page.calls == 1


def test_reading_direction_uses_localized_chevrons_before_book_language() -> None:
    class FakePage:
        def evaluate(self, _script: str):
            return "left"

    assert autopilot_web._detect_live_reading_direction(
        FakePage(),
        {"lang": "en"},
        "read.amazon.co.jp",
    ) == "left"


def test_browser_profile_session_manager_tracks_owner_and_stop_request() -> None:
    import threading

    manager = BrowserProfileSessionManager()
    stop_event = threading.Event()
    token, active_event = manager.acquire(
        {
            "operation": "autopilot_capture",
            "label": "Lấy trang Kindle B0873ZP491",
            "book_id": "asin-b0873zp491",
            "asin": "B0873ZP491",
            "job_id": "test-job",
        },
        stop_event,
    )
    try:
        status = manager.status()
        assert status["active"] is True
        assert status["owner"]["job_id"] == "test-job"
        assert status["stop_requested"] is False

        result = manager.request_stop()
        assert result["stopping"] is True
        assert active_event.is_set()
        assert manager.status()["stop_requested"] is True
        with pytest.raises(RuntimeError, match="Lấy trang Kindle B0873ZP491"):
            manager.acquire({"label": "Tác vụ thứ hai"})
    finally:
        manager.release(token)

    assert manager.status()["active"] is False


def test_stop_shared_kindle_browser_api_signals_current_session() -> None:
    import kindle_export.autopilot_web as aw

    token, active_event = aw._acquire_browser_lock(
        operation="test_capture",
        label="Lấy trang Kindle B0873ZP491",
        book_id="asin-b0873zp491",
        asin="B0873ZP491",
        job_id="test-stop-job",
    )
    try:
        response = TestClient(app).post("/api/kindle-browser/stop")
        assert response.status_code == 200
        payload = response.json()
        assert payload["stop_requested"] is True
        assert payload["owner"]["job_id"] == "test-stop-job"
        assert active_event.is_set()
        assert payload["browser_session"]["stop_requested"] is True
    finally:
        aw._release_browser_lock(token)


def test_normalize_authors_cjk_and_latin() -> None:
    assert normalize_kindle_authors(["百田, 尚樹"]) == "百田尚樹"
    assert normalize_kindle_authors(["Reynolds, Alastair"]) == "Alastair Reynolds"
    assert (
        normalize_kindle_authors(["Reynolds, Alastair:Smith, John"])
        == "Alastair Reynolds, John Smith"
    )
    assert normalize_kindle_authors([]) == "Unknown"


def test_extract_render_tar_metadata() -> None:
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        meta_bytes = json.dumps(
            {
                "bookTitle": "カエルの楽園",
                "authors": ["百田, 尚樹"],
                "lang": "ja",
                "firstPositionId": 100,
                "lastPositionId": 5000,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        ti_meta = tarfile.TarInfo(name="./metadata.json")
        ti_meta.size = len(meta_bytes)
        tf.addfile(ti_meta, BytesIO(meta_bytes))

        toc_bytes = json.dumps(
            [{"label": "第一章", "tocPositionId": 120}]
        ).encode("utf-8")
        ti_toc = tarfile.TarInfo(name="toc.json")
        ti_toc.size = len(toc_bytes)
        tf.addfile(ti_toc, BytesIO(toc_bytes))

    parsed = extract_render_tar_metadata(buf.getvalue())
    assert parsed["title"] == "カエルの楽園"
    assert parsed["author"] == "百田尚樹"
    assert parsed["lang"] == "ja"
    assert parsed["first_position"] == 100
    assert parsed["last_position"] == 5000
    assert len(parsed["toc"]) == 1


def test_rewind_to_cover_does_not_turn_pages_just_because_previous_button_exists(
    monkeypatch,
) -> None:
    previous_turns = []

    class FakeLocator:
        def __init__(self, name: str):
            self.name = name
            self.first = self

        def count(self):
            return 1

        def click(self, **kwargs):
            if "Previous page" in self.name:
                previous_turns.append("previous")

        def wait_for(self, **kwargs):
            pass

    class FakePage:
        mouse = SimpleNamespace(move=lambda *args: None)

        def locator(self, selector: str):
            return FakeLocator(selector)

        def wait_for_timeout(self, _ms: int):
            pass

    monkeypatch.setattr(autopilot_web, "_close_any_open_menus", lambda _page: None)
    monkeypatch.setattr(
        autopilot_web,
        "_detect_live_reading_direction",
        lambda *_args: "left",
    )

    direction, verified = autopilot_web._rewind_to_book_beginning(
        FakePage(),
        "#reader-image",
        "left",
        {"toc": [{"label": "表紙", "tocPositionId": 0}]},
    )

    assert direction == "left"
    assert verified is True
    assert previous_turns == []


def test_rewind_falls_back_to_previous_chevron_when_toc_button_is_missing(monkeypatch) -> None:
    class FakePageState:
        position = 3
        image_reads = 0
        previous_turns = 0

    state = FakePageState()

    class FakeLocator:
        def __init__(self, name: str):
            self.name = name
            self.first = self

        def count(self):
            return 0 if "Table of Contents" in self.name or self.name.startswith("button[") else 1

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def get_attribute(self, name: str, **kwargs):
            if name == "src":
                state.image_reads += 1
                if state.image_reads == 1:
                    return ""
                return str(state.position)
            if name == "aria-disabled":
                return None
            if name == "disabled":
                return None
            if name == "class":
                return "kr-chevron disabled" if state.position == 1 else "kr-chevron"
            return None

        def click(self, **kwargs):
            if self.name == "#kr-chevron-right":
                state.previous_turns += 1
                state.position -= 1

    class FakePage:
        mouse = SimpleNamespace(move=lambda *args: None)
        keyboard = SimpleNamespace(press=lambda *_args: None)

        def locator(self, selector: str):
            return FakeLocator(selector)

        def wait_for_timeout(self, _ms: int):
            pass

    monkeypatch.setattr(autopilot_web, "_close_any_open_menus", lambda _page: None)
    monkeypatch.setattr(autopilot_web, "_interruptible_wait", lambda *_args: None)
    monkeypatch.setattr(autopilot_web, "_detect_live_reading_direction", lambda *_args: "left")

    direction, verified = autopilot_web._rewind_to_book_beginning(
        FakePage(),
        "#reader-image",
        "left",
        {"toc": []},
    )

    assert direction == "left"
    assert verified is True
    assert state.position == 1
    assert state.previous_turns == 2


def test_rewind_accepts_hidden_previous_control_after_reverse_navigation_reaches_start(
    monkeypatch,
) -> None:
    class FakePageState:
        position = 3

    state = FakePageState()

    class FakeLocator:
        def __init__(self, name: str):
            self.name = name
            self.first = self

        def count(self):
            if "Table of Contents" in self.name or "previous" in self.name.lower():
                return 0
            if "next" in self.name.lower():
                return 1
            return 1 if self.name == "#reader-image" else 0

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def get_attribute(self, name: str, **_kwargs):
            if name == "src":
                return str(state.position)
            return None

        def click(self, **_kwargs):
            pass

    class FakePage:
        mouse = SimpleNamespace(move=lambda *args: None)

        def __init__(self):
            self.keyboard = SimpleNamespace(press=self._press)

        def _press(self, key: str):
            if key == "ArrowLeft" and state.position > 0:
                state.position -= 1

        def evaluate(self, _script: str):
            return None

        def locator(self, selector: str):
            return FakeLocator(selector)

        def wait_for_timeout(self, _ms: int):
            pass

    monkeypatch.setattr(autopilot_web, "_close_any_open_menus", lambda _page: None)
    monkeypatch.setattr(autopilot_web, "_interruptible_wait", lambda *_args: None)
    monkeypatch.setattr(autopilot_web, "_detect_live_reading_direction", lambda *_args: "right")

    direction, verified = autopilot_web._rewind_to_book_beginning(
        FakePage(),
        "#reader-image",
        "right",
        {"toc": []},
    )

    assert direction == "right"
    assert verified is True
    assert state.position == 0


def test_rewind_accepts_hidden_previous_control_after_single_reverse_turn(
    monkeypatch,
) -> None:
    class FakePageState:
        position = 1

    state = FakePageState()

    class FakeLocator:
        def __init__(self, name: str):
            self.name = name
            self.first = self

        def count(self):
            if "Table of Contents" in self.name or "previous" in self.name.lower():
                return 0
            if "next" in self.name.lower():
                return 1
            return 1 if self.name == "#reader-image" else 0

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def get_attribute(self, name: str, **_kwargs):
            if name == "src":
                return f"blob:page-{state.position}"
            return None

        def click(self, **_kwargs):
            pass

    class FakePage:
        mouse = SimpleNamespace(move=lambda *args: None)

        def __init__(self):
            self.keyboard = SimpleNamespace(press=self._press)

        def _press(self, key: str):
            if key == "ArrowLeft" and state.position > 0:
                state.position -= 1

        def evaluate(self, _script: str):
            return None

        def locator(self, selector: str):
            return FakeLocator(selector)

        def wait_for_timeout(self, _ms: int):
            pass

    monkeypatch.setattr(autopilot_web, "_close_any_open_menus", lambda _page: None)
    monkeypatch.setattr(autopilot_web, "_interruptible_wait", lambda *_args: None)
    monkeypatch.setattr(autopilot_web, "_detect_live_reading_direction", lambda *_args: "right")

    direction, verified = autopilot_web._rewind_to_book_beginning(
        FakePage(),
        "#reader-image",
        "right",
        {"toc": []},
    )

    assert direction == "right"
    assert verified is True
    assert state.position == 0


def test_rewind_accepts_hidden_previous_control_when_already_at_cover(
    monkeypatch,
) -> None:
    class FakeLocator:
        def __init__(self, name: str):
            self.name = name
            self.first = self

        def count(self):
            if "Table of Contents" in self.name or "previous" in self.name.lower():
                return 0
            if "next" in self.name.lower():
                return 1
            return 1 if self.name == "#reader-image" else 0

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def get_attribute(self, name: str, **_kwargs):
            return "blob:cover" if name == "src" else None

        def click(self, **_kwargs):
            pass

    class FakePage:
        mouse = SimpleNamespace(move=lambda *args: None)
        keyboard = SimpleNamespace(press=lambda *_args: None)

        def evaluate(self, _script: str):
            return None

        def locator(self, selector: str):
            return FakeLocator(selector)

        def wait_for_timeout(self, _ms: int):
            pass

    monkeypatch.setattr(autopilot_web, "_close_any_open_menus", lambda _page: None)
    monkeypatch.setattr(autopilot_web, "_interruptible_wait", lambda *_args: None)
    monkeypatch.setattr(autopilot_web, "_detect_live_reading_direction", lambda *_args: "right")

    direction, verified = autopilot_web._rewind_to_book_beginning(
        FakePage(),
        "#reader-image",
        "right",
        {"toc": []},
    )

    assert direction == "right"
    assert verified is True


def test_rewind_rejects_missing_controls_when_reader_has_no_image_or_next(
    monkeypatch,
) -> None:
    for has_image, has_next in ((False, True), (True, False)):
        class FakeLocator:
            def __init__(self, name: str):
                self.name = name
                self.first = self

            def count(self):
                if "next" in self.name.lower():
                    return 1 if has_next else 0
                if self.name == "#reader-image":
                    return 1 if has_image else 0
                return 0

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def get_attribute(self, name: str, **_kwargs):
                return "blob:cover" if (name == "src" and has_image) else None

            def click(self, **_kwargs):
                pass

        class FakePage:
            mouse = SimpleNamespace(move=lambda *args: None)
            keyboard = SimpleNamespace(press=lambda *_args: None)

            def evaluate(self, _script: str):
                return None

            def locator(self, selector: str):
                return FakeLocator(selector)

            def wait_for_timeout(self, _ms: int):
                pass

        monkeypatch.setattr(autopilot_web, "_close_any_open_menus", lambda _page: None)
        monkeypatch.setattr(autopilot_web, "_interruptible_wait", lambda *_args: None)
        monkeypatch.setattr(autopilot_web, "_detect_live_reading_direction", lambda *_args: "right")

        _dir, verified = autopilot_web._rewind_to_book_beginning(
            FakePage(),
            "#reader-image",
            "right",
            {"toc": []},
        )
        assert verified is False


def test_autopilot_api_end_to_end_mocked(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    def _fake_capture(workspace: BookWorkspace, asin: str, **kwargs):
        workspace.ensure_dirs()
        (workspace.pages_dir / "page_0001.png").write_bytes(_sample_png_bytes("Page 1"))
        (workspace.pages_dir / "page_0002.png").write_bytes(_sample_png_bytes("Page 2"))
        save_cover_image(workspace, _sample_png_bytes("Cover"))
        atomic_write_json(
            workspace.cache_dir / "publisher_meta.json",
            {
                "title": "カエルの楽園",
                "author": "百田尚樹",
                "lang": "ja",
            },
        )
        meta = workspace.load_metadata()
        meta.capture_complete = True
        meta.capture_start_verified = True
        workspace.save_metadata(meta)
        return {"stopped": False, "reached_end": True, "start_verified": True, "saved_pages": 2, "total_pages": 2}

    def _fake_ocr(workspace: BookWorkspace, settings, **kwargs):
        from kindle_export.ocr_pipeline import merge_pages_into_document

        for idx, text in enumerate(
            ["沼に集まったカエルたちは叫んだ。", "平和は守られるのだろうか。"], start=1
        ):
            p = workspace.pages_dir / f"page_{idx:04d}.png"
            atomic_write_json(
                workspace.ocr_cache_path(p),
                CachedPageOCR(
                    page_name=p.name,
                    is_cover=False,
                    detected_language="ja",
                    blocks=[
                        OCRBlock(type="heading", level=1, text="第一章")
                        if idx == 1
                        else OCRBlock(type="paragraph", text=text),
                        *(
                            [OCRBlock(type="paragraph", text=text)]
                            if idx == 1
                            else []
                        ),
                    ],
                ).model_dump(),
            )
        return merge_pages_into_document(workspace)

    monkeypatch.setattr(srv, "run_web_autopilot_capture", _fake_capture)
    monkeypatch.setattr(srv, "run_ocr_pipeline", _fake_ocr)

    client = TestClient(app)
    resp = client.post(
        "/api/autopilot/run",
        json={
            "kindle_input": "https://read.amazon.co.jp/?asin=B0873ZP491&_encoding=UTF8",
            "mode": "original",
            "max_pages": 5,
        },
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["book_id"] == "asin-b0873zp491"
    job_id = payload["job"]["job_id"]
    assert payload["job"]["request"]["kindle_input"].startswith("https://read.amazon.co.jp/")

    # Wait for background job completion
    final_job = None
    for _ in range(50):
        jr = client.get(f"/api/jobs/{job_id}")
        assert jr.status_code == 200
        final_job = jr.json()
        if final_job["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.05)

    assert final_job is not None
    assert final_job["status"] == "completed", final_job
    book_status = client.get("/api/books/asin-b0873zp491").json()
    assert book_status["last_autopilot_request"]["kindle_input"].startswith(
        "https://read.amazon.co.jp/"
    )
    epub_name = final_job["output_epub"]
    assert epub_name.endswith(".epub")

    epub_path = books_tmp / "asin-b0873zp491" / "exports" / epub_name
    assert epub_path.is_file()
    with zipfile.ZipFile(epub_path, "r") as zf:
        opf_names = [n for n in zf.namelist() if n.endswith(".opf")]
        assert opf_names
        opf_text = zf.read(opf_names[0]).decode("utf-8")
        ET.fromstring(opf_text.encode("utf-8"))
        assert "カエルの楽園" in opf_text
        assert "百田尚樹" in opf_text


def test_amazon_library_sync_runs_as_visible_background_job(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.server as srv

    cache_path = tmp_path / "kindle_library.json"
    monkeypatch.setattr(srv, "KINDLE_LIBRARY_CACHE", cache_path)

    def _fake_sync(domain: str, **kwargs):
        assert kwargs["job_id"]
        assert kwargs["stop_event"] is not None
        kwargs["progress_cb"]({"phase": "library", "message": "Đang đọc kệ Kindle…"})
        books = [
            {
                "asin": "B0873ZP491",
                "title": "Thiên đường của loài ếch",
                "domain": domain,
            }
        ]
        atomic_write_json(cache_path, {"domain": domain, "books": books})
        return books

    monkeypatch.setattr(srv, "sync_kindle_library", _fake_sync)
    client = TestClient(app)
    response = client.post("/api/amazon/library", json={"domain": "read.amazon.co.jp"})
    assert response.status_code == 200
    job = response.json()
    assert job["job_type"] == "amazon_library_sync"

    final = job
    for _ in range(50):
        final = client.get(f"/api/jobs/{job['job_id']}").json()
        if final["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.05)

    assert final["status"] == "completed", final
    status = client.get("/api/amazon/status").json()
    assert status["library_job"]["job_id"] == job["job_id"]
    assert status["library"]["books"][0]["asin"] == "B0873ZP491"


def test_sync_kindle_library_uses_headless_default_and_paginated_api(
    tmp_path: Path, monkeypatch
) -> None:
    cache_path = tmp_path / "kindle_library.json"
    monkeypatch.setattr(autopilot_web, "CHROME_PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(autopilot_web, "KINDLE_LIBRARY_CACHE", cache_path)

    launch_calls: list[dict] = []

    class FakePage:
        url = "https://read.amazon.co.jp/kindle-library"

        def goto(self, *args, **kwargs):
            pass

        def wait_for_timeout(self, ms):
            pass

        def evaluate(self, script, arg=None):
            if "paginationToken" in script:
                if not arg:
                    return {
                        "ok": True,
                        "itemsList": [
                            {
                                "asin": "b0873zp491",
                                "title": "カエルの楽園",
                                "authors": ["百田, 尚樹"],
                                "productUrl": "https://m.media-amazon.com/images/I/cover1.jpg",
                                "originType": "PURCHASE",
                                "resourceType": "EBOOK",
                            },
                            {
                                "asin": "B00SAMPLE1",
                                "title": "サンプル本",
                                "authors": ["Author, A"],
                                "originType": "PURCHASE",
                                "resourceType": "EBOOK_SAMPLE",
                            },
                        ],
                        "paginationToken": "tok-page-2",
                    }
                if arg == "tok-page-2":
                    return {
                        "ok": True,
                        "itemsList": [
                            {
                                "asin": "B0873ZP491",
                                "title": "Duplicate ignored",
                                "authors": ["Someone"],
                                "originType": "PURCHASE",
                            },
                            {
                                "asin": "B00PDOC123",
                                "title": "My Doc",
                                "authors": [],
                                "originType": "PERSONAL_DOCUMENT",
                                "resourceType": "PDOC",
                            },
                        ],
                        "paginationToken": "",
                    }
            return []

    context = SimpleNamespace(pages=[FakePage()], close=lambda: None)

    def _launch(**kwargs):
        launch_calls.append(kwargs)
        return context

    chromium = SimpleNamespace(launch_persistent_context=_launch)
    monkeypatch.setattr(
        autopilot_web,
        "_get_sync_playwright",
        lambda: lambda: nullcontext(SimpleNamespace(chromium=chromium)),
    )

    books = autopilot_web.sync_kindle_library(domain="read.amazon.co.jp")
    assert launch_calls[0]["headless"] is True
    assert [b["asin"] for b in books] == ["B0873ZP491", "B00SAMPLE1", "B00PDOC123"]
    assert books[0]["author"] == "百田尚樹"
    assert books[0]["cover_url"] == "https://m.media-amazon.com/images/I/cover1.jpg"
    assert books[0]["is_sample"] is False
    assert books[1]["is_sample"] is True
    assert books[2]["is_personal_doc"] is True

    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached["synced_at"]
    assert len(cached["books"]) == 3


def test_sync_kindle_library_falls_back_to_dom_scroll_when_api_empty(
    tmp_path: Path, monkeypatch
) -> None:
    cache_path = tmp_path / "kindle_library.json"
    monkeypatch.setattr(autopilot_web, "CHROME_PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(autopilot_web, "KINDLE_LIBRARY_CACHE", cache_path)

    scroll_count = 0

    class FakePage:
        url = "https://read.amazon.co.jp/kindle-library"

        def goto(self, *args, **kwargs):
            pass

        def wait_for_timeout(self, ms):
            pass

        def evaluate(self, script, arg=None):
            nonlocal scroll_count
            if "paginationToken" in script:
                return {"ok": False, "status": 404}
            if "window.scrollBy" in script:
                scroll_count += 1
                return {"height": 2000, "count": 1}
            return [
                {
                    "asin": "B07GYMDBCM",
                    "title": "Fallback Book",
                    "author": "Test Author",
                    "cover_url": "https://m.media-amazon.com/images/I/fb.jpg",
                    "is_sample": False,
                    "is_personal_doc": False,
                }
            ]

    context = SimpleNamespace(pages=[FakePage()], close=lambda: None)
    chromium = SimpleNamespace(launch_persistent_context=lambda **kwargs: context)
    monkeypatch.setattr(
        autopilot_web,
        "_get_sync_playwright",
        lambda: lambda: nullcontext(SimpleNamespace(chromium=chromium)),
    )

    books = autopilot_web.sync_kindle_library(domain="read.amazon.co.jp")
    assert scroll_count >= 2
    assert len(books) == 1
    assert books[0]["asin"] == "B07GYMDBCM"
    assert books[0]["title"] == "Fallback Book"


def test_amazon_login_auto_syncs_library_and_survives_sync_errors(
    tmp_path: Path, monkeypatch
) -> None:
    cache_path = tmp_path / "kindle_library.json"
    monkeypatch.setattr(autopilot_web, "CHROME_PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(autopilot_web, "KINDLE_LIBRARY_CACHE", cache_path)

    class FakePage:
        url = "https://www.amazon.co.jp/ap/signin"
        closed = False

        def goto(self, *args, **kwargs):
            pass

        def is_closed(self):
            return self.closed

        def wait_for_timeout(self, ms):
            self.url = "https://read.amazon.co.jp/kindle-library"

        def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "itemsList": [
                    {
                        "asin": "B0873ZP491",
                        "title": "Auto Synced Book",
                        "authors": ["Author, One"],
                        "originType": "PURCHASE",
                    }
                ],
                "paginationToken": "",
            }

    context = SimpleNamespace(pages=[FakePage()], close=lambda: None)
    chromium = SimpleNamespace(launch_persistent_context=lambda **kwargs: context)
    monkeypatch.setattr(
        autopilot_web,
        "_get_sync_playwright",
        lambda: lambda: nullcontext(SimpleNamespace(chromium=chromium)),
    )

    res = autopilot_web.open_amazon_login(timeout_sec=2)
    assert res["authenticated"] is True
    assert res["library_synced"] is True
    assert res["library_count"] == 1
    assert json.loads(cache_path.read_text(encoding="utf-8"))["books"][0]["asin"] == "B0873ZP491"

    # Even if library extraction raises, login still succeeds
    monkeypatch.setattr(
        autopilot_web,
        "_extract_kindle_library_from_page",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("network glitch")),
    )
    res2 = autopilot_web.open_amazon_login(timeout_sec=2)
    assert res2["authenticated"] is True
    assert res2["library_synced"] is False


def test_autopilot_run_defaults_to_headless_true(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    books_tmp = tmp_path / "books"
    books_tmp.mkdir()
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_tmp)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_tmp)

    captured_headless: list[bool] = []

    def _fake_capture(workspace: BookWorkspace, asin: str, **kwargs):
        captured_headless.append(bool(kwargs.get("headless")))
        return {"stopped": True, "saved_pages": 0, "total_pages": 0}

    monkeypatch.setattr(srv, "run_web_autopilot_capture", _fake_capture)
    client = TestClient(app)
    resp = client.post("/api/autopilot/run", json={"kindle_input": "B0873ZP491"})
    assert resp.status_code == 200
    jid = resp.json()["job"]["job_id"]
    for _ in range(50):
        st = client.get(f"/api/jobs/{jid}").json()["status"]
        if st in ("completed", "failed", "stopped"):
            break
        time.sleep(0.02)
    assert captured_headless == [True]


def test_amazon_status_normalizes_cached_ebook_sample_flags(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.server as srv

    cache_path = tmp_path / "kindle_library.json"
    atomic_write_json(
        cache_path,
        {
            "domain": "read.amazon.co.jp",
            "books": [
                {
                    "asin": "B0873ZP491",
                    "title": "Purchased Book",
                    "origin_type": "PURCHASE",
                    "resource_type": "EBOOK",
                    "is_sample": False,
                    "is_personal_doc": False,
                },
                {
                    "asin": "B015ND2B0K",
                    "title": "Sample Book",
                    "origin_type": "PURCHASE",
                    "resource_type": "EBOOK_SAMPLE",
                    "is_sample": False,
                    "is_personal_doc": False,
                },
            ],
        },
    )
    monkeypatch.setattr(srv, "KINDLE_LIBRARY_CACHE", cache_path)
    res = TestClient(app).get("/api/amazon/status")
    assert res.status_code == 200
    books = res.json()["library"]["books"]
    assert books[0]["is_sample"] is False
    assert books[1]["is_sample"] is True


def test_is_auth_redirect_detects_landing_and_signin_pages() -> None:
    assert autopilot_web._is_auth_redirect("https://read.amazon.co.jp/landing") is True
    assert autopilot_web._is_auth_redirect("https://read.amazon.com/landing?ref_=kcr") is True
    assert autopilot_web._is_auth_redirect("https://read.amazon.co.jp/signin") is True
    assert autopilot_web._is_auth_redirect("https://www.amazon.co.jp/ap/signin?openid.ns=x") is True
    assert autopilot_web._is_auth_redirect("https://read.amazon.co.jp/kindle-library") is False
    assert autopilot_web._is_auth_redirect("https://read.amazon.co.jp/?asin=B0873ZP491") is False


@pytest.mark.parametrize("mode", ["landing_url", "api_401"])
def test_sync_kindle_library_raises_auth_expired_and_preserves_cache(
    tmp_path: Path, monkeypatch, mode: str
) -> None:
    cache_path = tmp_path / "kindle_library.json"
    existing_payload = {
        "domain": "read.amazon.co.jp",
        "synced_at": "2026-12-01T00:00:00+00:00",
        "books": [{"asin": "B0873ZP491", "title": "Cached Book"}],
    }
    atomic_write_json(cache_path, existing_payload)
    monkeypatch.setattr(autopilot_web, "CHROME_PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(autopilot_web, "KINDLE_LIBRARY_CACHE", cache_path)

    class FakePage:
        url = (
            "https://read.amazon.co.jp/landing"
            if mode == "landing_url"
            else "https://read.amazon.co.jp/kindle-library"
        )

        def goto(self, *args, **kwargs):
            pass

        def wait_for_timeout(self, ms):
            pass

        def evaluate(self, script, arg=None):
            if "paginationToken" in script:
                return {
                    "ok": False,
                    "authExpired": True,
                    "status": 401,
                    "url": "https://read.amazon.co.jp/landing",
                }
            return []

    context = SimpleNamespace(pages=[FakePage()], close=lambda: None)
    chromium = SimpleNamespace(launch_persistent_context=lambda **kwargs: context)
    monkeypatch.setattr(
        autopilot_web,
        "_get_sync_playwright",
        lambda: lambda: nullcontext(SimpleNamespace(chromium=chromium)),
    )

    with pytest.raises(autopilot_web.AmazonAuthExpiredError):
        autopilot_web.sync_kindle_library(domain="read.amazon.co.jp")

    preserved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert preserved == existing_payload

