from __future__ import annotations

import json
import subprocess
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from kindle_export.ai_providers import ChatGPTSubAdapter, GeminiSubAdapter
from kindle_export.server import app


def _make_sample_image(path: Path) -> Path:
    img = Image.new("RGB", (400, 600), (255, 255, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")
    path.write_bytes(buf.getvalue())
    return path


def test_gemini_sub_adapter_ocr_and_translate(tmp_path: Path, monkeypatch) -> None:
    img_path = _make_sample_image(tmp_path / "page_0001.png")
    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, cwd=None, capture_output=True, text=True, timeout=180, check=False):
        captured_cmds.append(cmd)
        if "--image" not in cmd and "@" in str(cmd[2]):
            payload = {
                "status": "SUCCESS",
                "structured_output": {
                    "is_cover": False,
                    "detected_language": "ja",
                    "blocks": [
                        {
                            "type": "paragraph",
                            "level": 0,
                            "text": "沼に集まったカエルたち。",
                            "table_rows": [],
                            "bbox": [],
                        }
                    ],
                },
                "usage": {"input_tokens": 1200, "output_tokens": 45},
            }
        else:
            payload = {
                "status": "SUCCESS",
                "structured_output": {
                    "items": [
                        {
                            "id": "b00001",
                            "text": "Những chú ếch tụ họp quanh đầm.",
                            "table_rows": [],
                        }
                    ]
                },
                "usage": {"input_tokens": 300, "output_tokens": 30},
            }
        return subprocess.CompletedProcess(
            args=cmd, returncode=0, stdout=json.dumps(payload), stderr=""
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)

    adapter = GeminiSubAdapter(agy_bin="/usr/local/bin/agy")
    ocr_res, in_t, out_t = adapter.ocr_page(img_path, "OCR prompt", model="gemini-4-hydrogen-low")
    assert ocr_res.detected_language == "ja"
    assert ocr_res.blocks[0].text == "沼に集まったカエルたち。"
    assert in_t == 1200 and out_t == 45
    assert "--json-schema" in captured_cmds[0]
    assert "--output-format" in captured_cmds[0]

    tr_items, tr_in, tr_out = adapter.translate_batch("Translate prompt", model="gemini-4-hydrogen-low")
    assert len(tr_items) == 1
    assert tr_items[0]["text"] == "Những chú ếch tụ họp quanh đầm."
    assert tr_in == 300 and tr_out == 30


def test_chatgpt_sub_adapter_ocr_and_translate(tmp_path: Path, monkeypatch) -> None:
    img_path = _make_sample_image(tmp_path / "page_0001.png")
    captured_cmds: list[list[str]] = []
    captured_inputs: list[str | None] = []

    def _fake_run(cmd, input=None, cwd=None, capture_output=True, text=True, timeout=180, check=False):
        captured_cmds.append(cmd)
        captured_inputs.append(input)
        out_idx = cmd.index("-o") + 1
        out_path = Path(cmd[out_idx])
        if "--image" in cmd:
            out_data = {
                "is_cover": False,
                "detected_language": "ja",
                "blocks": [
                    {
                        "type": "heading",
                        "level": 1,
                        "text": "第一章",
                        "table_rows": [],
                        "bbox": [],
                    }
                ],
            }
        else:
            out_data = {
                "items": [{"id": "b00001", "text": "Chương 1", "table_rows": []}]
            }
        out_path.write_text(json.dumps(out_data, ensure_ascii=False), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    adapter = ChatGPTSubAdapter(codex_bin="/usr/local/bin/codex")
    ocr_res, in_t, out_t = adapter.ocr_page(img_path, "OCR prompt", model="")
    assert ocr_res.blocks[0].type == "heading"
    assert ocr_res.blocks[0].text == "第一章"
    assert in_t == 0 and out_t == 0

    cmd0 = captured_cmds[0]
    for flag in ("--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--output-schema", "--image"):
        assert flag in cmd0
    # Ensure `--` separates variadic `--image` from `-` and prompt is passed on stdin
    assert cmd0[-2:] == ["--", "-"]
    assert captured_inputs[0] == "OCR prompt"

    tr_items, _, _ = adapter.translate_batch("Translate prompt", model="")
    assert tr_items[0]["text"] == "Chương 1"
    assert captured_cmds[1][-2:] == ["--", "-"]
    assert captured_inputs[1] == "Translate prompt"


def test_settings_endpoint_reports_subscription_status() -> None:
    client = TestClient(app)
    resp = client.get("/api/settings")
    assert resp.status_code == 200
    data = resp.json()
    assert "has_gemini_sub" in data
    assert "has_chatgpt_sub" in data
    assert isinstance(data["has_gemini_sub"], bool)
    assert isinstance(data["has_chatgpt_sub"], bool)
