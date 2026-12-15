from __future__ import annotations

import hashlib
import json
import subprocess
import time
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

import pytest
from fastapi.testclient import TestClient

from kindle_export import config, server, updater


def _reset_updater_state() -> None:
    with updater._state_lock:
        updater._runtime_status.update(
            {
                "status": "idle",
                "download_state": "idle",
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
        )


def _build_valid_release_zip(dest: Path) -> str:
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("Moneta/Moneta.app/Contents/Info.plist", "<plist/>")
        zf.writestr("Moneta/Moneta.app/Contents/MacOS/Moneta", "binary")
        zf.writestr("Moneta/kindle_export/__init__.py", "")
        zf.writestr("Moneta/cli.py", "print('ok')\n")
    return hashlib.sha256(dest.read_bytes()).hexdigest()


def test_semver_comparison() -> None:
    assert updater.parse_semver("v1.0.24") == (1, 0, 24)
    assert updater.is_newer_version("v1.0.25", "1.0.24") is True
    assert updater.is_newer_version("1.1.0", "1.0.99") is True
    assert updater.is_newer_version("v1.0.24", "1.0.24") is False
    assert updater.is_newer_version("1.0.23", "1.0.24") is False
    assert updater.is_newer_version("invalid", "1.0.24") is False


def test_dev_environment_disables_all_update_endpoints(tmp_path: Path, monkeypatch) -> None:
    _reset_updater_state()
    monkeypatch.setattr(config, "APP_ENV", "dev")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data-dev")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "data-dev" / "settings.json")

    client = TestClient(server.app)
    status = client.get("/api/updates/status").json()
    assert status["supported"] is False
    assert status["status"] == "disabled"
    assert status["auto_check_updates"] is False
    assert status["auto_download_updates"] is False

    check_res = client.post("/api/updates/check", json={}).json()
    assert check_res["supported"] is False
    assert check_res["status"] == "disabled"

    assert client.post("/api/updates/download").status_code == 400
    assert client.post("/api/updates/install", json={}).status_code == 400


def test_prod_check_silent_download_and_sha256_verification(tmp_path: Path, monkeypatch) -> None:
    _reset_updater_state()
    serve_dir = tmp_path / "serve"
    serve_dir.mkdir()
    zip_file = serve_dir / "Moneta-v9.9.9-macos-arm64.zip"
    sha_hex = _build_valid_release_zip(zip_file)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(serve_dir)))
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    try:
        release_payload = {
            "tag_name": "v9.9.9",
            "name": "Moneta v9.9.9",
            "body": "Bug fixes and silent updater.",
            "html_url": "https://github.com/tuyennq1001/moneta/releases/tag/v9.9.9",
            "published_at": "2026-12-15T06:00:00Z",
            "assets": [
                {
                    "name": zip_file.name,
                    "size": zip_file.stat().st_size,
                    "digest": f"sha256:{sha_hex}",
                    "browser_download_url": f"http://127.0.0.1:{port}/{zip_file.name}",
                }
            ],
        }
        release_json_path = serve_dir / "latest.json"
        release_json_path.write_text(json.dumps(release_payload), encoding="utf-8")

        base_dir = tmp_path / "installed_moneta"
        base_dir.mkdir()
        data_dir = base_dir / "data"
        monkeypatch.setattr(config, "APP_ENV", "prod")
        monkeypatch.setattr(config, "APP_VERSION", "1.0.24")
        monkeypatch.setattr(config, "BASE_DIR", base_dir)
        monkeypatch.setattr(config, "DATA_DIR", data_dir)
        monkeypatch.setattr(config, "SETTINGS_PATH", data_dir / "settings.json")
        monkeypatch.setenv("MONETA_UPDATE_API_URL", f"http://127.0.0.1:{port}/latest.json")

        client = TestClient(server.app)
        res = client.post("/api/updates/check", json={"auto_download": True})
        assert res.status_code == 200

        st = res.json()
        for _ in range(60):
            st = client.get("/api/updates/status").json()
            if st["download_state"] in ("ready", "error"):
                break
            time.sleep(0.05)

        assert st["update_available"] is True
        assert st["latest_version"] == "9.9.9"
        assert st["download_state"] == "ready", st
        assert st["can_install"] is True
        assert Path(st["downloaded_zip_path"]).is_file()

        # Verify install refuses when active work is running
        monkeypatch.setattr(server, "_has_active_work_for_update", lambda: True)
        blocked = client.post("/api/updates/install", json={})
        assert blocked.status_code == 409

        # Verify install refuses when running inside a git checkout
        monkeypatch.setattr(server, "_has_active_work_for_update", lambda: False)
        (base_dir / ".git").mkdir()
        git_blocked = client.post("/api/updates/install", json={})
        assert git_blocked.status_code == 409
        (base_dir / ".git").rmdir()

        # Verify staging & apply script generation when non-git and idle
        monkeypatch.setattr(updater, "_extract_release_zip", lambda zp, sd: sd / "Moneta")
        (data_dir / "updates" / "staging" / "Moneta").mkdir(parents=True, exist_ok=True)
        prep = updater.prepare_and_launch_update(
            has_active_work_fn=lambda: False,
            server_pid=999999,
            launch_detached=False,
        )
        assert prep["installing"] is True
        script_text = Path(prep["script_path"]).read_text(encoding="utf-8")
        assert "Moneta.app" in script_text
        assert "kindle_export" in script_text
        assert "data" not in [
            line.strip() for line in script_text.splitlines() if line.strip().startswith("rm -rf")
        ]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_sha256_mismatch_rejects_downloaded_zip(tmp_path: Path, monkeypatch) -> None:
    _reset_updater_state()
    serve_dir = tmp_path / "serve"
    serve_dir.mkdir()
    zip_file = serve_dir / "Moneta-v9.9.9-macos-arm64.zip"
    _build_valid_release_zip(zip_file)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(serve_dir)))
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    try:
        release_payload = {
            "tag_name": "v9.9.9",
            "assets": [
                {
                    "name": zip_file.name,
                    "size": zip_file.stat().st_size,
                    "digest": "sha256:" + ("0" * 64),
                    "browser_download_url": f"http://127.0.0.1:{port}/{zip_file.name}",
                }
            ],
        }
        (serve_dir / "latest.json").write_text(json.dumps(release_payload), encoding="utf-8")

        base_dir = tmp_path / "installed_moneta"
        base_dir.mkdir()
        data_dir = base_dir / "data"
        monkeypatch.setattr(config, "APP_ENV", "prod")
        monkeypatch.setattr(config, "APP_VERSION", "1.0.24")
        monkeypatch.setattr(config, "BASE_DIR", base_dir)
        monkeypatch.setattr(config, "DATA_DIR", data_dir)
        monkeypatch.setattr(config, "SETTINGS_PATH", data_dir / "settings.json")
        monkeypatch.setenv("MONETA_UPDATE_API_URL", f"http://127.0.0.1:{port}/latest.json")

        updater.check_for_updates(auto_download=True)
        for _ in range(60):
            st = updater.get_update_status()
            if st["download_state"] in ("ready", "error"):
                break
            time.sleep(0.05)

        assert st["download_state"] == "error"
        assert "SHA-256" in st["error"]
        assert not (data_dir / "updates" / zip_file.name).exists()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_macos_menu_and_frontend_update_ui_guards() -> None:
    root = Path(__file__).resolve().parents[1]
    swift_src = (root / "macos_app" / "main.swift").read_text(encoding="utf-8")
    assert "Check for Updates… (Tắt ở bản Dev)" in swift_src
    assert "Check for Updates…" in swift_src
    assert "monetaCheckForUpdatesFromMenu" in swift_src
    assert 'message.body as? String, action == "quitForUpdate"' in swift_src

    app_js = (root / "kindle_export" / "static" / "app.js").read_text(encoding="utf-8")
    fn_block = app_js[
        app_js.index("function formatUpdateBytes(bytes)") : app_js.index("function escapeHtml(str)")
    ]
    node_script = f"""
const vm = require("vm");
const elements = new Map();
function el(id) {{
  if (!elements.has(id)) {{
    elements.set(id, {{ id, hidden: false, disabled: false, checked: true, textContent: "", className: "", href: "" }});
  }}
  return elements.get(id);
}}
const ctx = {{
  $: (id) => el(id),
  window: {{}},
  settingsData: {{ app_env: "dev", app_version: "1.0.24", updates_supported: false }},
  updateState: {{ env: "dev", current_version: "1.0.24", supported: false, status: "disabled", update_available: false }},
  updateActionBusy: false,
  updateBannerDismissedVersion: "",
  SOURCE_VERSION_DATE_FORMATTER: {{ format: () => "15/12" }},
}};
vm.runInNewContext({fn_block!r} + "; this._render = renderUpdateUI;", ctx);

ctx._render();
if (el("setCheckUpdatesBtn").disabled !== true || el("setAutoCheckUpdates").disabled !== true || el("appUpdateBanner").hidden !== true) {{
  throw new Error("Expected update controls disabled and banner hidden on Dev");
}}

ctx.updateState = {{
  env: "prod",
  current_version: "1.0.24",
  supported: true,
  status: "ready",
  download_state: "ready",
  update_available: true,
  can_install: true,
  latest_version: "1.0.25",
  asset_url: "https://github.com/tuyennq1001/moneta/releases/download/v1.0.25/Moneta.zip",
  release_url: "https://github.com/tuyennq1001/moneta/releases/tag/v1.0.25",
  release_notes: "- New feature",
  message: "Đã tải xong v1.0.25."
}};
ctx._render();
if (el("setInstallUpdateBtn").hidden !== false || el("bannerInstallUpdateBtn").hidden !== false || el("appUpdateBanner").hidden !== false) {{
  throw new Error("Expected install CTA and update banner visible when Prod update is ready");
}}
"""
    run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout
