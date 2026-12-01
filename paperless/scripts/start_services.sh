#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# Explicit --env-file and --build/--prebuilt are required; no personal .env.
for python_command in python3 python; do
  if command -v "$python_command" >/dev/null 2>&1 &&
      "$python_command" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    exec "$python_command" "$root/scripts/start_service_composition.py" "$@"
  fi
done
printf '%s\n' 'Python >= 3.11 is required.' >&2
exit 2
