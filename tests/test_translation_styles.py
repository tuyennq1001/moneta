from __future__ import annotations

import json
import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from kindle_export.config import AppSettings, save_settings
from kindle_export.models import DocumentBlock, MergedDocument, TranslatedDocument
from kindle_export.storage import BookWorkspace, document_fingerprint, save_cover_image
from kindle_export.translation_styles import (
    BUILTIN_STYLE_IDS,
    DEFAULT_SYSTEM_PROMPT_TEMPLATE,
    TranslationStyleDefinition,
    compile_translation_prompt,
    validate_system_prompt_template,
)
from kindle_export.translator import run_translation_pipeline


def _patch_settings_paths(tmp_path: Path, monkeypatch):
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
    return data_dir, books_dir, settings_path


def test_settings_styles_crud_and_validation(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.server as srv

    _patch_settings_paths(tmp_path, monkeypatch)
    client = TestClient(srv.app)

    res = client.get("/api/settings")
    assert res.status_code == 200
    data = res.json()
    builtin_ids = {item["id"] for item in data["translation_styles"] if item["is_builtin"]}
    assert builtin_ids == set(BUILTIN_STYLE_IDS)
    assert data["default_translation_style"] == "auto"
    assert data["system_prompt_warnings"] == []

    # Reject collision with built-in ID
    bad_reserved = client.put(
        "/api/settings",
        json={
            "custom_translation_styles": [
                {"id": "novel", "name": "Trùng preset", "style_prompt": "Test"}
            ]
        },
    )
    assert bad_reserved.status_code == 422

    # Reject empty style name
    bad_empty = client.put(
        "/api/settings",
        json={"custom_translation_styles": [{"id": "custom-1", "name": "   "}]},
    )
    assert bad_empty.status_code == 422

    # Reject duplicate custom IDs
    bad_dup = client.put(
        "/api/settings",
        json={
            "custom_translation_styles": [
                {"id": "custom-dup", "name": "Style A"},
                {"id": "custom-dup", "name": "Style B"},
            ]
        },
    )
    assert bad_dup.status_code == 422

    # Create custom style and set it as default
    saved = client.put(
        "/api/settings",
        json={
            "default_translation_style": "custom-ln",
            "custom_translation_styles": [
                {
                    "id": "custom-ln",
                    "name": "Light Novel hài hước",
                    "description": "Nhịp nhanh, đối thoại tự nhiên",
                    "style_prompt": "Dùng đại từ cậu-tớ, giữ sắc thái dí dỏm.",
                    "examples": "「先輩！」 -> «Tiền bối!»",
                }
            ],
        },
    )
    assert saved.status_code == 200
    saved_data = saved.json()
    assert saved_data["default_translation_style"] == "custom-ln"
    customs = [s for s in saved_data["translation_styles"] if not s["is_builtin"]]
    assert len(customs) == 1
    assert customs[0]["id"] == "custom-ln"
    assert customs[0]["name"] == "Light Novel hài hước"

    # Deleting the default custom style resets default_translation_style to 'auto'
    deleted = client.put(
        "/api/settings",
        json={"custom_translation_styles": []},
    )
    assert deleted.status_code == 200
    assert deleted.json()["default_translation_style"] == "auto"
    assert all(s["is_builtin"] for s in deleted.json()["translation_styles"])


def test_validate_system_prompt_template_warnings() -> None:
    assert validate_system_prompt_template("") == []
    assert validate_system_prompt_template(DEFAULT_SYSTEM_PROMPT_TEMPLATE) == []

    warnings = validate_system_prompt_template("Translate this text cleanly.")
    codes = {w["code"] for w in warnings}
    assert codes == {
        "missing_style_prompt",
        "missing_glossary",
        "missing_target_lang",
        "missing_book_notes",
        "missing_json_contract",
    }


def test_compile_translation_prompt_handles_literal_braces_and_missing_input_var() -> None:
    style = TranslationStyleDefinition(
        id="custom-braces",
        name="Kỹ thuật {JSON}",
        style_prompt="Giữ nguyên mẫu {key: value} và cặp {{ngoặc}}.",
        examples='Input: {"a": 1} -> Output: {"a": 1}',
    )
    prompt, prompt_hash = compile_translation_prompt(
        payload_items=[{"id": "b1", "type": "paragraph", "text": "Hello", "table_rows": []}],
        target_lang_label="Vietnamese (Tiếng Việt)",
        book_title="Sách mẫu",
        style=style,
        source_lang_label="English",
        glossary=[{"source": "Foo", "target": "Foo"}],
        book_notes="Giữ nguyên {code_block}",
        system_prompt_template="Translate into {{target_lang}}: {{style_prompt}} {{book_notes}} {{glossary}}",
    )
    assert len(prompt_hash) == 16
    assert "Giữ nguyên mẫu {key: value}" in prompt
    assert "Giữ nguyên {code_block}" in prompt
    assert "MANDATORY GLOSSARY" in prompt
    assert "INPUT BLOCKS JSON:" in prompt
    assert '"id": "b1"' in prompt


def test_prompt_hash_invalidates_cache_on_style_notes_or_template_change(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.translator as translator

    batch_calls: list[str] = []
    title_calls: list[str] = []

    class _CountingAdapter:
        def translate_batch(self, prompt: str, model: str = ""):
            if '"id": "book-title"' in prompt:
                title_calls.append(prompt)
                return [{"id": "book-title", "text": "Tên sách đã dịch"}], 5, 2
            batch_calls.append(prompt)
            return [{"id": "b1", "text": f"Bản dịch lần {len(batch_calls)}"}], 15, 5

    monkeypatch.setattr(
        translator, "build_ai_adapter", lambda *_: (_CountingAdapter(), "openai")
    )

    ws = BookWorkspace(tmp_path / "cache-book")
    ws.ensure_dirs()
    meta = ws.load_metadata()
    meta.title = "Test Book"
    ws.save_metadata(meta)

    blocks = [DocumentBlock(id="b1", type="paragraph", text="Original paragraph.")]
    source = MergedDocument(
        book_id=ws.book_id,
        detected_language="en",
        content_fingerprint=document_fingerprint(blocks),
        blocks=blocks,
    )

    style_v1 = TranslationStyleDefinition(
        id="custom-v1",
        name="Phong cách riêng",
        style_prompt="Dịch trang trọng.",
        examples="Hello -> Xin chào",
    )
    settings_v1 = AppSettings(custom_translation_styles=[style_v1])

    doc1 = run_translation_pipeline(
        ws,
        settings_v1,
        target_lang="vi",
        translation_style="custom-v1",
        book_notes="Ghi chú A",
        source_document=source,
    )
    assert doc1.translation_style_name == "Phong cách riêng"
    assert doc1.translation_notes == "Ghi chú A"
    assert len(doc1.prompt_hash) == 16
    assert len(batch_calls) == 1
    assert len(title_calls) == 1

    # Identical config hits batch cache (0 batch calls and 0 title calls)
    doc1_cached = run_translation_pipeline(
        ws,
        settings_v1,
        target_lang="vi",
        translation_style="custom-v1",
        book_notes="Ghi chú A",
        source_document=source,
    )
    assert doc1_cached.prompt_hash == doc1.prompt_hash
    assert len(batch_calls) == 1
    assert len(title_calls) == 1

    # Changing style_prompt invalidates cache
    style_v2 = style_v1.model_copy(update={"style_prompt": "Dịch thân mật, trẻ trung."})
    settings_v2 = AppSettings(custom_translation_styles=[style_v2])
    doc2 = run_translation_pipeline(
        ws,
        settings_v2,
        target_lang="vi",
        translation_style="custom-v1",
        book_notes="Ghi chú A",
        source_document=source,
    )
    assert doc2.prompt_hash != doc1.prompt_hash
    assert len(batch_calls) == 2

    # Changing book_notes invalidates cache
    doc3 = run_translation_pipeline(
        ws,
        settings_v2,
        target_lang="vi",
        translation_style="custom-v1",
        book_notes="Ghi chú B",
        source_document=source,
    )
    assert doc3.prompt_hash != doc2.prompt_hash
    assert len(batch_calls) == 3

    # Changing system_prompt_template invalidates cache
    settings_v3 = AppSettings(
        custom_translation_styles=[style_v2],
        system_prompt_template="Custom template {{target_lang}} {{style_prompt}} {{book_notes}} {{glossary}} items id",
    )
    doc4 = run_translation_pipeline(
        ws,
        settings_v3,
        target_lang="vi",
        translation_style="custom-v1",
        book_notes="Ghi chú B",
        source_document=source,
    )
    assert doc4.prompt_hash != doc3.prompt_hash
    assert len(batch_calls) == 4

    # Switching back to v1 reuses v1 batch cache cleanly (0 extra batch calls)
    doc1_again = run_translation_pipeline(
        ws,
        settings_v1,
        target_lang="vi",
        translation_style="custom-v1",
        book_notes="Ghi chú A",
        source_document=source,
    )
    assert doc1_again.prompt_hash == doc1.prompt_hash
    assert len(batch_calls) == 4


def test_preview_prompt_and_quick_test_endpoints(tmp_path: Path, monkeypatch) -> None:
    import kindle_export.server as srv
    import kindle_export.translator as translator

    _patch_settings_paths(tmp_path, monkeypatch)
    client = TestClient(srv.app)

    preview_res = client.post(
        "/api/settings/styles/preview-prompt",
        json={
            "style_id": "custom-test",
            "style_name": "Văn học cổ điển",
            "style_prompt": "Dùng từ Hán Việt vừa phải.",
            "examples": "Sample -> Ví dụ",
            "book_notes": "Nhân vật A gọi B là huynh.",
            "system_prompt_template": "Translate to {{target_lang}} only.",
        },
    )
    assert preview_res.status_code == 200
    preview_data = preview_res.json()
    assert "Translate to Vietnamese (Tiếng Việt) only." in preview_data["compiled_prompt"]
    assert len(preview_data["prompt_hash"]) == 16
    assert any(w["code"] == "missing_style_prompt" for w in preview_data["warnings"])

    empty_test = client.post(
        "/api/settings/styles/test",
        json={"sample_text": "   ", "target_lang": "vi"},
    )
    assert empty_test.status_code == 422

    class _FakeTestAdapter:
        def __init__(self, omit_second: bool = False) -> None:
            self.omit_second = omit_second

        def translate_batch(self, prompt: str, model: str = ""):
            items = [{"id": "test_1", "text": "Câu một đã dịch.", "table_rows": []}]
            if not self.omit_second:
                items.append({"id": "test_2", "text": "Câu hai đã dịch.", "table_rows": []})
            return items, 30, 12

    monkeypatch.setattr(
        translator, "build_ai_adapter", lambda *_: (_FakeTestAdapter(False), "openai")
    )
    ok_test = client.post(
        "/api/settings/styles/test",
        json={
            "sample_text": "First line.\nSecond line.",
            "target_lang": "vi",
            "style_name": "Thử nghiệm",
            "style_prompt": "Dịch ngắn gọn.",
        },
    )
    assert ok_test.status_code == 200
    ok_json = ok_test.json()
    assert ok_json["json_valid"] is True
    assert ok_json["missing_ids"] == []
    assert [it["translated"] for it in ok_json["items"]] == [
        "Câu một đã dịch.",
        "Câu hai đã dịch.",
    ]

    monkeypatch.setattr(
        translator, "build_ai_adapter", lambda *_: (_FakeTestAdapter(True), "openai")
    )
    bad_json_test = client.post(
        "/api/settings/styles/test",
        json={"sample_text": "First line.\nSecond line.", "target_lang": "vi"},
    )
    assert bad_json_test.status_code == 200
    bad_json = bad_json_test.json()
    assert bad_json["json_valid"] is False
    assert bad_json["missing_ids"] == ["test_2"]


def test_book_translation_endpoint_accepts_custom_style_and_persists_metadata(
    tmp_path: Path, monkeypatch
) -> None:
    import kindle_export.server as srv
    import kindle_export.translator as translator

    _, books_dir, _ = _patch_settings_paths(tmp_path, monkeypatch)
    save_settings(
        {
            "custom_translation_styles": [
                {
                    "id": "custom-essay",
                    "name": "Tiểu luận sắc sảo",
                    "style_prompt": "Câu văn gọn, lập luận rõ.",
                }
            ]
        }
    )

    ws = BookWorkspace(books_dir / "custom-style-book")
    ws.ensure_dirs()
    cover_buf = BytesIO()
    Image.new("RGB", (600, 800), (40, 60, 90)).save(cover_buf, format="PNG")
    save_cover_image(ws, cover_buf.getvalue())
    meta = ws.load_metadata()
    meta.title = "エッセイ集"
    meta.capture_complete = True
    meta.capture_start_verified = True
    ws.save_metadata(meta)

    blocks = [DocumentBlock(id="b1", type="paragraph", text="日本語の本文。")]
    merged = MergedDocument(
        book_id=ws.book_id,
        detected_language="ja",
        content_fingerprint=document_fingerprint(blocks),
        total_pages=1,
        blocks=blocks,
    )
    ws.save_source_version(merged, "markdown", "Markdown gốc", is_complete=True)
    source_version_id = ws.list_source_versions()[0]["source_version_id"]

    class _FakeTranslateAdapter:
        def translate_batch(self, prompt: str, model: str = ""):
            if '"id": "book-title"' in prompt:
                return [{"id": "book-title", "text": "Tuyển tập tiểu luận"}], 5, 2
            if "REPAIR" in prompt or "CANDIDATES" in prompt:
                return [], 0, 0
            return [{"id": "b1", "text": "Nội dung tiểu luận tiếng Việt."}], 20, 6

    monkeypatch.setattr(
        translator, "build_ai_adapter", lambda *_: (_FakeTranslateAdapter(), "openai")
    )

    client = TestClient(srv.app)
    res = client.post(
        f"/api/books/{ws.book_id}/translations",
        json={
            "target_lang": "vi",
            "translation_style": "custom-essay",
            "translation_notes": "Giữ nguyên thuật ngữ kinh tế.",
            "source_version_id": source_version_id,
        },
    )
    assert res.status_code == 200, res.text
    job_id = res.json()["job_id"]
    job = None
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed", "stopped"):
            break
        time.sleep(0.02)
    assert job and job["status"] == "completed", job

    saved_meta = ws.load_metadata()
    assert saved_meta.translation_style == "custom-essay"
    assert saved_meta.translation_notes == "Giữ nguyên thuật ngữ kinh tế."

    translated = TranslatedDocument.model_validate_json(
        ws.translated_doc_path("vi").read_text(encoding="utf-8")
    )
    assert translated.translation_style == "custom-essay"
    assert translated.resolved_translation_style == "custom-essay"
    assert translated.translation_style_name == "Tiểu luận sắc sảo"
    assert translated.translation_notes == "Giữ nguyên thuật ngữ kinh tế."
    assert len(translated.prompt_hash) == 16

    history = json.loads(ws.translation_history_path.read_text(encoding="utf-8"))
    assert history["versions"][-1]["translation_style_name"] == "Tiểu luận sắc sảo"
    assert history["versions"][-1]["prompt_hash"] == translated.prompt_hash


def test_static_ui_assets_disable_stale_caching() -> None:
    import kindle_export.server as srv
    from kindle_export.translator import LANGUAGE_NAMES

    assert set(LANGUAGE_NAMES.keys()) == {"vi", "en", "ja"}

    client = TestClient(srv.app)
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "no-store" in root_res.headers.get("cache-control", "")
    for removed_label in ("Tiếng Trung", "Tiếng Hàn", "Tiếng Pháp", "Tiếng Đức"):
        assert removed_label not in root_res.text

    js_res = client.get("/app.js")
    assert js_res.status_code == 200
    assert "no-store" in js_res.headers.get("cache-control", "")

    css_res = client.get("/styles.css")
    assert css_res.status_code == 200
    assert "no-store" in css_res.headers.get("cache-control", "")
