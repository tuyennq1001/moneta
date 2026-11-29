#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ ! -x .venv/bin/pytest || ! -x .venv/bin/python ]]; then
  echo "Create the project virtual environment first with ./start.sh" >&2
  exit 1
fi

TEST_DATA_DIR="$(mktemp -d)"
trap 'rm -rf "$TEST_DATA_DIR"' EXIT
MONETA_DATA_DIR="$TEST_DATA_DIR" .venv/bin/python -m pytest -q
.venv/bin/python -m compileall -q cli.py kindle_export tests scripts
for js_file in chrome_extension/*.js; do
  node --check "$js_file"
done
.venv/bin/python scripts/validate_extension.py
./scripts/build_macos.sh debug
./scripts/build_macos.sh release

echo "Moneta parity gate passed."
