from __future__ import annotations

import base64
import json
import re
import selectors
import shutil
import subprocess
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

from .config import AppSettings
from .models import OCRBlock, PageOCRPayload


class AIError(RuntimeError):
    """Base AI provider error."""


class AIRefusalError(AIError):
    """Non-retryable content policy refusal."""


_MODEL_CATALOG_LOCK = threading.Lock()
_MODEL_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}


def _parse_gemini_models(output: str) -> list[dict[str, str]]:
    models: list[dict[str, str]] = []
    for line in output.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[a-zA-Z0-9._-]+", parts[0]):
            models.append({"id": parts[0], "name": parts[1], "default": "false"})
    return models


def _list_codex_models(codex_bin: str) -> list[dict[str, str]]:
    process = subprocess.Popen(
        [codex_bin, "app-server", "--listen", "stdio://"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    if not process.stdin or not process.stdout:
        process.kill()
        raise AIError("Không khởi chạy được Codex App Server.")

    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)

    def _send(message: dict[str, Any]) -> None:
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def _response_for(request_id: int) -> dict[str, Any]:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not selector.select(deadline - time.monotonic()):
                break
            line = process.stdout.readline()
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == request_id:
                return message
        raise AIError("Codex không phản hồi danh sách model trong thời gian chờ.")

    try:
        _send(
            {
                "method": "initialize",
                "id": 0,
                "params": {
                    "clientInfo": {
                        "name": "moneta",
                        "title": "Moneta",
                        "version": "1.0.0",
                    }
                },
            }
        )
        initialize_response = _response_for(0)
        if initialize_response.get("error"):
            raise AIError(str(initialize_response["error"].get("message") or "Codex khởi tạo thất bại."))
        _send({"method": "initialized"})
        _send({"method": "model/list", "id": 1, "params": {"limit": 100}})
        response = _response_for(1)
        if response.get("error"):
            raise AIError(str(response["error"].get("message") or "Codex không trả danh sách model."))
        entries = response.get("result", {}).get("data", [])
        return [
            {
                "id": str(entry["model"]),
                "name": str(entry.get("displayName") or entry["model"]),
                "default": "true" if entry.get("isDefault") else "false",
            }
            for entry in entries
            if entry.get("model")
        ]
    finally:
        selector.close()
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()


def list_available_models(provider: str, force_refresh: bool = False) -> list[dict[str, str]]:
    provider_name = (provider or "").strip().lower()
    if provider_name not in ("gemini_sub", "chatgpt_sub"):
        raise AIError("Danh sách model Subscribe không hỗ trợ provider này.")

    now = time.monotonic()
    with _MODEL_CATALOG_LOCK:
        cached = _MODEL_CATALOG_CACHE.get(provider_name)
        if cached and not force_refresh and now - cached[0] < 120:
            return list(cached[1])

    if provider_name == "gemini_sub":
        agy_bin = find_agy_bin()
        if not agy_bin:
            raise AIError("Không tìm thấy agy CLI. Cài Gemini / Antigravity rồi thử lại.")
        result = subprocess.run(
            [agy_bin, "models"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise AIError(f"Không tải được danh sách model Gemini: {detail[:400]}")
        models = _parse_gemini_models(result.stdout)
        if not models:
            raise AIError("Gemini không trả danh sách model.")
    else:
        codex_bin = find_codex_bin()
        if not codex_bin:
            raise AIError("Không tìm thấy Codex CLI. Cài hoặc mở ChatGPT rồi thử lại.")
        models = _list_codex_models(codex_bin)

    with _MODEL_CATALOG_LOCK:
        _MODEL_CATALOG_CACHE[provider_name] = (time.monotonic(), models)
    return list(models)


OCR_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_cover": {"type": "boolean"},
        "detected_language": {"type": "string"},
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["heading", "paragraph", "table", "illustration"],
                    },
                    "level": {"type": "integer"},
                    "text": {"type": "string"},
                    "table_rows": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                    "bbox": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["type", "level", "text", "table_rows", "bbox"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["is_cover", "detected_language", "blocks"],
    "additionalProperties": False,
}

TRANSLATION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                    "table_rows": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                },
                "required": ["id", "text", "table_rows"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

GLOSSARY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "target": {"type": "string"},
                    "category": {"type": "string"},
                },
                "required": ["source", "target", "category"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["entries"],
    "additionalProperties": False,
}


def prepare_image_jpeg_bytes(image_path: Path, max_dim: int = 1800) -> bytes:
    """Open screenshot safely, convert to RGB, resize preserving crisp Kanji strokes,
    and compress as 4:4:4 JPEG in memory."""
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        longest = max(w, h)
        if longest > max_dim:
            scale = max_dim / float(longest)
            new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
            rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=90, subsampling=0)
        return buf.getvalue()


def _supports_reasoning_none(model_name: str) -> bool:
    m = (model_name or "").lower().strip()
    return m.startswith(("gpt-6", "gpt-5"))


def _extract_openai_refusal(response: Any) -> str | None:
    direct = getattr(response, "refusal", None)
    if direct:
        return str(direct)
    for item in getattr(response, "output", []) or []:
        for content in getattr(item, "content", []) or []:
            if getattr(content, "type", "") == "refusal" or getattr(content, "refusal", None):
                return str(getattr(content, "refusal", "Model refused request"))
    return None


def _call_with_retries(fn, max_retries: int = 3):
    last_err: Exception | None = None
    for attempt in range(max_retries):
        try:
            return fn(attempt)
        except AIRefusalError:
            raise
        except Exception as exc:
            last_err = exc
            if attempt + 1 >= max_retries:
                break
            sleep_sec = (2**attempt) + (0.25 * attempt)
            time.sleep(sleep_sec)
    raise AIError(f"Thất bại sau {max_retries} lần thử: {last_err}") from last_err


class OpenAIClientAdapter:
    def __init__(self, api_key: str, base_url: str | None = None):
        if not api_key:
            raise AIError(
                "Chưa cấu hình OPENAI_API_KEY. Vui lòng nhập API Key trong mục Cài đặt."
            )
        from openai import OpenAI

        kwargs: dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self.client = OpenAI(**kwargs)

    def ocr_page(
        self, image_path: Path, prompt: str, model: str = "gpt-6-luna"
    ) -> tuple[PageOCRPayload, int, int]:
        jpeg_bytes = prepare_image_jpeg_bytes(image_path)
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        data_url = f"data:image/jpeg;base64,{b64}"

        def _attempt(attempt_idx: int):
            max_tokens = 8192 if attempt_idx == 0 else 16384
            req_kwargs: dict[str, Any] = {
                "model": model,
                "max_output_tokens": max_tokens,
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": prompt},
                            {
                                "type": "input_image",
                                "image_url": data_url,
                                "detail": "high",
                            },
                        ],
                    }
                ],
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "kindle_page_ocr",
                        "strict": True,
                        "schema": OCR_JSON_SCHEMA,
                    }
                },
            }
            if _supports_reasoning_none(model):
                req_kwargs["reasoning"] = {"effort": "none"}

            resp = self.client.responses.create(**req_kwargs)
            refusal = _extract_openai_refusal(resp)
            if refusal:
                raise AIRefusalError(f"OpenAI từ chối trang ({image_path.name}): {refusal}")

            if getattr(resp, "status", "completed") == "incomplete":
                reason = getattr(getattr(resp, "incomplete_details", None), "reason", "unknown")
                raise AIError(f"OpenAI trả về incomplete ({reason}) cho {image_path.name}")

            out_text = (getattr(resp, "output_text", "") or "").strip()
            if not out_text:
                raise AIError(f"OpenAI trả về output_text rỗng cho {image_path.name}")

            parsed_dict = json.loads(out_text)
            payload = PageOCRPayload.model_validate(parsed_dict)
            usage = getattr(resp, "usage", None)
            in_tok = int(getattr(usage, "input_tokens", 0) or 0)
            out_tok = int(getattr(usage, "output_tokens", 0) or 0)
            return payload, in_tok, out_tok

        return _call_with_retries(_attempt, max_retries=3)

    def _run_text_json(
        self,
        prompt: str,
        schema: dict[str, Any],
        schema_name: str,
        model: str = "gpt-6-luna",
    ) -> tuple[dict[str, Any], int, int]:
        def _attempt(attempt_idx: int):
            max_tokens = 8192 if attempt_idx == 0 else 16384
            req_kwargs: dict[str, Any] = {
                "model": model,
                "max_output_tokens": max_tokens,
                "input": [{"role": "user", "content": prompt}],
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "strict": True,
                        "schema": schema,
                    }
                },
            }
            if _supports_reasoning_none(model):
                req_kwargs["reasoning"] = {"effort": "none"}

            resp = self.client.responses.create(**req_kwargs)
            refusal = _extract_openai_refusal(resp)
            if refusal:
                raise AIRefusalError(f"OpenAI từ chối yêu cầu: {refusal}")

            if getattr(resp, "status", "completed") == "incomplete":
                reason = getattr(getattr(resp, "incomplete_details", None), "reason", "unknown")
                raise AIError(f"OpenAI trả về incomplete ({reason})")

            out_text = (getattr(resp, "output_text", "") or "").strip()
            if not out_text:
                raise AIError("OpenAI trả về output_text rỗng")

            data = json.loads(out_text)
            usage = getattr(resp, "usage", None)
            in_tok = int(getattr(usage, "input_tokens", 0) or 0)
            out_tok = int(getattr(usage, "output_tokens", 0) or 0)
            return data, in_tok, out_tok

        return _call_with_retries(_attempt, max_retries=3)

    def translate_batch(
        self, prompt: str, model: str = "gpt-6-luna"
    ) -> tuple[list[dict[str, Any]], int, int]:
        data, in_tok, out_tok = self._run_text_json(
            prompt=prompt,
            schema=TRANSLATION_JSON_SCHEMA,
            schema_name="kindle_batch_translation",
            model=model,
        )
        return data.get("items", []), in_tok, out_tok

    def extract_glossary(
        self, prompt: str, model: str = "gpt-6-luna"
    ) -> tuple[list[dict[str, str]], int, int]:
        data, in_tok, out_tok = self._run_text_json(
            prompt=prompt,
            schema=GLOSSARY_JSON_SCHEMA,
            schema_name="kindle_book_glossary",
            model=model,
        )
        return data.get("entries", []), in_tok, out_tok


class GeminiClientAdapter:
    def __init__(self, api_key: str):
        if not api_key:
            raise AIError(
                "Chưa cấu hình GEMINI_API_KEY. Vui lòng nhập API Key trong mục Cài đặt."
            )
        from google import genai

        self.client = genai.Client(api_key=api_key)

    def _safety_settings(self):
        from google.genai import types

        categories = [
            "HARM_CATEGORY_HARASSMENT",
            "HARM_CATEGORY_HATE_SPEECH",
            "HARM_CATEGORY_SEXUALLY_EXPLICIT",
            "HARM_CATEGORY_DANGEROUS_CONTENT",
        ]
        settings = []
        for cat in categories:
            try:
                settings.append(
                    types.SafetySetting(
                        category=cat,  # type: ignore[arg-type]
                        threshold="BLOCK_ONLY_HIGH",  # type: ignore[arg-type]
                    )
                )
            except Exception:
                pass
        return settings

    def ocr_page(
        self, image_path: Path, prompt: str, model: str = "gemini-3-flash-preview"
    ) -> tuple[PageOCRPayload, int, int]:
        from google.genai import types

        jpeg_bytes = prepare_image_jpeg_bytes(image_path)

        def _attempt(attempt_idx: int):
            max_tokens = 8192 if attempt_idx == 0 else 16384
            cfg = types.GenerateContentConfig(
                temperature=0.1,
                max_output_tokens=max_tokens,
                response_mime_type="application/json",
                response_json_schema=OCR_JSON_SCHEMA,
                safety_settings=self._safety_settings(),
            )
            resp = self.client.models.generate_content(
                model=model,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                ],
                config=cfg,
            )
            raw_text = (getattr(resp, "text", "") or "").strip()
            if not raw_text:
                raise AIError(f"Gemini trả về phản hồi rỗng cho {image_path.name}")
            parsed_dict = json.loads(raw_text)
            payload = PageOCRPayload.model_validate(parsed_dict)
            um = getattr(resp, "usage_metadata", None)
            in_tok = int(getattr(um, "prompt_token_count", 0) or 0)
            out_tok = int(getattr(um, "candidates_token_count", 0) or 0)
            return payload, in_tok, out_tok

        return _call_with_retries(_attempt, max_retries=3)

    def _run_text_json(
        self,
        prompt: str,
        schema: dict[str, Any],
        model: str = "gemini-3-flash-preview",
    ) -> tuple[dict[str, Any], int, int]:
        from google.genai import types

        def _attempt(attempt_idx: int):
            max_tokens = 8192 if attempt_idx == 0 else 16384
            cfg = types.GenerateContentConfig(
                temperature=0.2,
                max_output_tokens=max_tokens,
                response_mime_type="application/json",
                response_json_schema=schema,
                safety_settings=self._safety_settings(),
            )
            resp = self.client.models.generate_content(
                model=model,
                contents=prompt,
                config=cfg,
            )
            raw_text = (getattr(resp, "text", "") or "").strip()
            if not raw_text:
                raise AIError("Gemini trả về phản hồi rỗng")
            data = json.loads(raw_text)
            um = getattr(resp, "usage_metadata", None)
            in_tok = int(getattr(um, "prompt_token_count", 0) or 0)
            out_tok = int(getattr(um, "candidates_token_count", 0) or 0)
            return data, in_tok, out_tok

        return _call_with_retries(_attempt, max_retries=3)

    def translate_batch(
        self, prompt: str, model: str = "gemini-3-flash-preview"
    ) -> tuple[list[dict[str, Any]], int, int]:
        data, in_tok, out_tok = self._run_text_json(
            prompt=prompt, schema=TRANSLATION_JSON_SCHEMA, model=model
        )
        return data.get("items", []), in_tok, out_tok

    def extract_glossary(
        self, prompt: str, model: str = "gemini-3-flash-preview"
    ) -> tuple[list[dict[str, str]], int, int]:
        data, in_tok, out_tok = self._run_text_json(
            prompt=prompt, schema=GLOSSARY_JSON_SCHEMA, model=model
        )
        return data.get("entries", []), in_tok, out_tok


def find_agy_bin() -> str | None:
    candidates = [
        shutil.which("agy"),
        str(Path.home() / ".gemini/bin/agy"),
        "/Applications/Gemini.app/Contents/Helpers/agy",
        "/Applications/Antigravity.app/Contents/Helpers/agy",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def find_codex_bin() -> str | None:
    candidates = [
        shutil.which("codex"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
        "/opt/homebrew/bin/codex",
        "/usr/local/bin/codex",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def check_subscription_status() -> dict[str, Any]:
    agy_bin = find_agy_bin()
    codex_bin = find_codex_bin()
    has_gemini_sub = bool(agy_bin)
    has_chatgpt_sub = False
    if codex_bin:
        try:
            res = subprocess.run(
                [codex_bin, "login", "status"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            combined = f"{res.stdout or ''}\n{res.stderr or ''}".lower()
            has_chatgpt_sub = res.returncode == 0 and "logged in" in combined
        except Exception:
            has_chatgpt_sub = False
    return {
        "has_gemini_sub": has_gemini_sub,
        "has_chatgpt_sub": has_chatgpt_sub,
        "gemini_sub_bin": agy_bin or "",
        "chatgpt_sub_bin": codex_bin or "",
    }


def trigger_subscription_login(provider: str) -> dict[str, Any]:
    prov = (provider or "").strip().lower()
    if prov == "chatgpt_sub":
        codex_bin = find_codex_bin()
        if not codex_bin:
            raise AIError(
                "Không tìm thấy Codex CLI (hoặc ChatGPT.app) trên máy để đăng nhập ChatGPT."
            )
        subprocess.Popen(
            [codex_bin, "login"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {
            "ok": True,
            "provider": "chatgpt_sub",
            "message": "Đã mở cửa sổ trình duyệt Sign in with ChatGPT. Hãy hoàn tất đăng nhập rồi làm mới trang.",
        }
    if prov == "gemini_sub":
        if Path("/Applications/Gemini.app").exists():
            subprocess.Popen(["open", "-a", "Gemini"])
            return {
                "ok": True,
                "provider": "gemini_sub",
                "message": "Đã mở ứng dụng Gemini / Antigravity để kiểm tra phiên đăng nhập Google.",
            }
        agy_bin = find_agy_bin()
        if agy_bin:
            subprocess.Popen(["open", "-a", "Terminal", agy_bin])
            return {
                "ok": True,
                "provider": "gemini_sub",
                "message": "Đã mở Terminal chạy agy CLI để đăng nhập Google.",
            }
        raise AIError("Không tìm thấy Antigravity/Gemini CLI (agy) trên máy.")
    raise AIError(f"Không hỗ trợ đăng nhập Subscribe cho provider '{provider}'.")


def _extract_json_from_cli_stdout(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        raise AIError("CLI không trả về dữ liệu stdout.")
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    for line in reversed(text.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            parsed = json.loads(s)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    raise AIError(f"Không parse được JSON từ đầu ra CLI: {text[:300]}")


class GeminiSubAdapter:
    """Uses official Antigravity/Gemini `agy` CLI authenticated via Google subscription."""

    def __init__(self, agy_bin: str | None = None):
        resolved = agy_bin or find_agy_bin()
        if not resolved:
            raise AIError(
                "Không tìm thấy `agy` CLI cho gói Gemini Subscribe. "
                "Vui lòng cài Antigravity/Gemini App hoặc chuyển sang dùng API Key."
            )
        self.agy_bin = resolved

    def _run_agy_structured(
        self,
        prompt: str,
        schema: dict[str, Any],
        model: str = "gemini-4-hydrogen-low",
        image_jpeg: bytes | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        def _attempt(_attempt_idx: int):
            with tempfile.TemporaryDirectory(prefix="ke_agy_") as tmp_dir:
                tmp_path = Path(tmp_dir)
                full_prompt = prompt
                if image_jpeg is not None:
                    img_file = tmp_path / "page.jpg"
                    img_file.write_bytes(image_jpeg)
                    full_prompt = f"@{img_file}\n\n{prompt}"

                cmd = [
                    self.agy_bin,
                    "-p",
                    full_prompt,
                    "--add-dir",
                    str(tmp_path),
                    "--disable-slash-commands",
                    "--model",
                    (model or "gemini-4-hydrogen-low").strip(),
                    "--json-schema",
                    json.dumps(schema, ensure_ascii=False),
                    "--output-format",
                    "json",
                ]
                res = subprocess.run(
                    cmd,
                    cwd=str(tmp_path),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or "").strip()
                    raise AIError(f"Gemini Subscribe (agy) lỗi: {err[:500]}")

                outer = _extract_json_from_cli_stdout(res.stdout)
                if str(outer.get("status", "")).upper() in ("ERROR", "FAILED"):
                    raise AIError(f"Gemini Subscribe (agy) thất bại: {outer}")

                structured = outer.get("structured_output")
                if not isinstance(structured, dict):
                    resp_raw = str(outer.get("response") or "").strip()
                    if not resp_raw:
                        raise AIError("Gemini Subscribe (agy) trả về kết quả rỗng.")
                    structured = json.loads(resp_raw)

                usage = outer.get("usage") or {}
                in_tok = int(usage.get("input_tokens") or 0)
                out_tok = int(usage.get("output_tokens") or 0)
                return structured, in_tok, out_tok

        return _call_with_retries(_attempt, max_retries=3)

    def ocr_page(
        self, image_path: Path, prompt: str, model: str = "gemini-4-hydrogen-low"
    ) -> tuple[PageOCRPayload, int, int]:
        jpeg_bytes = prepare_image_jpeg_bytes(image_path)
        data, in_tok, out_tok = self._run_agy_structured(
            prompt=prompt,
            schema=OCR_JSON_SCHEMA,
            model=model or "gemini-4-hydrogen-low",
            image_jpeg=jpeg_bytes,
        )
        return PageOCRPayload.model_validate(data), in_tok, out_tok

    def translate_batch(
        self, prompt: str, model: str = "gemini-4-hydrogen-low"
    ) -> tuple[list[dict[str, Any]], int, int]:
        data, in_tok, out_tok = self._run_agy_structured(
            prompt=prompt,
            schema=TRANSLATION_JSON_SCHEMA,
            model=model or "gemini-4-hydrogen-low",
            image_jpeg=None,
        )
        return data.get("items", []), in_tok, out_tok

    def extract_glossary(
        self, prompt: str, model: str = "gemini-4-hydrogen-low"
    ) -> tuple[list[dict[str, str]], int, int]:
        data, in_tok, out_tok = self._run_agy_structured(
            prompt=prompt,
            schema=GLOSSARY_JSON_SCHEMA,
            model=model or "gemini-4-hydrogen-low",
            image_jpeg=None,
        )
        return data.get("entries", []), in_tok, out_tok


class ChatGPTSubAdapter:
    """Uses official Codex CLI (`codex exec`) authenticated via Sign in with ChatGPT."""

    def __init__(self, codex_bin: str | None = None):
        resolved = codex_bin or find_codex_bin()
        if not resolved:
            raise AIError(
                "Không tìm thấy Codex CLI (`codex`) hoặc ChatGPT.app cho gói ChatGPT Subscribe."
            )
        self.codex_bin = resolved

    def _run_codex_structured(
        self,
        prompt: str,
        schema: dict[str, Any],
        model: str = "",
        image_jpeg: bytes | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        def _attempt(_attempt_idx: int):
            with tempfile.TemporaryDirectory(prefix="ke_codex_") as tmp_dir:
                tmp_path = Path(tmp_dir)
                schema_file = tmp_path / "schema.json"
                out_file = tmp_path / "out.json"
                schema_file.write_text(
                    json.dumps(schema, ensure_ascii=False), encoding="utf-8"
                )

                cmd = [
                    self.codex_bin,
                    "exec",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only",
                    "--ignore-user-config",
                    "-c",
                    'model_reasoning_effort="low"',
                    "--output-schema",
                    str(schema_file),
                    "-o",
                    str(out_file),
                ]
                if image_jpeg is not None:
                    img_file = tmp_path / "page.jpg"
                    img_file.write_bytes(image_jpeg)
                    cmd.extend(["--image", str(img_file)])
                if model and model.strip() and model.strip().lower() not in ("auto", "default"):
                    cmd.extend(["-m", model.strip()])
                # `--` terminates variadic `--image <FILE>...`; `-` reads prompt cleanly from stdin.
                cmd.extend(["--", "-"])

                res = subprocess.run(
                    cmd,
                    input=prompt,
                    cwd=str(tmp_path),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                if res.returncode != 0 or not out_file.exists():
                    err = (res.stderr or res.stdout or "").strip()
                    low = err.lower()
                    if any(k in low for k in ("not logged in", "unauthorized", "login", "authentication")):
                        raise AIRefusalError(
                            "Chưa đăng nhập ChatGPT trong Codex. Hãy vào Cài đặt -> bấm 'Đăng nhập ChatGPT' trước."
                        )
                    if any(k in low for k in ("usage limit", "insufficient_quota", "billing", "no prompt provided")):
                        raise AIRefusalError(f"ChatGPT Subscribe (codex) lỗi hệ thống: {err[:500]}")
                    raise AIError(f"ChatGPT Subscribe (codex) lỗi: {err[:500]}")

                raw_out = out_file.read_text(encoding="utf-8").strip()
                if not raw_out:
                    raise AIError("ChatGPT Subscribe (codex) trả về kết quả rỗng.")
                return json.loads(raw_out), 0, 0

        return _call_with_retries(_attempt, max_retries=3)

    def ocr_page(
        self, image_path: Path, prompt: str, model: str = ""
    ) -> tuple[PageOCRPayload, int, int]:
        jpeg_bytes = prepare_image_jpeg_bytes(image_path)
        data, in_tok, out_tok = self._run_codex_structured(
            prompt=prompt,
            schema=OCR_JSON_SCHEMA,
            model=model,
            image_jpeg=jpeg_bytes,
        )
        return PageOCRPayload.model_validate(data), in_tok, out_tok

    def translate_batch(
        self, prompt: str, model: str = ""
    ) -> tuple[list[dict[str, Any]], int, int]:
        data, in_tok, out_tok = self._run_codex_structured(
            prompt=prompt,
            schema=TRANSLATION_JSON_SCHEMA,
            model=model,
            image_jpeg=None,
        )
        return data.get("items", []), in_tok, out_tok

    def extract_glossary(
        self, prompt: str, model: str = ""
    ) -> tuple[list[dict[str, str]], int, int]:
        data, in_tok, out_tok = self._run_codex_structured(
            prompt=prompt,
            schema=GLOSSARY_JSON_SCHEMA,
            model=model,
            image_jpeg=None,
        )
        return data.get("entries", []), in_tok, out_tok


def build_ai_adapter(
    settings: AppSettings, provider_override: str | None = None
) -> tuple[
    OpenAIClientAdapter | GeminiClientAdapter | GeminiSubAdapter | ChatGPTSubAdapter,
    str,
]:
    provider = (provider_override or settings.provider or "gemini_sub").lower().strip()
    if provider == "gemini_sub":
        return GeminiSubAdapter(), "gemini_sub"
    if provider == "chatgpt_sub":
        return ChatGPTSubAdapter(), "chatgpt_sub"
    if provider == "gemini":
        return GeminiClientAdapter(settings.effective_gemini_key()), "gemini"
    return (
        OpenAIClientAdapter(
            settings.effective_openai_key(), settings.effective_openai_base_url()
        ),
        "openai",
    )
