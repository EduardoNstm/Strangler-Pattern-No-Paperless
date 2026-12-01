#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export UV_LINK_MODE=copy
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PWD/.uv-cache}"
command -v uv >/dev/null || { echo 'uv is required.' >&2; exit 2; }
uv sync --locked
exec uv run --no-sync python -m benchmarks "$@"
