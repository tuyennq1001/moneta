#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-}"
PUBLISH_FLAG="${2:-}"
APP_BUNDLE="$ROOT_DIR/Moneta.app"
DIST_DIR="$ROOT_DIR/dist"
VERSION_BACKUP_DIR=""
TEMP_DATA_DIR=""
PACKAGE_DIR=""
APP_PID=""
RELEASE_COMPLETE=0

if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || [[ -n "$PUBLISH_FLAG" && "$PUBLISH_FLAG" != "--publish" ]]; then
  echo "Usage: $0 <major.minor.patch> [--publish]" >&2
  exit 2
fi
if [[ "$PUBLISH_FLAG" == "--publish" ]] && ! command -v gh >/dev/null 2>&1; then
  echo "Required tool for --publish not found: gh" >&2
  exit 1
fi
for tool in swiftc codesign ditto node curl osascript; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Required tool not found: $tool" >&2
    exit 1
  fi
done
if [[ "$(uname -m)" != "arm64" ]]; then
  echo "This release script currently builds macOS Apple Silicon (arm64) only." >&2
  exit 1
fi
if [[ ! -x "$ROOT_DIR/.venv/bin/python" ]]; then
  echo "Create the project virtual environment first with ./start.sh" >&2
  exit 1
fi
if pgrep -x Moneta >/dev/null 2>&1; then
  echo "Quit Moneta and Moneta Dev before running the release smoke test." >&2
  exit 1
fi

cd "$ROOT_DIR"
VERSION_BACKUP_DIR="$(mktemp -d)"
cp pyproject.toml macos_app/Info.plist chrome_extension/manifest.json "$VERSION_BACKUP_DIR/"
cleanup() {
  if [[ -n "$APP_PID" ]]; then
    osascript -e 'tell application id "com.moneta.app" to quit' >/dev/null 2>&1 || true
    kill "$APP_PID" >/dev/null 2>&1 || true
    wait "$APP_PID" 2>/dev/null || true
  fi
  if [[ -n "$TEMP_DATA_DIR" ]]; then
    rm -rf "$TEMP_DATA_DIR"
  fi
  if [[ -n "$PACKAGE_DIR" ]]; then
    rm -rf "$PACKAGE_DIR"
  fi
  if [[ "$RELEASE_COMPLETE" -eq 0 ]]; then
    cp "$VERSION_BACKUP_DIR/pyproject.toml" pyproject.toml
    cp "$VERSION_BACKUP_DIR/Info.plist" macos_app/Info.plist
    cp "$VERSION_BACKUP_DIR/manifest.json" chrome_extension/manifest.json
  fi
  if [[ -n "$VERSION_BACKUP_DIR" ]]; then
    rm -rf "$VERSION_BACKUP_DIR"
  fi
}
trap cleanup EXIT

.venv/bin/python scripts/set_version.py "$VERSION"
./scripts/parity_gate.sh

TEMP_DATA_DIR="$(mktemp -d)"
SMOKE_APP_BUNDLE="$TEMP_DATA_DIR/Moneta.app"
ditto "$APP_BUNDLE" "$SMOKE_APP_BUNDLE"
codesign --verify --deep --strict "$SMOKE_APP_BUNDLE"
SMOKE_PORT="$(.venv/bin/python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
MONETA_DATA_DIR="$TEMP_DATA_DIR" MONETA_PORT="$SMOKE_PORT" \
  "$SMOKE_APP_BUNDLE/Contents/MacOS/Moneta" >"$TEMP_DATA_DIR/smoke.log" 2>&1 &
APP_PID=$!
HEALTH_URL="http://127.0.0.1:$SMOKE_PORT/api/health"
for _ in {1..40}; do
  if curl --silent --fail --max-time 1 "$HEALTH_URL" >/dev/null; then
    break
  fi
  if ! kill -0 "$APP_PID" >/dev/null 2>&1; then
    cat "$TEMP_DATA_DIR/smoke.log" >&2
    echo "Moneta exited before its backend became healthy." >&2
    exit 1
  fi
  sleep 0.25
done
if ! curl --silent --fail --max-time 1 "$HEALTH_URL" >/dev/null; then
  cat "$TEMP_DATA_DIR/smoke.log" >&2
  echo "Moneta smoke test did not reach a healthy backend." >&2
  exit 1
fi
sleep 3
kill -0 "$APP_PID" >/dev/null 2>&1
codesign --verify --deep --strict "$APP_BUNDLE"

find "$APP_BUNDLE" -type f \( -name '*.zip' -o -name '*.tmp' \) -delete
mkdir -p "$DIST_DIR"
PACKAGE_DIR="$(mktemp -d)"
mkdir -p "$PACKAGE_DIR/Moneta"
ditto "$APP_BUNDLE" "$PACKAGE_DIR/Moneta/Moneta.app"
ditto "$ROOT_DIR/kindle_export" "$PACKAGE_DIR/Moneta/kindle_export"
ditto "$ROOT_DIR/chrome_extension" "$PACKAGE_DIR/Moneta/chrome_extension"
ditto "$ROOT_DIR/scripts" "$PACKAGE_DIR/Moneta/scripts"
cp "$ROOT_DIR/cli.py" "$ROOT_DIR/pyproject.toml" "$ROOT_DIR/requirements.txt" \
  "$ROOT_DIR/start.sh" "$ROOT_DIR/README.md" "$PACKAGE_DIR/Moneta/"
MAC_ZIP="$DIST_DIR/Moneta-v$VERSION-macos-arm64.zip"
EXT_ZIP="$DIST_DIR/Moneta-Kindle-Bridge-v$VERSION.zip"
ditto -c -k --sequesterRsrc --keepParent "$PACKAGE_DIR/Moneta" "$MAC_ZIP"
ditto -c -k --sequesterRsrc "$ROOT_DIR/chrome_extension" "$EXT_ZIP"
(cd "$DIST_DIR" && shasum -a 256 "$(basename "$MAC_ZIP")" > "$(basename "$MAC_ZIP").sha256")
(cd "$DIST_DIR" && shasum -a 256 "$(basename "$EXT_ZIP")" > "$(basename "$EXT_ZIP").sha256")

RELEASE_COMPLETE=1
echo "Created local ad-hoc release packages in $DIST_DIR"

if [[ "$PUBLISH_FLAG" == "--publish" ]]; then
  TAG="v$VERSION"
  gh release create "$TAG" \
    "$MAC_ZIP" "${MAC_ZIP}.sha256" \
    "$EXT_ZIP" "${EXT_ZIP}.sha256" \
    --title "Moneta $TAG" \
    --generate-notes
  echo "Published GitHub Release $TAG"
fi
