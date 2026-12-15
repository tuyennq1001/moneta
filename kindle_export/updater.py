from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import config
from .models import utc_now_iso
from .storage import atomic_write_json

DEFAULT_GITHUB_REPO = "tuyennq1001/moneta"
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", re.IGNORECASE)
ARM64_ASSET_RE = re.compile(r"^Moneta-v?\d+\.\d+\.\d+-macos-arm64\.zip$", re.IGNORECASE)
ZIP_FALLBACK_RE = re.compile(r"^Moneta-v?\d+\.\d+\.\d+.*\.zip$", re.IGNORECASE)
SHA256_HEX_RE = re.compile(r"\b([a-fA-F0-9]{64})\b")

_state_lock = threading.Lock()
_download_thread: threading.Thread | None = None
_periodic_timer: threading.Timer | None = None
_runtime_status: dict[str, Any] = {
    "status": "idle",  # idle | checking | up_to_date | update_available | downloading | ready | installing | error | disabled
    "download_state": "idle",  # idle | downloading | ready | error
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "latest_version": "",
    "release_name": "",
    "release_notes": "",
    "release_url": "",
    "published_at": "",
    "asset_name": "",
    "asset_url": "",
    "asset_size": 0,
    "expected_sha256": "",
    "downloaded_zip_path": "",
    "checked_at": "",
    "error": "",
    "message": "",
}


def is_update_supported() -> bool:
    return config.APP_ENV == "prod"


def is_git_checkout(base_dir: Path | None = None) -> bool:
    root = base_dir or config.BASE_DIR
    return (root / ".git").exists()


def _updates_dir() -> Path:
    return config.DATA_DIR / "updates"


def _state_file() -> Path:
    return _updates_dir() / "update_state.json"


def _github_repo() -> str:
    return (os.getenv("MONETA_UPDATE_REPO") or DEFAULT_GITHUB_REPO).strip() or DEFAULT_GITHUB_REPO


def _release_api_url() -> str:
    override = (os.getenv("MONETA_UPDATE_API_URL") or "").strip()
    if override:
        return override
    return f"https://api.github.com/repos/{_github_repo()}/releases/latest"


def parse_semver(version: str) -> tuple[int, int, int] | None:
    m = SEMVER_RE.fullmatch((version or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer_version(candidate: str, current: str) -> bool:
    cand_tuple = parse_semver(candidate)
    curr_tuple = parse_semver(current)
    if cand_tuple is None or curr_tuple is None:
        return False
    return cand_tuple > curr_tuple


def _normalize_version_str(version: str) -> str:
    parsed = parse_semver(version)
    if not parsed:
        return (version or "").strip().lstrip("vV")
    return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"


def _is_allowed_download_url(url: str) -> bool:
    if os.getenv("MONETA_UPDATE_API_URL"):
        parsed = urlparse(url)
        if parsed.hostname in ("127.0.0.1", "localhost") and parsed.scheme in ("http", "https"):
            return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (
        host == "github.com"
        or host.endswith(".github.com")
        or host.endswith(".githubusercontent.com")
    )


def _persist_state_locked() -> None:
    if not is_update_supported():
        return
    try:
        _updates_dir().mkdir(parents=True, exist_ok=True)
        atomic_write_json(_state_file(), dict(_runtime_status))
    except Exception:
        pass


def load_persisted_update_state() -> None:
    if not is_update_supported():
        return
    sf = _state_file()
    if not sf.is_file():
        return
    try:
        raw = json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(raw, dict):
        return
    with _state_lock:
        for key in (
            "latest_version",
            "release_name",
            "release_notes",
            "release_url",
            "published_at",
            "asset_name",
            "asset_url",
            "asset_size",
            "expected_sha256",
            "downloaded_zip_path",
            "checked_at",
        ):
            if key in raw and raw[key] is not None:
                _runtime_status[key] = raw[key]
        zip_path = Path(str(_runtime_status.get("downloaded_zip_path") or ""))
        latest_ver = str(_runtime_status.get("latest_version") or "")
        if latest_ver and is_newer_version(latest_ver, config.APP_VERSION):
            if zip_path.is_file():
                _runtime_status["download_state"] = "ready"
                _runtime_status["status"] = "ready"
                _runtime_status["downloaded_bytes"] = zip_path.stat().st_size
                _runtime_status["total_bytes"] = zip_path.stat().st_size
                _runtime_status["message"] = f"Đã tải sẵn phiên bản v{latest_ver}."
            else:
                _runtime_status["download_state"] = "idle"
                _runtime_status["status"] = "update_available"
                _runtime_status["downloaded_zip_path"] = ""
                _runtime_status["message"] = f"Có phiên bản mới v{latest_ver}."
        else:
            _runtime_status["download_state"] = "idle"
            _runtime_status["downloaded_zip_path"] = ""
            if _runtime_status.get("checked_at"):
                _runtime_status["status"] = "up_to_date"
                _runtime_status["message"] = f"Bạn đang dùng phiên bản mới nhất (v{config.APP_VERSION})."


def get_update_status() -> dict[str, Any]:
    settings = config.load_settings()
    supported = is_update_supported()
    git_checkout = is_git_checkout()
    with _state_lock:
        snapshot = dict(_runtime_status)
    if not supported:
        snapshot.update(
            {
                "status": "disabled",
                "download_state": "idle",
                "update_available": False,
                "can_install": False,
                "message": "Bản Dev tự động tắt tính năng cập nhật để bảo vệ mã nguồn và dữ liệu thử nghiệm.",
            }
        )
    else:
        latest = str(snapshot.get("latest_version") or "")
        update_available = bool(latest and is_newer_version(latest, config.APP_VERSION))
        zip_ready = bool(
            snapshot.get("download_state") == "ready"
            and snapshot.get("downloaded_zip_path")
            and Path(str(snapshot["downloaded_zip_path"])).is_file()
        )
        snapshot["update_available"] = update_available
        snapshot["can_install"] = bool(update_available and zip_ready and not git_checkout)
    return {
        **snapshot,
        "env": config.APP_ENV,
        "current_version": config.APP_VERSION,
        "supported": supported,
        "is_git_checkout": git_checkout,
        "repo": _github_repo(),
        "auto_check_updates": bool(settings.auto_check_updates) if supported else False,
        "auto_download_updates": bool(settings.auto_download_updates) if supported else False,
    }


def _http_get_json(url: str, timeout: int = 12) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Moneta/{config.APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Phản hồi kiểm tra cập nhật không hợp lệ.")
    return data


def _http_get_text(url: str, timeout: int = 10) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"Moneta/{config.APP_VERSION}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _select_release_asset(assets: list[Any]) -> tuple[dict[str, Any] | None, str]:
    valid_assets = [a for a in assets if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")]
    chosen = None
    for asset in valid_assets:
        name = str(asset.get("name") or "")
        if ARM64_ASSET_RE.match(name):
            chosen = asset
            break
    if chosen is None:
        for asset in valid_assets:
            name = str(asset.get("name") or "")
            if ZIP_FALLBACK_RE.match(name) and "kindle-bridge" not in name.lower():
                chosen = asset
                break
    if chosen is None:
        return None, ""

    expected_sha256 = ""
    raw_digest = str(chosen.get("digest") or "").strip()
    if raw_digest.lower().startswith("sha256:"):
        cand = raw_digest.split(":", 1)[1].strip().lower()
        if SHA256_HEX_RE.fullmatch(cand):
            expected_sha256 = cand

    if not expected_sha256:
        chosen_name = str(chosen.get("name") or "")
        sha_asset = next(
            (
                a
                for a in valid_assets
                if str(a.get("name") or "").lower() in (f"{chosen_name.lower()}.sha256", "sha256sums.txt")
            ),
            None,
        )
        if sha_asset:
            sha_url = str(sha_asset.get("browser_download_url") or "")
            if _is_allowed_download_url(sha_url):
                try:
                    text = _http_get_text(sha_url)
                    for line in text.splitlines():
                        if chosen_name in line or len(text.splitlines()) == 1:
                            m = SHA256_HEX_RE.search(line)
                            if m:
                                expected_sha256 = m.group(1).lower()
                                break
                except Exception:
                    pass

    return chosen, expected_sha256


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _verify_release_zip(zip_path: Path, expected_sha256: str = "") -> None:
    if expected_sha256:
        actual = _compute_file_sha256(zip_path)
        if actual != expected_sha256.lower():
            raise RuntimeError(
                f"Mã kiểm tra SHA-256 không khớp ({actual[:12]} != {expected_sha256[:12]})."
            )
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
    has_app = any(n.startswith("Moneta/Moneta.app/") for n in names)
    has_pkg = any(n.startswith("Moneta/kindle_export/") for n in names)
    if not (has_app and has_pkg):
        raise RuntimeError("Gói cập nhật không chứa cấu trúc Moneta/Moneta.app hợp lệ.")


def check_for_updates(auto_download: bool = False) -> dict[str, Any]:
    if not is_update_supported():
        return get_update_status()

    with _state_lock:
        if _runtime_status.get("status") == "checking":
            return get_update_status()
        _runtime_status["status"] = "checking"
        _runtime_status["error"] = ""
        _runtime_status["message"] = "Đang kiểm tra bản cập nhật trên GitHub…"

    try:
        release = _http_get_json(_release_api_url())
    except urllib.error.HTTPError as exc:
        with _state_lock:
            _runtime_status["checked_at"] = utc_now_iso()
            if exc.code == 404:
                _runtime_status["status"] = "up_to_date"
                _runtime_status["error"] = ""
                _runtime_status["message"] = (
                    f"Chưa có bản phát hành công khai trên GitHub (đang dùng v{config.APP_VERSION})."
                )
            elif exc.code in (403, 429):
                _runtime_status["status"] = "error"
                _runtime_status["error"] = "GitHub API đang giới hạn lượt truy vấn. Vui lòng thử lại sau."
                _runtime_status["message"] = _runtime_status["error"]
            else:
                _runtime_status["status"] = "error"
                _runtime_status["error"] = f"Không kiểm tra được cập nhật (HTTP {exc.code})."
                _runtime_status["message"] = _runtime_status["error"]
            _persist_state_locked()
        return get_update_status()
    except Exception as exc:
        with _state_lock:
            _runtime_status["checked_at"] = utc_now_iso()
            _runtime_status["status"] = "error"
            _runtime_status["error"] = f"Không kết nối được GitHub Releases: {exc}"
            _runtime_status["message"] = _runtime_status["error"]
            _persist_state_locked()
        return get_update_status()

    tag_name = str(release.get("tag_name") or "").strip()
    latest_version = _normalize_version_str(tag_name)
    release_name = str(release.get("name") or tag_name).strip()
    release_notes = str(release.get("body") or "").strip()
    release_url = str(release.get("html_url") or "").strip()
    published_at = str(release.get("published_at") or "").strip()
    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    asset, expected_sha256 = _select_release_asset(assets)
    asset_name = str(asset.get("name") or "") if asset else ""
    asset_url = str(asset.get("browser_download_url") or "") if asset else ""
    asset_size = int(asset.get("size") or 0) if asset else 0

    update_available = bool(latest_version and is_newer_version(latest_version, config.APP_VERSION))
    should_download = False

    with _state_lock:
        _runtime_status["checked_at"] = utc_now_iso()
        _runtime_status["latest_version"] = latest_version
        _runtime_status["release_name"] = release_name
        _runtime_status["release_notes"] = release_notes
        _runtime_status["release_url"] = release_url
        _runtime_status["published_at"] = published_at
        _runtime_status["asset_name"] = asset_name
        _runtime_status["asset_url"] = asset_url
        _runtime_status["asset_size"] = asset_size
        _runtime_status["expected_sha256"] = expected_sha256
        _runtime_status["error"] = ""

        if not update_available:
            _runtime_status["status"] = "up_to_date"
            _runtime_status["download_state"] = "idle"
            _runtime_status["downloaded_zip_path"] = ""
            _runtime_status["message"] = f"Bạn đang dùng phiên bản mới nhất (v{config.APP_VERSION})."
        else:
            existing_zip = _updates_dir() / asset_name if asset_name else Path("")
            if asset_name and existing_zip.is_file():
                try:
                    _verify_release_zip(existing_zip, expected_sha256)
                    _runtime_status["download_state"] = "ready"
                    _runtime_status["status"] = "ready"
                    _runtime_status["downloaded_zip_path"] = str(existing_zip)
                    _runtime_status["downloaded_bytes"] = existing_zip.stat().st_size
                    _runtime_status["total_bytes"] = existing_zip.stat().st_size
                    _runtime_status["message"] = f"Đã tải sẵn phiên bản mới v{latest_version}."
                except Exception:
                    existing_zip.unlink(missing_ok=True)
                    _runtime_status["download_state"] = "idle"
                    _runtime_status["status"] = "update_available"
                    _runtime_status["downloaded_zip_path"] = ""
                    _runtime_status["message"] = f"Có phiên bản mới v{latest_version}."
                    should_download = bool(auto_download and asset_url)
            else:
                _runtime_status["download_state"] = "idle"
                _runtime_status["status"] = "update_available"
                _runtime_status["downloaded_zip_path"] = ""
                _runtime_status["message"] = (
                    f"Có phiên bản mới v{latest_version}."
                    if asset_url
                    else f"Có phiên bản mới v{latest_version} (chưa có gói macOS .zip đính kèm)."
                )
                should_download = bool(auto_download and asset_url)
        _persist_state_locked()

    if should_download:
        start_background_download()

    return get_update_status()


def _download_worker(asset_url: str, asset_name: str, expected_sha256: str, latest_version: str) -> None:
    updates_dir = _updates_dir()
    updates_dir.mkdir(parents=True, exist_ok=True)
    final_path = updates_dir / asset_name
    part_path = updates_dir / f"{asset_name}.part"
    try:
        if not _is_allowed_download_url(asset_url):
            raise RuntimeError("Địa chỉ tải bản cập nhật không nằm trong GitHub Releases hợp lệ.")
        req = urllib.request.Request(
            asset_url,
            headers={"User-Agent": f"Moneta/{config.APP_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with _state_lock:
                _runtime_status["total_bytes"] = total or _runtime_status.get("asset_size") or 0
            with part_path.open("wb") as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    with _state_lock:
                        _runtime_status["downloaded_bytes"] = downloaded
        _verify_release_zip(part_path, expected_sha256)
        os.replace(part_path, final_path)
        size = final_path.stat().st_size
        with _state_lock:
            _runtime_status["download_state"] = "ready"
            _runtime_status["status"] = "ready"
            _runtime_status["downloaded_zip_path"] = str(final_path)
            _runtime_status["downloaded_bytes"] = size
            _runtime_status["total_bytes"] = size
            _runtime_status["error"] = ""
            _runtime_status["message"] = f"Đã tải xong v{latest_version}. Sẵn sàng cài đặt & khởi động lại."
            _persist_state_locked()
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        with _state_lock:
            _runtime_status["download_state"] = "error"
            _runtime_status["status"] = "error"
            _runtime_status["downloaded_zip_path"] = ""
            _runtime_status["error"] = f"Tải bản cập nhật thất bại: {exc}"
            _runtime_status["message"] = _runtime_status["error"]
            _persist_state_locked()


def start_background_download() -> dict[str, Any]:
    global _download_thread
    if not is_update_supported():
        raise RuntimeError("Không thể tải cập nhật trên bản Dev.")

    with _state_lock:
        if _download_thread is not None and _download_thread.is_alive():
            return get_update_status()
        latest_version = str(_runtime_status.get("latest_version") or "")
        asset_url = str(_runtime_status.get("asset_url") or "")
        asset_name = str(_runtime_status.get("asset_name") or "")
        expected_sha256 = str(_runtime_status.get("expected_sha256") or "")
        if not latest_version or not is_newer_version(latest_version, config.APP_VERSION):
            raise RuntimeError("Hiện chưa có phiên bản mới hơn để tải.")
        if not asset_url or not asset_name:
            raise RuntimeError("Bản phát hành mới chưa đính kèm file Moneta macOS (.zip).")
        final_path = _updates_dir() / asset_name
        if final_path.is_file():
            try:
                _verify_release_zip(final_path, expected_sha256)
                _runtime_status["download_state"] = "ready"
                _runtime_status["status"] = "ready"
                _runtime_status["downloaded_zip_path"] = str(final_path)
                _runtime_status["message"] = f"Đã tải sẵn phiên bản mới v{latest_version}."
                _persist_state_locked()
                return get_update_status()
            except Exception:
                final_path.unlink(missing_ok=True)
        _runtime_status["download_state"] = "downloading"
        _runtime_status["status"] = "downloading"
        _runtime_status["downloaded_bytes"] = 0
        _runtime_status["total_bytes"] = int(_runtime_status.get("asset_size") or 0)
        _runtime_status["error"] = ""
        _runtime_status["message"] = f"Đang tải ngầm phiên bản v{latest_version}…"
        _persist_state_locked()

        t = threading.Thread(
            target=_download_worker,
            args=(asset_url, asset_name, expected_sha256, latest_version),
            name="moneta-update-download",
            daemon=True,
        )
        _download_thread = t
        t.start()

    return get_update_status()


def _extract_release_zip(zip_path: Path, staging_dir: Path) -> Path:
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    ditto_bin = shutil.which("ditto")
    if ditto_bin:
        res = subprocess.run(
            [ditto_bin, "-x", "-k", str(zip_path), str(staging_dir)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "Không giải nén được gói cập nhật.")
    else:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(staging_dir)

    source_root = staging_dir / "Moneta"
    staged_app = source_root / "Moneta.app"
    if not staged_app.is_dir() or not (source_root / "kindle_export").is_dir():
        raise RuntimeError("Thư mục sau khi giải nén thiếu Moneta.app hoặc kindle_export.")

    codesign_bin = shutil.which("codesign")
    if codesign_bin:
        verify = subprocess.run(
            [codesign_bin, "--verify", "--deep", "--strict", str(staged_app)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if verify.returncode != 0:
            raise RuntimeError(
                f"Chữ ký ứng dụng mới không hợp lệ: {verify.stderr.strip() or verify.stdout.strip()}"
            )
    return source_root


def _build_apply_script(
    *,
    source_root: Path,
    target_dir: Path,
    app_bundle: Path,
    wait_pid: int,
    staging_dir: Path,
) -> str:
    q_source = shlex.quote(str(source_root))
    q_target = shlex.quote(str(target_dir))
    q_app = shlex.quote(str(app_bundle))
    q_staging = shlex.quote(str(staging_dir))
    return f"""#!/usr/bin/env bash
set -euo pipefail

WAIT_PID={int(wait_pid)}
SOURCE_ROOT={q_source}
TARGET_DIR={q_target}
APP_BUNDLE={q_app}
STAGING_DIR={q_staging}

for _ in {{1..120}}; do
  if ! kill -0 "$WAIT_PID" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
sleep 0.5

if [[ -d "$SOURCE_ROOT/Moneta.app" ]]; then
  rm -rf "$APP_BUNDLE"
  ditto "$SOURCE_ROOT/Moneta.app" "$APP_BUNDLE"
fi

for dir_name in kindle_export chrome_extension scripts; do
  if [[ -d "$SOURCE_ROOT/$dir_name" ]]; then
    rm -rf "$TARGET_DIR/$dir_name"
    ditto "$SOURCE_ROOT/$dir_name" "$TARGET_DIR/$dir_name"
  fi
done

for file_name in cli.py pyproject.toml requirements.txt start.sh README.md; do
  if [[ -f "$SOURCE_ROOT/$file_name" ]]; then
    cp "$SOURCE_ROOT/$file_name" "$TARGET_DIR/$file_name"
  fi
done
chmod +x "$TARGET_DIR/start.sh" 2>/dev/null || true

rm -rf "$STAGING_DIR"

if [[ -d "$APP_BUNDLE" ]] && command -v open >/dev/null 2>&1; then
  open -n "$APP_BUNDLE"
fi
"""


def prepare_and_launch_update(
    *,
    has_active_work_fn: Callable[[], bool] | None = None,
    server_pid: int | None = None,
    launch_detached: bool = True,
) -> dict[str, Any]:
    if not is_update_supported():
        raise RuntimeError("Không thể cài đặt cập nhật trên bản Dev.")
    if is_git_checkout():
        raise RuntimeError(
            "Đang chạy từ kho mã nguồn Git nên Moneta không tự ghi đè file. Hãy cập nhật bằng git pull hoặc cài bản độc lập."
        )
    if has_active_work_fn and has_active_work_fn():
        raise RuntimeError(
            "Đang có tiến trình lấy sách / OCR / dịch chạy ngầm. Hãy đợi xong hoặc dừng trước khi cập nhật."
        )

    with _state_lock:
        latest_version = str(_runtime_status.get("latest_version") or "")
        zip_path = Path(str(_runtime_status.get("downloaded_zip_path") or ""))
        expected_sha256 = str(_runtime_status.get("expected_sha256") or "")
        if not latest_version or not is_newer_version(latest_version, config.APP_VERSION):
            raise RuntimeError("Hiện không có phiên bản mới hơn để cài đặt.")
        if not zip_path.is_file():
            raise RuntimeError("Chưa có file gói cập nhật đã tải sẵn.")

    _verify_release_zip(zip_path, expected_sha256)
    updates_dir = _updates_dir()
    staging_dir = updates_dir / "staging"
    source_root = _extract_release_zip(zip_path, staging_dir)

    script_path = updates_dir / "apply_update.sh"
    script_log = updates_dir / "apply_update.log"
    target_dir = config.BASE_DIR
    app_bundle = target_dir / "Moneta.app"
    wait_pid = int(server_pid or os.getpid())
    script_body = _build_apply_script(
        source_root=source_root,
        target_dir=target_dir,
        app_bundle=app_bundle,
        wait_pid=wait_pid,
        staging_dir=staging_dir,
    )
    script_path.write_text(script_body, encoding="utf-8")
    os.chmod(script_path, 0o755)

    with _state_lock:
        _runtime_status["status"] = "installing"
        _runtime_status["message"] = f"Đang cài đặt phiên bản v{latest_version} và khởi động lại…"
        _persist_state_locked()

    if launch_detached:
        with script_log.open("ab") as log_handle:
            subprocess.Popen(
                ["/bin/bash", str(script_path)],
                cwd=str(updates_dir),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
                start_new_session=True,
            )

    return {
        "installing": True,
        "target_version": latest_version,
        "script_path": str(script_path),
        "message": f"Đang cài đặt phiên bản v{latest_version} và khởi động lại…",
    }


def start_periodic_update_checks(initial_delay_sec: float = 8.0, interval_sec: float = 43200.0) -> None:
    global _periodic_timer
    load_persisted_update_state()
    if not is_update_supported():
        return

    def _run_cycle() -> None:
        global _periodic_timer
        try:
            settings = config.load_settings()
            if is_update_supported() and settings.auto_check_updates:
                check_for_updates(auto_download=bool(settings.auto_download_updates))
        except Exception:
            pass
        finally:
            if is_update_supported():
                t = threading.Timer(interval_sec, _run_cycle)
                t.daemon = True
                _periodic_timer = t
                t.start()

    if _periodic_timer is not None:
        _periodic_timer.cancel()
    timer = threading.Timer(initial_delay_sec, _run_cycle)
    timer.daemon = True
    _periodic_timer = timer
    timer.start()
