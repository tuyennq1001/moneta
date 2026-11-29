#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT_DIR/macos_app/AppIcon.png"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/moneta-icon.XXXXXX")"
ICONSET="$TEMP_DIR/AppIcon.iconset"
mkdir -p "$ICONSET"
trap 'rm -rf "$TEMP_DIR"' EXIT

for size in 16 32 128 256 512; do
  double=$((size * 2))
  sips -z "$size" "$size" "$SOURCE" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
  sips -z "$double" "$double" "$SOURCE" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done

iconutil -c icns "$ICONSET" -o "$ROOT_DIR/macos_app/AppIcon.icns"
