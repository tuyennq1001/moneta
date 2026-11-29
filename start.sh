#!/usr/bin/env zsh
set -euo pipefail

cd "$(dirname "$0")"

DEV_MODE=0
if [ "${1:-}" = "--dev" ]; then
  DEV_MODE=1
  shift
fi

if [ ! -d ".venv" ]; then
  echo "📦 Đang tạo môi trường Python (.venv)..."
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv
    uv pip install --python .venv/bin/python -r requirements.txt
  else
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
  fi
fi

if [ "$DEV_MODE" -eq 1 ] && [ -d "build/dev/Moneta Dev.app" ]; then
  exec open "build/dev/Moneta Dev.app"
fi

if [ "$DEV_MODE" -eq 0 ] && [ -d "Moneta.app" ]; then
  exec open "Moneta.app"
fi

if [ "$DEV_MODE" -eq 1 ]; then
  exec .venv/bin/python cli.py ui --dev "$@"
fi

exec .venv/bin/python cli.py ui "$@"
