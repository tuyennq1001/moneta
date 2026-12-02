#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIGURATION="${1:-}"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT_DIR/pyproject.toml" | head -n 1)"

if [[ -z "$VERSION" ]]; then
  echo "Could not read project version from pyproject.toml" >&2
  exit 1
fi

case "$CONFIGURATION" in
  debug)
    APP_BUNDLE="$ROOT_DIR/build/dev/Moneta Dev.app"
    BUNDLE_ID="com.moneta.app.dev"
    DISPLAY_NAME="Moneta Dev"
    DATA_DIR="$ROOT_DIR/data-dev"
    SWIFT_FLAGS=(-D DEBUG -Onone)
    ;;
  release)
    APP_BUNDLE="$ROOT_DIR/Moneta.app"
    BUNDLE_ID="com.moneta.app"
    DISPLAY_NAME="Moneta"
    DATA_DIR="${MONETA_DATA_DIR:-$ROOT_DIR/data}"
    SWIFT_FLAGS=(-O)
    ;;
  *)
    echo "Usage: $0 {debug|release}" >&2
    exit 2
    ;;
esac

if [[ "$DATA_DIR" != /* ]]; then
  DATA_DIR="$ROOT_DIR/$DATA_DIR"
fi

CONTENTS="$APP_BUNDLE/Contents"
rm -rf "$APP_BUNDLE"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources"
"$ROOT_DIR/scripts/build_app_icon.sh"
swiftc "${SWIFT_FLAGS[@]}" -framework Cocoa -framework WebKit \
  "$ROOT_DIR/macos_app/main.swift" -o "$CONTENTS/MacOS/Moneta"
cp "$ROOT_DIR/macos_app/Info.plist" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier $BUNDLE_ID" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleName $DISPLAY_NAME" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName $DISPLAY_NAME" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Add :MonetaProjectDirectory string $ROOT_DIR" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Add :MonetaDataDirectory string $DATA_DIR" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $VERSION" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$CONTENTS/Info.plist"
if [[ -f "$ROOT_DIR/macos_app/AppIcon.icns" ]]; then
  cp "$ROOT_DIR/macos_app/AppIcon.icns" "$CONTENTS/Resources/AppIcon.icns"
fi
codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"
echo "Built and ad-hoc signed: $APP_BUNDLE"
