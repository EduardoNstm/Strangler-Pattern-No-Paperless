#!/usr/bin/env bash
# Works from any directory; the Python runner also supports native Windows.
set +x
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    exec "$candidate" "$root/scripts/search_integration_ci.py" "$@"
  fi
done
printf '[FAIL] Python >= 3.11 is required.\n' >&2
exit 2
