#!/usr/bin/env bash
# Read-only infrastructure validation of the team's consolidated OCR base.
set +x
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 2; }
command -v docker >/dev/null 2>&1 || fail 'Docker CLI is required.'
docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2+ is required.'
python_command=
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    python_command="$candidate"
    break
  fi
done
[[ -n "$python_command" ]] || fail 'Python >= 3.11 is required.'

env_args=()
check_images=false
mode_args=()
while (( $# )); do
  case "$1" in
    --env-file)
      (( $# >= 2 )) && [[ -f "$2" ]] || fail '--env-file requires an existing file.'
      env_args+=(--env-file "$(cd -- "$(dirname -- "$2")" && pwd)/$(basename -- "$2")")
      shift 2 ;;
    --check-images) check_images=true; shift ;;
    --build|--prebuilt|--tls) mode_args+=("$1"); shift ;;
    -h|--help)
      printf '%s\n' 'Usage: bash scripts/check-search-compose.sh --env-file .env.ocr-poc --env-file .env.search-integration [--build|--prebuilt] [--tls] [--check-images]'
      printf '%s\n' 'Validates configuration only. --check-images additionally inspects local Docker images.'
      exit 0 ;;
    *) fail 'Unknown argument. Use --help.' ;;
  esac
done
(( ${#env_args[@]} )) || fail 'Pass --env-file explicitly for reproducible interpolation.'
cd -- "$root"

exec "$python_command" "$root/scripts/check_search_compose.py" "$check_images" "${env_args[@]}" "${mode_args[@]}"
