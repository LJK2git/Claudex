#!/usr/bin/env bash
set -euo pipefail

# Resolve the real repo directory even when this script is invoked via a symlink.
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
PYTHON="$DIR/venv/bin/python"

if [ ! -x "$PYTHON" ]; then
  echo "Claudex venv not found: $PYTHON" >&2
  echo "Create it with: python3 -m venv \"$DIR/venv\" && \"$DIR/venv/bin/pip\" install -r \"$DIR/requirements.txt\"" >&2
  exit 1
fi

exec "$PYTHON" "$DIR/claude_ai_client.py" "$@"
