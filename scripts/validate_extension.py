from __future__ import annotations

import json
import plistlib
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
description = manifest.get("description", "")
project_version = tomllib.loads(
    (ROOT / "pyproject.toml").read_text(encoding="utf-8")
)["project"]["version"]
app_info = plistlib.loads((ROOT / "macos_app" / "Info.plist").read_bytes())

if len(description) > 132:
    raise SystemExit(f"Chrome extension description is {len(description)} characters; maximum is 132")
if manifest.get("manifest_version") != 3:
    raise SystemExit("Chrome extension must use Manifest V3")
if manifest.get("version") != project_version:
    raise SystemExit("Chrome extension version must match pyproject.toml")
if app_info.get("CFBundleShortVersionString") != project_version:
    raise SystemExit("macOS app version must match pyproject.toml")
for asset in ("background.js", "popup.html", "popup.js"):
    if not (ROOT / "chrome_extension" / asset).is_file():
        raise SystemExit(f"Chrome extension asset is missing: {asset}")

print(f"Chrome extension manifest OK ({len(description)}/132 description characters)")
