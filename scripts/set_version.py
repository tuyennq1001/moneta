from __future__ import annotations

import json
import plistlib
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def main() -> int:
    if len(sys.argv) != 2 or not VERSION_PATTERN.fullmatch(sys.argv[1]):
        print("Usage: set_version.py <major.minor.patch>", file=sys.stderr)
        return 2

    version = sys.argv[1]
    project_file = ROOT / "pyproject.toml"
    project_text = project_file.read_text(encoding="utf-8")
    updated_text, replacements = re.subn(
        r'(?m)^version = "[^"]+"$', f'version = "{version}"', project_text, count=1
    )
    if replacements != 1:
        raise SystemExit("Could not find the project version in pyproject.toml")
    project_file.write_text(updated_text, encoding="utf-8")

    plist_file = ROOT / "macos_app" / "Info.plist"
    plist = plistlib.loads(plist_file.read_bytes())
    plist["CFBundleVersion"] = version
    plist["CFBundleShortVersionString"] = version
    plist_file.write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_XML, sort_keys=False))

    manifest_file = ROOT / "chrome_extension" / "manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest["version"] = version
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Set Moneta version to {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
