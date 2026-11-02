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

# Resolve CLI precedence here so the generated identity and delegated arguments
# describe exactly the same environment. Never allow a personal dotenv/suite.
engine="${OCR_ENGINE:-mock}"
project="${PAPERLESS_OCR_POC_PROJECT_NAME:-}"
namespace="${PAPERLESS_OCR_POC_VOLUME_NAMESPACE:-}"
reports="${OCR_REPORTS_DIR:-$PAPERLESS_REPO/tmp/ocr-integration}"
cleanup=()
while (( $# )); do
  case "$1" in
    --engine|--project-name|--volume-namespace|--reports-dir)
      (( $# >= 2 )) && [[ -n "$2" && "$2" != --* ]] || fail "Valor ausente para $1."
      case "$1" in
        --engine) engine="$2" ;;
        --project-name) project="$2" ;;
        --volume-namespace) namespace="$2" ;;
        --reports-dir) reports="$2" ;;
      esac
      shift 2 ;;
    --cleanup) cleanup=(--cleanup); shift ;;
    -h|--help)
      printf '%s\n' 'Uso: bash scripts/test-ocr-integration.sh [--engine mock|tesseract] [--project-name NOME] [--volume-namespace PROJETO-SUFIXO] [--reports-dir DIRETÓRIO] [--cleanup]'
      exit 0 ;;
    *) fail "Parâmetro não permitido no wrapper: $1. Use --help; credenciais e dotenv são sempre descartáveis." ;;
  esac
done
case "$engine" in mock|tesseract) ;; *) fail 'Motor deve ser mock ou tesseract.' ;; esac

# Always replace inherited credentials; no personal dotenv is read.
read -r run_id PAPERLESS_OCR_POC_DB_PASSWORD PAPERLESS_OCR_POC_SECRET_KEY OCR_MOCK_DEV_TOKEN <<<"$(
  "$python_command" -c 'import secrets, uuid; print(uuid.uuid4().hex[:12], *(secrets.token_urlsafe(48) for _ in range(3)))'
)"
export PAPERLESS_OCR_POC_DB_PASSWORD PAPERLESS_OCR_POC_SECRET_KEY OCR_MOCK_DEV_TOKEN
export OCR_ENGINE="$engine"
export PAPERLESS_OCR_POC_PROJECT_NAME="${project:-paperless-ocr-$run_id}"
export PAPERLESS_OCR_POC_VOLUME_NAMESPACE="${namespace:-$PAPERLESS_OCR_POC_PROJECT_NAME-v2}"
[[ "$PAPERLESS_OCR_POC_VOLUME_NAMESPACE" == "$PAPERLESS_OCR_POC_PROJECT_NAME-"* ]] ||
  fail 'Namespace deve começar por PROJETO-; selecione projeto e namespace exclusivos e consistentes.'
export PAPERLESS_OCR_POC_HOST_PORT="${PAPERLESS_OCR_POC_HOST_PORT:-0}"
export OCR_E2E_TIMEOUT_SECONDS="${OCR_E2E_TIMEOUT_SECONDS:-360}"
export OCR_COMPOSE_WAIT_SECONDS="${OCR_COMPOSE_WAIT_SECONDS:-300}"
export OCR_E2E_PROCESS_MARGIN_SECONDS="${OCR_E2E_PROCESS_MARGIN_SECONDS:-90}"
export OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS="${OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS:-2400}"
export OCR_REPORTS_DIR="$reports"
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
    scenarios = 2 if os.environ['OCR_ENGINE'] == 'tesseract' else 1
    assert total >= startup + scenarios * (e2e + margin + 60) + 60
except (ValueError, AssertionError):
    raise SystemExit('[FAIL] Timeouts devem ser finitos e positivos; o prazo externo deve incluir startup, cada cenário E2E com margem/recuperação e 60s para diagnóstico/limpeza.')
PY

# OCR requires a regular file; /dev/null is not accepted by its dotenv loader.
mkdir -p -- "$OCR_REPORTS_DIR"
OCR_REPORTS_DIR="$(cd -- "$OCR_REPORTS_DIR" && pwd)"
export OCR_REPORTS_DIR
empty_env="$(mktemp "$OCR_REPORTS_DIR/.empty-$run_id-XXXXXXXX.env")"
if [[ "${CI:-}" == true ]]; then cleanup=(--cleanup); fi
# GNU timeout signals the process group. OCR forwards TERM to its active child,
# writes interrupted metadata and attempts project-only cleanup in CI. KILL at
# 30s bounds a stuck trap; it cannot guarantee complete Docker cleanup.
exec timeout --signal=TERM --kill-after=30s "$OCR_INTEGRATION_PROCESS_TIMEOUT_SECONDS" \
  bash "$runner" --suite integration --env-file "$empty_env" \
  --engine "$OCR_ENGINE" --project-name "$PAPERLESS_OCR_POC_PROJECT_NAME" \
  --volume-namespace "$PAPERLESS_OCR_POC_VOLUME_NAMESPACE" --reports-dir "$OCR_REPORTS_DIR" \
  ${cleanup[@]+"${cleanup[@]}"}
