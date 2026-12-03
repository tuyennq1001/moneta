from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

from .config import BOOKS_DIR
from .capture_validation import validate_capture_files
from .epub_source import parse_epub_source
from .models import BookMetadata, MergedDocument, TranslatedDocument, utc_now_iso

_BATCH_TOTAL_CACHE: dict[tuple[str, float], int] = {}
_SOURCE_VERSION_LOCK = threading.Lock()
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}

_LANG_NAME_TO_CODE = {
    "japanese": "ja",
    "vietnamese": "vi",
    "english": "en",
}


def _history_timestamp(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _normalize_lang_code(raw: str) -> str:
    c = (raw or "").strip().lower().replace("_", "-")
    if not c:
        return ""
    if c in _LANG_NAME_TO_CODE:
        return _LANG_NAME_TO_CODE[c]
    primary = c.split("-")[0]
    if re.fullmatch(r"[a-z]{2,3}", primary):
        return primary
    return ""


def slugify(text: str, fallback: str = "book") -> str:
    normalized = unicodedata.normalize("NFKC", text or "").strip().lower()
    # Keep word chars (including Unicode letters/Kanji/Vietnamese) or ASCII slug?
    # For filesystem IDs, use safe ASCII + short hash if non-ASCII
    ascii_part = (
        unicodedata.normalize("NFKD", normalized)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_part).strip("-")
    if not slug:
        digest = hashlib.sha1((text or fallback).encode("utf-8")).hexdigest()[:8]
        return f"{fallback}-{digest}"
    return slug[:48]


def natural_sort_key(path_or_name: Path | str) -> list[int | str]:
    name = path_or_name.name if isinstance(path_or_name, Path) else str(path_or_name)
    return [
        int(tok) if tok.isdigit() else tok.lower()
        for tok in re.split(r"(\d+)", name)
    ]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tid = threading.get_ident()
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{tid}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(path: Path, payload: Any) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write_bytes(path, raw)


def save_cover_image(workspace: "BookWorkspace", image_bytes: bytes) -> Path:
    """Validate and normalize a user- or Kindle-provided cover image."""
    with Image.open(BytesIO(image_bytes)) as image:
        image.verify()
    with Image.open(BytesIO(image_bytes)) as image:
        image = image.convert("RGB")
        image.thumbnail((1800, 2400), Image.Resampling.LANCZOS)
        buf = BytesIO()
        image.save(buf, format="JPEG", quality=90, optimize=True)
    output_path = workspace.assets_dir / "custom_cover.jpg"
    atomic_write_bytes(output_path, buf.getvalue())
    return output_path


def document_fingerprint(blocks: list[Any]) -> str:
    payload = [
        (
            block.id,
            block.type,
            block.level,
            block.text,
            block.table_rows,
            block.image_rel_path,
            block.source_pages,
        )
        for block in blocks
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def crop_content_region(
    img: Image.Image,
    top_ratio: float = 0.12,
    bottom_ratio: float = 0.12,
    side_ratio: float = 0.08,
) -> Image.Image:
    """Crop central reading region to exclude macOS/browser bars, Kindle headers,
    bottom reading progress, and side hover chevrons."""
    w, h = img.size
    left = int(w * side_ratio)
    right = max(left + 1, int(w * (1.0 - side_ratio)))
    top = int(h * top_ratio)
    bottom = max(top + 1, int(h * (1.0 - bottom_ratio)))
    return img.crop((left, top, right, bottom))


SIGNATURE_SIZE = (64, 64)
NEAR_DUP_MAX_DIFF = 16
NEAR_DUP_MEAN_DIFF = 0.1


def signatures_match(a: bytes | None, b: bytes | None) -> bool:
    """Tolerant page comparison: Kindle may shift 1-8 pixels between renders."""
    if not a or not b or len(a) != len(b):
        return False
    diffs = [abs(x - y) for x, y in zip(a, b)]
    return max(diffs) <= NEAR_DUP_MAX_DIFF and sum(diffs) / len(diffs) <= NEAR_DUP_MEAN_DIFF


NEAR_DUP_MAX_PIXELS = 12
NEAR_DUP_PIXEL_DELTA = 32


def near_duplicate_images(a: bytes | Path, b: bytes | Path) -> bool:
    """Full-resolution check: at most a handful of pixels may differ."""
    def _load(src: bytes | Path) -> Image.Image:
        img = Image.open(BytesIO(src) if isinstance(src, (bytes, bytearray)) else src)
        with img:
            return crop_content_region(img.convert("RGB")).convert("L")

    try:
        ga, gb = _load(a), _load(b)
    except Exception:
        return False
    if ga.size != gb.size:
        return False
    hist = ImageChops.difference(ga, gb).histogram()
    return sum(hist[NEAR_DUP_PIXEL_DELTA + 1 :]) <= NEAR_DUP_MAX_PIXELS


def analyze_page_image(image_bytes_or_path: bytes | Path) -> dict[str, Any]:
    """Compute MD5 on central content region and detect DRM black/blank screens."""
    if isinstance(image_bytes_or_path, (bytes, bytearray)):
        ctx = Image.open(BytesIO(image_bytes_or_path))
    else:
        ctx = Image.open(image_bytes_or_path)

    with ctx as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        cropped = crop_content_region(rgb)
        gray = cropped.convert("L")
        stat = ImageStat.Stat(gray)
        min_v, max_v = stat.extrema[0]
        mean_v = float(stat.mean[0])
        stddev_v = float(stat.stddev[0])

        # Solid black or uniform blank frame check
        is_blank_or_black = (max_v - min_v < 6) or (stddev_v < 1.5 and (mean_v < 12 or mean_v > 252))
        is_black_drm = (max_v < 15) or (mean_v < 10 and stddev_v < 3.0)

        md5_hash = hashlib.md5(cropped.tobytes()).hexdigest()
        signature = gray.resize(SIGNATURE_SIZE, Image.Resampling.BOX).tobytes()
        return {
            "signature": signature,
            "width": w,
            "height": h,
            "md5": md5_hash,
            "mean_luma": round(mean_v, 2),
            "stddev_luma": round(stddev_v, 2),
            "is_black_drm": is_black_drm,
            "is_uniform_blank": is_blank_or_black,
        }


class BookWorkspace:
    def __init__(self, book_dir: Path):
        self.root = book_dir.resolve()
        self.book_id = self.root.name
        self.meta_path = self.root / "book.json"
        self.pages_dir = self.root / "pages"
        self.cache_dir = self.root / "cache"
        self.ocr_cache_dir = self.cache_dir / "ocr"
        self.merged_path = self.cache_dir / "merged.json"
        self.assets_dir = self.root / "assets"
        self.exports_dir = self.root / "exports"

    def ensure_dirs(self) -> None:
        for d in (
            self.root,
            self.pages_dir,
            self.ocr_cache_dir,
            self.assets_dir,
            self.exports_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def load_metadata(self) -> BookMetadata:
        if self.meta_path.exists():
            try:
                raw = json.loads(self.meta_path.read_text(encoding="utf-8"))
                return BookMetadata.model_validate(raw)
            except Exception:
                pass
        meta = BookMetadata(book_id=self.book_id, title=self.book_id)
        self.save_metadata(meta)
        return meta

    def save_metadata(self, meta: BookMetadata) -> BookMetadata:
        self.ensure_dirs()
        meta.updated_at = utc_now_iso()
        atomic_write_json(self.meta_path, meta.model_dump())
        return meta

    def list_pages(self) -> list[Path]:
        if not self.pages_dir.exists():
            return []
        files = [
            p
            for p in self.pages_dir.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and not p.name.startswith(".")
        ]
        return sorted(files, key=natural_sort_key)

    def next_page_index(self) -> int:
        pages = self.list_pages()
        if not pages:
            return 1
        nums = []
        for p in pages:
            m = re.search(r"(\d+)", p.stem)
            if m:
                nums.append(int(m.group(1)))
        return (max(nums) + 1) if nums else (len(pages) + 1)

    def ocr_cache_path(self, page_path: Path) -> Path:
        return self.ocr_cache_dir / f"{page_path.stem}.json"

    def summarize_ocr_models(self) -> dict[str, Any]:
        if not self.ocr_cache_dir.is_dir():
            return {"provider": "", "model": "", "models": []}
        provider_counts: Counter[str] = Counter()
        model_counts: Counter[str] = Counter()
        for path in sorted(self.ocr_cache_dir.glob("*.json"), key=natural_sort_key):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(raw, dict):
                continue
            provider = str(raw.get("provider") or "").strip()
            model = str(raw.get("model") or "").strip()
            if provider:
                provider_counts[provider] += 1
            if model:
                model_counts[model] += 1
        models = [model for model, _ in model_counts.most_common()]
        primary_provider = provider_counts.most_common(1)[0][0] if provider_counts else ""
        return {
            "provider": primary_provider,
            "model": ", ".join(models),
            "models": models,
        }

    def translation_cache_dir(self, target_lang: str) -> Path:
        safe_lang = re.sub(r"[^a-zA-Z0-9_-]", "", target_lang.lower()) or "vi"
        d = self.cache_dir / f"translate_{safe_lang}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def translated_doc_path(self, target_lang: str) -> Path:
        safe_lang = re.sub(r"[^a-zA-Z0-9_-]", "", target_lang.lower()) or "vi"
        return self.cache_dir / f"translated_{safe_lang}.json"

    @property
    def translation_history_path(self) -> Path:
        return self.cache_dir / "translation_history.json"

    @property
    def translation_runs_path(self) -> Path:
        return self.cache_dir / "translation_runs.json"

    def translation_run_document_path(self, translation_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", translation_id) or "translation"
        return self.cache_dir / "translation_runs" / safe_id / "translated.json"

    def translation_run_batches_dir(self, translation_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", translation_id) or "translation"
        return self.cache_dir / "translation_runs" / safe_id / "batches"

    def translation_run_title_path(self, translation_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", translation_id) or "translation"
        return self.cache_dir / "translation_runs" / safe_id / "title.json"

    def translation_version_document_path(self, target_lang: str, translation_id: str) -> Path:
        safe_lang = re.sub(r"[^a-zA-Z0-9_-]", "", target_lang.lower()) or "vi"
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", translation_id) or "translation"
        return self.cache_dir / "translation_versions" / safe_lang / f"{safe_id}.json"

    @property
    def source_versions_dir(self) -> Path:
        return self.cache_dir / "source_versions"

    @property
    def source_versions_index_path(self) -> Path:
        return self.source_versions_dir / "index.json"

    def source_version_document_path(self, source_version_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", source_version_id)
        if not safe_id or safe_id != source_version_id:
            raise ValueError("Mã phiên bản nguồn không hợp lệ.")
        return self.source_versions_dir / f"{safe_id}.json"

    def _source_version_index(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.source_versions_index_path.read_text(encoding="utf-8"))
            versions = data.get("versions", []) if isinstance(data, dict) else []
            return [entry for entry in versions if isinstance(entry, dict)]
        except Exception:
            return []

    def save_source_version(
        self,
        document: MergedDocument,
        source_format: str,
        label: str,
        source_version_id: str | None = None,
        is_complete: bool = False,
        artifact_filename: str = "",
        artifact_updated_at: float = 0.0,
    ) -> dict[str, Any]:
        if source_format not in {"ocr", "markdown", "epub"}:
            raise ValueError("Định dạng nguồn không được hỗ trợ.")
        fingerprint = document_fingerprint(document.blocks)
        version_id = source_version_id or (
            f"ocr-{fingerprint[:16]}"
            if source_format == "ocr"
            else f"{source_format[:2]}-{uuid.uuid4().hex[:12]}"
        )
        path = self.source_version_document_path(version_id)
        with _SOURCE_VERSION_LOCK:
            versions = self._source_version_index()
            existing = next(
                (entry for entry in versions if entry.get("source_version_id") == version_id),
                None,
            )
            if not path.is_file():
                saved_document = document.model_copy(
                    update={
                        "content_fingerprint": fingerprint,
                        "source_version_id": version_id,
                        "source_label": label,
                        "source_format": source_format,
                    }
                )
                atomic_write_json(path, saved_document.model_dump())
            else:
                try:
                    saved_document = MergedDocument.model_validate(
                        json.loads(path.read_text(encoding="utf-8"))
                    )
                    if source_format == "epub" and (
                        saved_document.source_format != source_format
                        or saved_document.source_label != label
                    ):
                        saved_document = saved_document.model_copy(
                            update={
                                "source_version_id": version_id,
                                "source_label": label,
                                "source_format": source_format,
                            }
                        )
                        atomic_write_json(path, saved_document.model_dump())
                except Exception:
                    pass
            changed = existing is None
            info = existing or {
                "source_version_id": version_id,
                "label": label,
                "source_format": source_format,
                "language": _normalize_lang_code(document.detected_language)
                or document.detected_language,
                "created_at": utc_now_iso(),
                "content_fingerprint": fingerprint,
                "block_count": len(document.blocks),
                "total_pages": document.total_pages,
                "is_complete": source_format in {"markdown", "epub"} or is_complete,
            }
            if source_format == "epub" and info.get("label") != label:
                info["label"] = label
                changed = True
            if artifact_filename and info.get("artifact_filename") != artifact_filename:
                info["artifact_filename"] = artifact_filename
                changed = True
            if artifact_updated_at and info.get("artifact_updated_at") != artifact_updated_at:
                info["artifact_updated_at"] = artifact_updated_at
                changed = True
            if existing is not None and (
                source_format in {"markdown", "epub"} or is_complete
            ):
                if not existing.get("is_complete"):
                    info["is_complete"] = True
                    changed = True
            if changed:
                if existing is None:
                    versions.append(info)
                atomic_write_json(self.source_versions_index_path, {"versions": versions})
        return dict(info)

    def _register_original_epub_source(self, epub_path: Path) -> dict[str, Any] | None:
        manifest_path = epub_path.with_suffix(".json")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                manifest = {}
        except Exception:
            manifest = {}

        existing_id = str(manifest.get("source_version_id") or "")
        if manifest.get("source_format") == "epub" and existing_id:
            try:
                source_path = self.source_version_document_path(existing_id)
                if source_path.is_file():
                    indexed = next(
                        (
                            entry
                            for entry in self._source_version_index()
                            if entry.get("source_version_id") == existing_id
                        ),
                        None,
                    )
                    if indexed:
                        document = self.load_source_version(existing_id)
                        return self.save_source_version(
                            document,
                            "epub",
                            f"Bản gốc EPUB · {epub_path.name}",
                            source_version_id=existing_id,
                            is_complete=True,
                            artifact_filename=epub_path.name,
                            artifact_updated_at=epub_path.stat().st_mtime,
                        )
            except ValueError:
                pass

        document: MergedDocument | None = None
        expected_fingerprint = str(manifest.get("source_fingerprint") or "")
        old_source_id = str(manifest.get("source_version_id") or "")
        if expected_fingerprint and old_source_id:
            try:
                candidate = self.load_source_version(old_source_id)
                if document_fingerprint(candidate.blocks) == expected_fingerprint:
                    document = candidate
            except Exception:
                pass
        if document is None and expected_fingerprint and self.merged_path.is_file():
            try:
                candidate = MergedDocument.model_validate(
                    json.loads(self.merged_path.read_text(encoding="utf-8"))
                )
                if document_fingerprint(candidate.blocks) == expected_fingerprint:
                    document = candidate
            except Exception:
                pass
        if document is None:
            try:
                document = parse_epub_source(
                    epub_path,
                    book_id=self.book_id,
                    assets_dir=self.assets_dir,
                    workspace_root=self.root,
                    language_hint=str(manifest.get("language") or ""),
                    total_pages=len(self.list_pages()),
                )
            except Exception:
                return None

        artifact_hash = hashlib.sha256(epub_path.read_bytes()).hexdigest()
        source_version_id = f"epub-{artifact_hash[:20]}"
        label = f"Bản gốc EPUB · {epub_path.name}"
        document = document.model_copy(
            update={
                "source_version_id": source_version_id,
                "source_label": label,
                "source_format": "epub",
            }
        )
        info = self.save_source_version(
            document,
            "epub",
            label,
            source_version_id=source_version_id,
            is_complete=True,
            artifact_filename=epub_path.name,
            artifact_updated_at=epub_path.stat().st_mtime,
        )
        manifest.update(
            {
                "source_version_id": source_version_id,
                "source_format": "epub",
                "source_document_fingerprint": document_fingerprint(document.blocks),
            }
        )
        atomic_write_json(manifest_path, manifest)
        return info

    def load_source_version(self, source_version_id: str) -> MergedDocument:
        path = self.source_version_document_path(source_version_id)
        if not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy phiên bản nguồn '{source_version_id}'.")
        return MergedDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))

    def list_source_versions(self) -> list[dict[str, Any]]:
        if self.merged_path.is_file():
            try:
                current = MergedDocument.model_validate(
                    json.loads(self.merged_path.read_text(encoding="utf-8"))
                )
                fingerprint = document_fingerprint(current.blocks)
                current_id = f"ocr-{fingerprint[:16]}"
                page_count = len(self.list_pages())
                meta = self.load_metadata()
                current_complete = bool(
                    meta.capture_complete
                    and page_count > 0
                    and current.total_pages >= page_count
                )
                if meta.source_type == "autopilot":
                    validation = validate_capture_files(
                        self.merged_path, self.cache_dir / "publisher_meta.json"
                    )
                    validation_status = str(validation.get("status") or "unknown")
                    current_complete = current_complete and validation_status != "incomplete" and bool(
                        meta.capture_start_verified or validation_status == "verified"
                    )
                self.save_source_version(
                    current,
                    "ocr",
                    "OCR hiện tại",
                    current_id,
                    is_complete=current_complete,
                )
            except Exception:
                current_id = ""
        else:
            current_id = ""

        original_epubs = sorted(
            (
                path
                for path in self.exports_dir.glob("*.epub")
                if re.search(
                    r"_original(?:-[a-z]{2,3})?(?:-confirmed-[a-z0-9]+)?$",
                    path.stem,
                    re.IGNORECASE,
                )
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        ) if self.exports_dir.exists() else []
        for original_epub in original_epubs:
            self._register_original_epub_source(original_epub)
        if original_epubs:
            try:
                latest_manifest = json.loads(
                    original_epubs[0].with_suffix(".json").read_text(encoding="utf-8")
                )
                latest_id = str(latest_manifest.get("source_version_id") or "")
                if latest_id:
                    current_id = latest_id
            except Exception:
                pass

        records = self._source_version_index()
        available: list[dict[str, Any]] = []
        for entry in records:
            version_id = str(entry.get("source_version_id") or "")
            if not version_id:
                continue
            try:
                if not self.source_version_document_path(version_id).is_file():
                    continue
            except ValueError:
                continue
            available.append(
                {
                    **entry,
                    "is_current": version_id == current_id,
                    "is_complete": entry.get("source_format") == "markdown"
                    or entry.get("source_format") == "epub"
                    or bool(entry.get("is_complete")),
                }
            )
        return sorted(available, key=lambda entry: _history_timestamp(entry.get("created_at")), reverse=True)

    def cover_path(self) -> Path | None:
        custom_cover = self.assets_dir / "custom_cover.jpg"
        if custom_cover.is_file():
            return custom_cover
        if self.merged_path.is_file():
            try:
                raw = json.loads(self.merged_path.read_text(encoding="utf-8"))
                rel_path = str(raw.get("cover_rel_path") or "").strip()
                cover = self.root / rel_path if rel_path else None
                if cover and cover.is_file():
                    return cover
            except Exception:
                pass
        return None

    def export_is_current(
        self,
        epub_path: Path,
        source_fingerprint: str,
        cover_fingerprint: str,
        edition_fingerprint: str,
        mode: str,
        language: str,
    ) -> bool:
        manifest_path = epub_path.with_suffix(".json")
        if not manifest_path.is_file():
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            return all(
                manifest.get(key) == expected
                for key, expected in (
                    ("source_fingerprint", source_fingerprint),
                    ("cover_fingerprint", cover_fingerprint),
                    ("edition_fingerprint", edition_fingerprint),
                    ("mode", mode),
                    ("language", language),
                )
            )
        except Exception:
            return False

    def clear_pages_and_cache(self) -> None:
        self.archive_ocr_by_md5()
        cover_backups: dict[str, Path] = {}
        for filename in ("custom_cover.jpg", "cover.jpg"):
            cover_path = self.assets_dir / filename
            if cover_path.is_file():
                backup_path = self.cache_dir / f"_{filename}"
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cover_path, backup_path)
                cover_backups[filename] = backup_path
        for folder in (self.pages_dir, self.ocr_cache_dir, self.assets_dir):
            if folder.exists():
                shutil.rmtree(folder)
        if self.merged_path.exists():
            try:
                self.merged_path.unlink()
            except OSError:
                pass
        if self.cache_dir.exists():
            for tr_dir in self.cache_dir.glob("translate_*"):
                if tr_dir.is_dir():
                    shutil.rmtree(tr_dir, ignore_errors=True)
            for tr_file in self.cache_dir.glob("translated_*.json"):
                try:
                    tr_file.unlink()
                except OSError:
                    pass
        self.ensure_dirs()
        for filename, backup_path in cover_backups.items():
            atomic_write_bytes(self.assets_dir / filename, backup_path.read_bytes())
            backup_path.unlink()

    def backup_existing_pages(self) -> Path | None:
        pages = self.list_pages()
        if not pages:
            return None
        backup_dir = self.cache_dir / "_pages_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        backup_dir.mkdir(parents=True, exist_ok=True)
        for p in pages:
            shutil.copy2(p, backup_dir / p.name)
        return backup_dir

    def backup_capture_state(self) -> Path:
        """Keep the current capture and OCR snapshot while a full recapture is staged."""
        backup_dir = self.cache_dir / "_capture_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        backup_dir.mkdir(parents=True, exist_ok=True)
        for source in (self.pages_dir, self.ocr_cache_dir, self.assets_dir):
            if source.is_dir():
                shutil.copytree(source, backup_dir / source.name)
        for source in (self.merged_path, self.meta_path):
            if source.is_file():
                shutil.copy2(source, backup_dir / source.name)
        return backup_dir

    def restore_capture_state_backup(self) -> bool:
        backup_dir = self.cache_dir / "_capture_backup"
        if not backup_dir.is_dir():
            return False
        for name in ("pages", "ocr", "assets"):
            current = self.root / name if name != "ocr" else self.ocr_cache_dir
            saved = backup_dir / name
            if current.exists():
                shutil.rmtree(current, ignore_errors=True)
            if saved.is_dir():
                current.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(saved, current)
        for name, current in (("merged.json", self.merged_path), ("book.json", self.meta_path)):
            saved = backup_dir / name
            if current.exists():
                current.unlink()
            if saved.is_file():
                shutil.copy2(saved, current)
        shutil.rmtree(backup_dir, ignore_errors=True)
        return True

    def cleanup_capture_state_backup(self) -> None:
        backup_dir = self.cache_dir / "_capture_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)

    def restore_pages_backup_if_better(self) -> bool:
        backup_dir = self.cache_dir / "_pages_backup"
        if not backup_dir.is_dir():
            return False
        old_files = sorted(
            [
                p
                for p in backup_dir.iterdir()
                if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and not p.name.startswith(".")
            ],
            key=natural_sort_key,
        )
        cur_files = self.list_pages()
        restored = False
        if len(old_files) > len(cur_files):
            if self.pages_dir.exists():
                shutil.rmtree(self.pages_dir)
            self.pages_dir.mkdir(parents=True, exist_ok=True)
            for old_f in old_files:
                shutil.move(str(old_f), str(self.pages_dir / old_f.name))
            restored = True
        shutil.rmtree(backup_dir, ignore_errors=True)
        return restored

    def cleanup_pages_backup(self) -> None:
        backup_dir = self.cache_dir / "_pages_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)

    def detect_source_language(self) -> str:
        if self.merged_path.is_file():
            try:
                raw = json.loads(self.merged_path.read_text(encoding="utf-8"))
                code = _normalize_lang_code(str(raw.get("detected_language") or ""))
                if code:
                    return code
            except Exception:
                pass
        pub_path = self.cache_dir / "publisher_meta.json"
        if pub_path.is_file():
            try:
                raw = json.loads(pub_path.read_text(encoding="utf-8"))
                code = _normalize_lang_code(str(raw.get("lang") or ""))
                if code:
                    return code
            except Exception:
                pass
        if self.ocr_cache_dir.is_dir():
            for f in sorted(self.ocr_cache_dir.glob("*.json"), key=natural_sort_key):
                try:
                    raw = json.loads(f.read_text(encoding="utf-8"))
                    if raw.get("blocks") and raw.get("detected_language"):
                        code = _normalize_lang_code(str(raw.get("detected_language") or ""))
                        if code:
                            return code
                except Exception:
                    continue
        return ""

    def archive_ocr_by_md5(self) -> int:
        md5_dir = self.cache_dir / "ocr_md5"
        md5_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        for p in self.list_pages():
            cpath = self.ocr_cache_path(p)
            if not cpath.is_file():
                continue
            try:
                md5 = analyze_page_image(p)["md5"]
                atomic_write_bytes(md5_dir / f"{md5}.json", cpath.read_bytes())
                count += 1
            except Exception:
                continue
        return count

    def reset_for_full_recapture(self) -> None:
        self.archive_ocr_by_md5()
        cover_bytes = {
            filename: (self.assets_dir / filename).read_bytes()
            for filename in ("custom_cover.jpg", "cover.jpg")
            if (self.assets_dir / filename).is_file()
        }
        for folder in (self.pages_dir, self.ocr_cache_dir, self.assets_dir):
            if folder.exists():
                shutil.rmtree(folder)
        if self.merged_path.exists():
            try:
                self.merged_path.unlink()
            except OSError:
                pass
        for tr_dir in self.cache_dir.glob("translate_*"):
            if tr_dir.is_dir():
                shutil.rmtree(tr_dir, ignore_errors=True)
        for tr_file in self.cache_dir.glob("translated_*.json"):
            try:
                tr_file.unlink()
            except OSError:
                pass
        self.ensure_dirs()
        for filename, raw in cover_bytes.items():
            atomic_write_bytes(self.assets_dir / filename, raw)

    def translation_partial_progress(self, lang: str) -> dict[str, int] | None:
        """If a translation was started but not finished (batch cache newer than the final
        translated doc), return {"done": n, "total": m}; else None."""
        tdir = self.cache_dir / f"translate_{lang}"
        if not tdir.is_dir():
            return None
        doc = self.translated_doc_path(lang)
        doc_mtime = doc.stat().st_mtime if doc.exists() else 0.0
        cache_dirs = [tdir]
        source_cache_dir = tdir / "sources"
        if source_cache_dir.is_dir():
            cache_dirs.extend(path for path in source_cache_dir.iterdir() if path.is_dir())
        partial_candidates: list[tuple[float, Path, int]] = []
        for cache_dir in cache_dirs:
            completed_tokens: set[str] = set()
            completed_marker = cache_dir / ".completed.json"
            if completed_marker.is_file():
                try:
                    marker_data = json.loads(completed_marker.read_text(encoding="utf-8"))
                    if isinstance(marker_data, dict):
                        completed_tokens = {
                            str(tok)
                            for tok in marker_data.get("completed_run_tokens", [])
                            if tok
                        }
                except Exception:
                    completed_tokens = set()
            seen_keys: set[str] = set()
            latest_mtime = 0.0
            for bf in cache_dir.glob("batch_*.json"):
                try:
                    bf_mtime = bf.stat().st_mtime
                except OSError:
                    continue
                if bf_mtime <= doc_mtime:
                    continue
                dedupe_key = bf.stem
                try:
                    payload = json.loads(bf.read_text(encoding="utf-8"))
                    if isinstance(payload, dict):
                        run_token = str(payload.get("run_token") or "")
                        if run_token and run_token in completed_tokens:
                            continue
                        shared_key = str(payload.get("shared_key") or "")
                        if shared_key:
                            dedupe_key = shared_key
                except Exception:
                    pass
                seen_keys.add(dedupe_key)
                if bf_mtime > latest_mtime:
                    latest_mtime = bf_mtime
            if seen_keys:
                partial_candidates.append((latest_mtime, cache_dir, len(seen_keys)))
        if not partial_candidates:
            return None
        _, partial_dir, done = max(partial_candidates, key=lambda candidate: candidate[0])
        total = 0
        source_fingerprint_prefix = (
            partial_dir.name if partial_dir.parent.name == "sources" else ""
        )
        if source_fingerprint_prefix:
            for entry in self._source_version_index():
                if not str(entry.get("content_fingerprint") or "").startswith(
                    source_fingerprint_prefix
                ):
                    continue
                try:
                    source_doc = self.load_source_version(
                        str(entry.get("source_version_id") or "")
                    )
                    from .translator import _make_batches, _split_into_chapters

                    total = sum(
                        len(_make_batches(chapter))
                        for chapter in _split_into_chapters(source_doc.blocks)
                    )
                    break
                except Exception:
                    continue
        if not total and self.merged_path.exists():
            mt = self.merged_path.stat().st_mtime
            key = (str(self.merged_path), mt)
            total = _BATCH_TOTAL_CACHE.get(key, 0)
            if not total:
                try:
                    from .models import MergedDocument
                    from .translator import _make_batches, _split_into_chapters

                    merged = MergedDocument.model_validate(
                        json.loads(self.merged_path.read_text(encoding="utf-8"))
                    )
                    total = sum(len(_make_batches(c)) for c in _split_into_chapters(merged.blocks))
                    _BATCH_TOTAL_CACHE[key] = total
                except Exception:
                    total = 0
        if total and done >= total:
            return None
        return {"done": done, "total": total}

    def status_summary(self) -> dict[str, Any]:
        meta = self.load_metadata()
        pages = self.list_pages()
        ocr_done = 0
        for p in pages:
            if self.ocr_cache_path(p).exists():
                ocr_done += 1
        translations: list[str] = []
        if self.cache_dir.exists():
            for f in sorted(self.cache_dir.glob("translated_*.json")):
                lang = f.stem.replace("translated_", "", 1)
                translations.append(lang)
        exports = []
        source_doc: MergedDocument | None = None
        source_fingerprint = ""
        source_language = ""
        source_blocks = []
        if self.merged_path.is_file():
            try:
                source_doc = MergedDocument.model_validate(
                    json.loads(self.merged_path.read_text(encoding="utf-8"))
                )
                source_blocks = source_doc.blocks
                source_language = _normalize_lang_code(source_doc.detected_language) or "en"
                source_fingerprint = document_fingerprint(source_doc.blocks)
            except Exception:
                source_doc = None
        translated_docs: dict[str, TranslatedDocument] = {}
        for lang in translations:
            try:
                translated_docs[lang] = TranslatedDocument.model_validate(
                    json.loads(self.translated_doc_path(lang).read_text(encoding="utf-8"))
                )
            except Exception:
                continue
        translation_source_fingerprints: dict[str, str] = {}
        for lang, translated_doc in translated_docs.items():
            if translated_doc.source_version_id:
                try:
                    version_doc = self.load_source_version(translated_doc.source_version_id)
                    version_fingerprint = document_fingerprint(version_doc.blocks)
                    if translated_doc.source_fingerprint == version_fingerprint:
                        translation_source_fingerprints[lang] = version_fingerprint
                except Exception:
                    continue
            elif source_fingerprint and translated_doc.source_fingerprint == source_fingerprint:
                translation_source_fingerprints[lang] = source_fingerprint
        cover_path = self.cover_path()
        cover_fingerprint = (
            hashlib.sha256(cover_path.read_bytes()).hexdigest() if cover_path else ""
        )
        editions: dict[str, dict[str, Any]] = {
            "original": {"ready": False, "filename": "", "size_kb": 0},
            "vi": {"ready": False, "filename": "", "size_kb": 0},
            "en": {"ready": False, "filename": "", "size_kb": 0},
            "ja": {"ready": False, "filename": "", "size_kb": 0},
        }
        known_history: dict[str, dict[str, Any]] = {}
        if self.translation_history_path.is_file():
            try:
                raw_history = json.loads(self.translation_history_path.read_text(encoding="utf-8"))
                for entry in raw_history.get("versions", []):
                    filename = str(entry.get("filename") or "")
                    if filename:
                        known_history[filename] = entry
            except Exception:
                known_history = {}
        if self.exports_dir.exists():
            for ep in sorted(
                self.exports_dir.glob("*.epub"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            ):
                size_kb = round(ep.stat().st_size / 1024, 1)
                exports.append(
                    {
                        "filename": ep.name,
                        "size_kb": size_kb,
                        "updated_at": ep.stat().st_mtime,
                    }
                )
                stem = ep.stem
                if re.search(r"_original(?:-[a-z]{2,3})?(?:-confirmed-[a-z0-9]+)?$", stem):
                    is_current = self.export_is_current(
                        ep,
                        source_fingerprint,
                        cover_fingerprint,
                        document_fingerprint(source_blocks),
                        mode="original",
                        language=source_language,
                    )
                    if is_current and not editions["original"]["ready"]:
                        manifest_data: dict[str, Any] = {}
                        manifest_file = ep.with_suffix(".json")
                        if manifest_file.is_file():
                            try:
                                loaded_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                                if isinstance(loaded_manifest, dict):
                                    manifest_data = loaded_manifest
                            except Exception:
                                manifest_data = {}
                        ocr_model = str(
                            manifest_data.get("ocr_model")
                            or (source_doc.ocr_model if source_doc else "")
                        ).strip()
                        ocr_provider = str(
                            manifest_data.get("ocr_provider")
                            or (source_doc.ocr_provider if source_doc else "")
                        ).strip()
                        if not ocr_model:
                            ocr_summary = self.summarize_ocr_models()
                            ocr_model = str(ocr_summary.get("model") or "")
                            if not ocr_provider:
                                ocr_provider = str(ocr_summary.get("provider") or "")
                        orig_source_label = str(
                            manifest_data.get("source_label")
                            or (source_doc.source_label if source_doc else "")
                            or (
                                "Markdown"
                                if source_doc and source_doc.source_format == "markdown"
                                else "EPUB"
                                if source_doc and source_doc.source_format == "epub"
                                else "OCR"
                            )
                        )
                        orig_updated_at = (
                            manifest_data.get("created_at")
                            or (source_doc.created_at if source_doc and source_doc.created_at else "")
                            or ep.stat().st_mtime
                        )
                        editions["original"] = {
                            "ready": True,
                            "filename": ep.name,
                            "size_kb": size_kb,
                            "provider": ocr_provider,
                            "model": ocr_model,
                            "source_label": orig_source_label,
                            "updated_at": orig_updated_at,
                        }
                else:
                    m_lang = re.search(r"_([a-z]{2,3})(?:_([a-z0-9-]+))?$", stem)
                    if m_lang:
                        lang_k = m_lang.group(1)
                        version = known_history.get(ep.name, {})
                        translation_id = str(version.get("translation_id") or "")
                        can_preview = bool(
                            (
                                translation_id
                                and (
                                    self.translation_version_document_path(lang_k, translation_id).is_file()
                                    or self.translation_run_document_path(translation_id).is_file()
                                )
                            )
                            or self.translated_doc_path(lang_k).is_file()
                        )
                        history_entry = {
                            "filename": ep.name,
                            "size_kb": size_kb,
                            "updated_at": version.get("created_at") or ep.stat().st_mtime,
                            "translation_id": translation_id,
                            "provider": version.get("provider", ""),
                            "model": version.get("model", ""),
                            "source_version_id": version.get("source_version_id", ""),
                            "source_version_label": version.get("source_version_label", ""),
                            "style": version.get("resolved_translation_style")
                            or version.get("translation_style", ""),
                            "style_name": version.get("translation_style_name", ""),
                            "prompt_hash": version.get("prompt_hash", ""),
                            "can_preview": can_preview,
                        }
                        editions.setdefault(
                            lang_k,
                            {"ready": False, "filename": "", "size_kb": 0},
                        )
                        editions[lang_k].setdefault("history", []).append(history_entry)
                        if not editions[lang_k]["ready"]:
                            translated_doc = translated_docs.get(lang_k)
                            translation_is_current = bool(
                                translated_doc
                                and translation_source_fingerprints.get(lang_k)
                            )
                            translation_source_fingerprint = translation_source_fingerprints.get(
                                lang_k, ""
                            )
                            is_current = translation_is_current and self.export_is_current(
                                ep,
                                translation_source_fingerprint,
                                cover_fingerprint,
                                document_fingerprint(translated_doc.blocks) if translated_doc else "",
                                mode="translated",
                                language=lang_k,
                            )
                            if is_current:
                                editions[lang_k].update(
                                    {
                                        "ready": True,
                                        "filename": ep.name,
                                        "size_kb": size_kb,
                                        "source_version_id": translated_doc.source_version_id
                                        if translated_doc
                                        else "",
                                    }
                                )

        for lang, translated_doc in translated_docs.items():
            editions.setdefault(lang, {"ready": False, "filename": "", "size_kb": 0})
            source_version_id = translated_doc.source_version_id
            if (
                not source_version_id
                and source_fingerprint
                and translated_doc.source_fingerprint == source_fingerprint
            ):
                source_version_id = f"ocr-{source_fingerprint[:16]}"
            if not source_version_id:
                history = editions[lang].get("history") or []
                if history:
                    latest_history = max(
                        history,
                        key=lambda entry: _history_timestamp(entry.get("updated_at")),
                    )
                    source_version_id = str(latest_history.get("source_version_id") or "")
            editions[lang]["source_version_id"] = source_version_id

        for lang_k in editions:
            if lang_k in editions and editions[lang_k].get("history"):
                editions[lang_k]["history"].sort(
                    key=lambda entry: _history_timestamp(entry.get("updated_at")),
                    reverse=True,
                )
                latest = editions[lang_k]["history"][0]
                editions[lang_k]["filename"] = latest["filename"]
                editions[lang_k]["size_kb"] = latest["size_kb"]

        from .translator import LANGUAGE_NAMES

        for lang_k in LANGUAGE_NAMES:
            part = self.translation_partial_progress(lang_k)
            if part:
                editions.setdefault(lang_k, {"ready": False, "filename": "", "size_kb": 0})
                editions[lang_k]["partial"] = part

        translation_runs = []
        if self.translation_runs_path.is_file():
            try:
                raw_runs = json.loads(self.translation_runs_path.read_text(encoding="utf-8"))
                translation_runs = [
                    {
                        key: entry.get(key)
                        for key in (
                            "translation_id",
                            "target_lang",
                            "status",
                            "request",
                            "created_at",
                            "updated_at",
                            "filename",
                            "model",
                            "resolved_translation_style",
                        )
                        if key in entry
                    }
                    for entry in raw_runs.get("runs", [])
                    if isinstance(entry, dict)
                    and entry.get("status") in ("running", "stopped", "failed", "preview_ready")
                ]
            except Exception:
                translation_runs = []

        asin = meta.asin
        if not asin and self.book_id.startswith("asin-") and len(self.book_id) == 15:
            asin = self.book_id[5:].upper()

        page_count = len(pages)
        capture_integrity = "unknown"
        missing_sections: list[str] = []
        if page_count == 0:
            capture_state = "empty"
        elif meta.capture_complete:
            if meta.source_type != "autopilot":
                capture_state = "complete"
                capture_integrity = "verified"
            else:
                validation = validate_capture_files(
                    self.merged_path, self.cache_dir / "publisher_meta.json"
                )
                capture_integrity = str(validation.get("status") or "unknown")
                missing_sections = [
                    str(label)
                    for label in validation.get("missing_sections", [])
                    if str(label).strip()
                ]
                if capture_integrity == "incomplete":
                    capture_state = "incomplete"
                elif meta.capture_start_verified or capture_integrity == "verified":
                    capture_state = "complete"
                    capture_integrity = "verified"
                else:
                    capture_state = "unverified"
        else:
            capture_state = "partial"

        return {
            **meta.model_dump(),
            "asin": asin,
            "book_dir": str(self.root),
            "page_count": page_count,
            "capture_state": capture_state,
            "capture_integrity": capture_integrity,
            "capture_missing_sections": missing_sections,
            "source_lang": self.detect_source_language(),
            "ocr_done_count": ocr_done,
            "is_merged": self.merged_path.exists(),
            "available_translations": translations,
            "editions": editions,
            "translation_runs": translation_runs,
            "exports": exports,
        }


def get_or_create_book(
    title: str,
    author: str = "Unknown",
    reading_direction: str = "left",
    source_type: str = "mac",
    book_id: str | None = None,
    custom_dir: Path | None = None,
) -> BookWorkspace:
    BOOKS_DIR.mkdir(parents=True, exist_ok=True)
    if custom_dir is not None:
        ws = BookWorkspace(custom_dir)
    else:
        if book_id:
            target_dir = BOOKS_DIR / book_id
        else:
            base_slug = slugify(title, fallback="kindle-book")
            candidate = base_slug
            idx = 2
            while (BOOKS_DIR / candidate).exists():
                candidate = f"{base_slug}-{idx}"
                idx += 1
            target_dir = BOOKS_DIR / candidate
        ws = BookWorkspace(target_dir)

    ws.ensure_dirs()
    if ws.meta_path.exists():
        meta = ws.load_metadata()
        if title and title != ws.book_id:
            meta.title = title
        if author and author != "Unknown":
            meta.author = author
        if reading_direction in ("left", "right"):
            meta.reading_direction = reading_direction  # type: ignore[assignment]
        ws.save_metadata(meta)
    else:
        meta = BookMetadata(
            book_id=ws.book_id,
            title=title or ws.book_id,
            author=author or "Unknown",
            reading_direction="left" if reading_direction == "left" else "right",
            source_type=source_type,
        )
        ws.save_metadata(meta)
    return ws


def list_all_books() -> list[dict[str, Any]]:
    BOOKS_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for d in BOOKS_DIR.iterdir():
        if d.is_dir() and not d.name.startswith("."):
            ws = BookWorkspace(d)
            if ws.meta_path.exists() or ws.list_pages():
                items.append(ws.status_summary())
    items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return items
