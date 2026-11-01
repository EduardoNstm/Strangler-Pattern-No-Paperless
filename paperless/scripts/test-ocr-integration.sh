#!/usr/bin/env bash
# Paperless entrypoint; suite selection, Compose lifecycle and reports live in OCR.
set +x
set -euo pipefail

export PAPERLESS_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 2; }
[[ -n "${OCR_REPO:-}" && -d "$OCR_REPO" ]] || fail 'Defina OCR_REPO para o checkout independente do OCR.'
export OCR_REPO="$(cd -- "$OCR_REPO" && pwd)"
[[ "$OCR_REPO" != "$PAPERLESS_REPO" ]] || fail 'OCR_REPO deve ser um checkout independente.'
runner="$OCR_REPO/scripts/test-ocr.sh"
[[ -f "$runner" ]] || fail 'Dependência INFRA-02 do OCR ausente: scripts/test-ocr.sh não encontrado na revisão selecionada.'

python_command=
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    python_command="$candidate"
    break
  fi
done
[[ -n "$python_command" ]] || fail 'Python >= 3.11 é necessário.'
command -v timeout >/dev/null 2>&1 || fail 'GNU timeout é necessário para limitar o processo externo.'

# Always replace inherited credentials; no personal dotenv is read.
read -r run_id PAPERLESS_OCR_POC_DB_PASSWORD PAPERLESS_OCR_POC_SECRET_KEY OCR_MOCK_DEV_TOKEN <<<"$(
  "$python_command" -c 'import secrets, uuid; print(uuid.uuid4().hex[:12], *(secrets.token_urlsafe(48) for _ in range(3)))'
)"
export PAPERLESS_OCR_POC_DB_PASSWORD PAPERLESS_OCR_POC_SECRET_KEY OCR_MOCK_DEV_TOKEN
export OCR_ENGINE="${OCR_ENGINE:-mock}"
export PAPERLESS_OCR_POC_PROJECT_NAME="${PAPERLESS_OCR_POC_PROJECT_NAME:-paperless-ocr-$run_id}"
export PAPERLESS_OCR_POC_VOLUME_NAMESPACE="${PAPERLESS_OCR_POC_VOLUME_NAMESPACE:-$PAPERLESS_OCR_POC_PROJECT_NAME-v2}"
export PAPERLESS_OCR_POC_HOST_PORT="${PAPERLESS_OCR_POC_HOST_PORT:-0}"
export OCR_E2E_TIMEOUT_SECONDS="${OCR_E2E_TIMEOUT_SECONDS:-360}"
export OCR_COMPOSE_WAIT_SECONDS="${OCR_COMPOSE_WAIT_SECONDS:-300}"
export OCR_E2E_PROCESS_MARGIN_SECONDS="${OCR_E2E_PROCESS_MARGIN_SECONDS:-90}"
export OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS="${OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS:-2400}"
export OCR_REPORTS_DIR="${OCR_REPORTS_DIR:-$PAPERLESS_REPO/tmp/ocr-integration}"
export OCR_UV_CACHE_DIR="${OCR_UV_CACHE_DIR:-$PAPERLESS_REPO/tmp/ocr-uv-cache}"
export PYTHONDONTWRITEBYTECODE=1
export UV_NO_DEFAULT_GROUPS=true
"$python_command" - <<'PY'
import math
import os

names = ("OCR_E2E_TIMEOUT_SECONDS", "OCR_COMPOSE_WAIT_SECONDS",
         "OCR_E2E_PROCESS_MARGIN_SECONDS", "OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS")
try:
    e2e, startup, margin, total = (float(os.environ[name]) for name in names)
    assert all(math.isfinite(value) and value > 0 for value in (e2e, startup, margin, total))
    assert startup.is_integer()
    assert total >= e2e + startup + margin + 60
except (ValueError, AssertionError):
    raise SystemExit('[FAIL] Timeouts devem ser finitos e positivos; o prazo externo deve incluir E2E, startup, margem e 60s para diagnóstico/limpeza.')
PY

# OCR requires a regular file; /dev/null is not accepted by its dotenv loader.
mkdir -p -- "$OCR_REPORTS_DIR"
empty_env="$OCR_REPORTS_DIR/.paperless-runner-empty.env"
: >"$empty_env"
cleanup=()
if [[ "${CI:-}" == true ]]; then cleanup=(--cleanup); fi
exec timeout --signal=TERM --kill-after=30s "$OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS" \
  bash "$runner" --suite integration --env-file "$empty_env" "$@" ${cleanup[@]+"${cleanup[@]}"}
