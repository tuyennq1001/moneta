from __future__ import annotations

import json
import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from kindle_export.ai_providers import AIError
from kindle_export.config import AppSettings, save_settings
from kindle_export.models import DocumentBlock, MergedDocument, TranslatedDocument
from kindle_export.storage import BookWorkspace, document_fingerprint, save_cover_image
from kindle_export.translator import run_translation_pipeline


def _patch_env(tmp_path: Path, monkeypatch) -> Path:
    import kindle_export.config as cfg
    import kindle_export.server as srv

    data_dir = tmp_path / "data"
    books_dir = data_dir / "books"
    books_dir.mkdir(parents=True)
    settings_path = data_dir / "settings.json"
    monkeypatch.setattr(cfg, "DATA_DIR", data_dir)
    monkeypatch.setattr(cfg, "BOOKS_DIR", books_dir)
    monkeypatch.setattr(cfg, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(srv, "BOOKS_DIR", books_dir)
    monkeypatch.setattr("kindle_export.storage.BOOKS_DIR", books_dir)
    save_settings(
        {
            "openai_api_key": "sk-test",
            "openai_translate_model": "gpt-6-luna",
            "gemini_sub_model": "gemini-4-hydrogen-low",
            "gemini_api_key": "gk-test",
            "gemini_translate_model": "gemini-2.5-flash",
            "chatgpt_sub_model": "gpt-5.3-codex",
        }
    )
    return books_dir


def _make_three_batch_book(books_dir: Path, book_id: str = "cross-resume-book") -> tuple[BookWorkspace, MergedDocument, str]:
    ws = BookWorkspace(books_dir / book_id)
    ws.ensure_dirs()
    cover_buf = BytesIO()
    Image.new("RGB", (600, 800), (40, 60, 90)).save(cover_buf, format="PNG")
    save_cover_image(ws, cover_buf.getvalue())
    meta = ws.load_metadata()
    meta.title = "Cross Provider Book"
    meta.capture_complete = True
    meta.capture_start_verified = True
    ws.save_metadata(meta)

    # Three 2000-char paragraphs -> exceeds max_chars=3200 so _make_batches produces 3 sequential batches.
    blocks = [
        DocumentBlock(id="b1", type="paragraph", text=("First paragraph. " + "A" * 1980)),
        DocumentBlock(id="b2", type="paragraph", text=("Second paragraph. " + "B" * 1980)),
        DocumentBlock(id="b3", type="paragraph", text=("Third paragraph. " + "C" * 1980)),
    ]
    merged = MergedDocument(
        book_id=ws.book_id,
        detected_language="en",
        content_fingerprint=document_fingerprint(blocks),
        total_pages=1,
        blocks=blocks,
    )
    ws.save_source_version(merged, "markdown", "Markdown gốc", is_complete=True)
    source_version_id = ws.list_source_versions()[0]["source_version_id"]
    return ws, ws.load_source_version(source_version_id), source_version_id


def test_cross_provider_resume_api_reuses_batches_and_isolates_completed_runs(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.server as srv
    import kindle_export.translator as translator

    books_dir = _patch_env(tmp_path, monkeypatch)
    ws, _, source_version_id = _make_three_batch_book(books_dir)

    calls: list[tuple[str, str, str]] = []

    class _ProviderAwareAdapter:
        def __init__(self, provider: str) -> None:
            self.provider = provider

        def translate_batch(self, prompt: str, model: str = ""):
            if '"id": "book-title"' in prompt:
                calls.append((self.provider, model, "book-title"))
                return [{"id": "book-title", "text": f"Tên sách ({self.provider})"}], 5, 2
            for bid in ("b1", "b2", "b3"):
                if f'"id": "{bid}"' in prompt:
                    calls.append((self.provider, model, bid))
                    if self.provider == "openai" and bid == "b3":
                        raise AIError("quota exceeded mid-way")
                    return [{"id": bid, "text": f"Translated {bid} by {self.provider}/{model}"}], 20, 6
            raise AssertionError(f"Unexpected prompt: {prompt[:120]}")

    monkeypatch.setattr(
        translator,
        "build_ai_adapter",
        lambda settings, provider_override=None: (
            _ProviderAwareAdapter(provider_override or settings.translation_provider),
            provider_override or settings.translation_provider,
        ),
    )

    client = TestClient(srv.app)

    # 1. Start translation with openai/gpt-6-luna -> completes b1, b2 then fails on b3
    start_res = client.post(
        f"/api/books/{ws.book_id}/translations",
        json={
            "target_lang": "vi",
            "provider": "openai",
            "translate_model": "gpt-6-luna",
            "translation_style": "natural",
            "source_version_id": source_version_id,
        },
    )
    assert start_res.status_code == 200, start_res.text
    job1_id = start_res.json()["job_id"]
    translation_id = start_res.json()["request"]["translation_id"]

    job1 = None
    for _ in range(100):
        job1 = client.get(f"/api/jobs/{job1_id}").json()
        if job1["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.02)
    assert job1 and job1["status"] == "failed", job1
    assert [(p, b) for p, _, b in calls] == [
        ("openai", "book-title"),
        ("openai", "b1"),
        ("openai", "b2"),
        ("openai", "b3"),
    ]
    assert ws.translation_partial_progress("vi") == {"done": 2, "total": 3}

    # 2. Switch provider to gemini_sub and resume without passing gpt-6-luna model
    calls.clear()
    resume_res = client.post(
        f"/api/books/{ws.book_id}/translations/{translation_id}/resume",
        json={"provider": "gemini_sub"},
    )
    assert resume_res.status_code == 200, resume_res.text
    job2_id = resume_res.json()["job_id"]
    job2 = None
    for _ in range(100):
        job2 = client.get(f"/api/jobs/{job2_id}").json()
        if job2["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.02)
    assert job2 and job2["status"] == "completed", job2

    # Only b3 should be translated by gemini_sub using Gemini's configured model, not stale gpt-6-luna;
    # b1, b2 and book-title should be reused from the interrupted run.
    assert calls == [("gemini_sub", "gemini-4-hydrogen-low", "b3")]
    assert ws.translation_partial_progress("vi") is None

    published = TranslatedDocument.model_validate_json(
        ws.translated_doc_path("vi").read_text(encoding="utf-8")
    )
    by_id = {blk.id: blk.text for blk in published.blocks}
    assert by_id["b1"] == "Translated b1 by openai/gpt-6-luna"
    assert by_id["b2"] == "Translated b2 by openai/gpt-6-luna"
    assert by_id["b3"] == "Translated b3 by gemini_sub/gemini-4-hydrogen-low"
    assert published.translated_title == "Tên sách (openai)"
    assert published.provider == "gemini_sub"
    assert published.model == "gemini-4-hydrogen-low"

    history = json.loads(ws.translation_history_path.read_text(encoding="utf-8"))
    assert history["versions"][-1]["translation_id"] == translation_id
    assert history["versions"][-1]["provider"] == "gemini_sub"
    assert history["versions"][-1]["model"] == "gemini-4-hydrogen-low"

    # 3. Starting a fresh translation on the completed book with a 3rd provider must NOT
    # reuse batches from the previously completed run.
    calls.clear()
    fresh_res = client.post(
        f"/api/books/{ws.book_id}/translations",
        json={
            "target_lang": "vi",
            "provider": "gemini",
            "translation_style": "natural",
            "source_version_id": source_version_id,
            "force_translate": False,
        },
    )
    assert fresh_res.status_code == 200, fresh_res.text
    job3_id = fresh_res.json()["job_id"]
    job3 = None
    for _ in range(100):
        job3 = client.get(f"/api/jobs/{job3_id}").json()
        if job3["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.02)
    assert job3 and job3["status"] == "completed", job3
    assert [(p, m, b) for p, m, b in calls] == [
        ("gemini", "gemini-2.5-flash", "b1"),
        ("gemini", "gemini-2.5-flash", "b2"),
        ("gemini", "gemini-2.5-flash", "b3"),
    ]


def test_partial_continue_new_run_id_and_force_retranslate_across_providers(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.translator as translator

    books_dir = _patch_env(tmp_path, monkeypatch)
    ws, merged, _ = _make_three_batch_book(books_dir, "partial-continue-book")
    settings = AppSettings(
        openai_api_key="sk-test",
        openai_translate_model="gpt-6-luna",
        gemini_api_key="gk-test",
        gemini_translate_model="gemini-2.5-flash",
    )

    calls: list[tuple[str, str]] = []
    fail_on_b3 = True

    class _Adapter:
        def __init__(self, provider: str) -> None:
            self.provider = provider

        def translate_batch(self, prompt: str, model: str = ""):
            if '"id": "book-title"' in prompt:
                return [{"id": "book-title", "text": f"Tiêu đề ({self.provider})"}], 5, 2
            for bid in ("b1", "b2", "b3"):
                if f'"id": "{bid}"' in prompt:
                    calls.append((self.provider, bid))
                    if fail_on_b3 and bid == "b3":
                        raise AIError("mid-run failure")
                    return [{"id": bid, "text": f"{bid}-{self.provider}"}], 10, 5
            raise AssertionError("Unexpected prompt")

    monkeypatch.setattr(
        translator,
        "build_ai_adapter",
        lambda _s, provider_override=None: (_Adapter(provider_override or "openai"), provider_override or "openai"),
    )

    try:
        run_translation_pipeline(
            ws,
            settings,
            target_lang="vi",
            provider_override="openai",
            translation_style="natural",
            translation_id="run-partial-1",
            source_document=merged,
        )
        raise AssertionError("Expected mid-run AIError")
    except AIError:
        pass

    assert calls == [("openai", "b1"), ("openai", "b2"), ("openai", "b3")]
    assert ws.translation_partial_progress("vi") == {"done": 2, "total": 3}

    # Simulate clicking primary "Tiếp tục dịch" (force=False with new translation_id & different provider)
    calls.clear()
    fail_on_b3 = False
    resumed_doc = run_translation_pipeline(
        ws,
        settings,
        target_lang="vi",
        provider_override="gemini",
        translation_style="natural",
        translation_id="run-partial-2",
        force=False,
        source_document=merged,
    )
    assert calls == [("gemini", "b3")]
    assert ws.translation_partial_progress("vi") is None
    assert {b.id: b.text for b in resumed_doc.blocks} == {
        "b1": "b1-openai",
        "b2": "b2-openai",
        "b3": "b3-gemini",
    }

    # Partial batches from the second run must also be deduplicated accurately if interrupted again
    calls.clear()
    # Force-retranslate ignores all cached batches across providers
    forced_doc = run_translation_pipeline(
        ws,
        settings,
        target_lang="vi",
        provider_override="gemini",
        translation_style="natural",
        translation_id="run-partial-2",
        force=True,
        source_document=merged,
    )
    assert calls == [("gemini", "b1"), ("gemini", "b2"), ("gemini", "b3")]
    assert {b.id: b.text for b in forced_doc.blocks} == {
        "b1": "b1-gemini",
        "b2": "b2-gemini",
        "b3": "b3-gemini",
    }


def test_partial_progress_deduplicates_across_providers_without_overcounting(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.translator as translator

    books_dir = _patch_env(tmp_path, monkeypatch)
    ws, merged, _ = _make_three_batch_book(books_dir, "dedupe-progress-book")
    settings = AppSettings(
        openai_api_key="sk-test",
        openai_translate_model="gpt-6-luna",
        gemini_api_key="gk-test",
        gemini_translate_model="gemini-2.5-flash",
    )

    fail_at = {"bid": "b2"}

    class _Adapter:
        def __init__(self, provider: str) -> None:
            self.provider = provider

        def translate_batch(self, prompt: str, model: str = ""):
            if '"id": "book-title"' in prompt:
                return [{"id": "book-title", "text": "Tiêu đề"}], 5, 2
            for bid in ("b1", "b2", "b3"):
                if f'"id": "{bid}"' in prompt:
                    if bid == fail_at["bid"]:
                        raise AIError("stopped mid-way")
                    return [{"id": bid, "text": f"{bid}-{self.provider}"}], 10, 5
            raise AssertionError("Unexpected prompt")

    monkeypatch.setattr(
        translator,
        "build_ai_adapter",
        lambda _s, provider_override=None: (_Adapter(provider_override or "openai"), provider_override or "openai"),
    )

    # Run 1 (openai) finishes b1, fails on b2 -> 1/3 done
    try:
        run_translation_pipeline(
            ws,
            settings,
            target_lang="vi",
            provider_override="openai",
            translation_style="natural",
            translation_id="run-a",
            source_document=merged,
        )
    except AIError:
        pass
    assert ws.translation_partial_progress("vi") == {"done": 1, "total": 3}

    # Run 2 (gemini) with different run_id reuses b1 (does not duplicate), finishes b2, fails on b3 -> 2/3 done
    fail_at["bid"] = "b3"
    try:
        run_translation_pipeline(
            ws,
            settings,
            target_lang="vi",
            provider_override="gemini",
            translation_style="natural",
            translation_id="run-b",
            source_document=merged,
        )
    except AIError:
        pass
    assert ws.translation_partial_progress("vi") == {"done": 2, "total": 3}
