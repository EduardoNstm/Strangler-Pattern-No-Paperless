#!/usr/bin/env bash
set -euo pipefail

OCR_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PAPERLESS_REPO="${PAPERLESS_REPO:?Set PAPERLESS_REPO to the absolute Paperless checkout path}"
PAPERLESS_REPO="$(cd -- "$PAPERLESS_REPO" && pwd)"
COMPOSE_FILE="$PAPERLESS_REPO/docker/compose/docker-compose.ocr-poc-integration.yml"
PROJECT="paperless-ocr-poc-integration"

for variable in PAPERLESS_OCR_POC_DB_PASSWORD PAPERLESS_OCR_POC_SECRET_KEY OCR_MOCK_DEV_TOKEN; do
  if [[ -z "${!variable:-}" ]]; then
    printf '[FAIL] variável de desenvolvimento obrigatória ausente: %s\n' "$variable" >&2
    exit 2
  fi
done

if [[ ! -f "$COMPOSE_FILE" ]]; then
  printf '[FAIL] Compose isolado não encontrado em PAPERLESS_REPO: %s\n' "$COMPOSE_FILE" >&2
  exit 2
fi

export OCR_REPO PAPERLESS_REPO
export OCR_MOCK_SOURCE_DIR="$OCR_REPO/services/ocr-mock"
export PYTHONPATH="$OCR_REPO/packages/paperless-ocr-acl/src:$PAPERLESS_REPO/src${PYTHONPATH:+:$PYTHONPATH}"
export UV_CACHE_DIR="${OCR_UV_CACHE_DIR:-${TMPDIR:-/tmp}/paperless-ocr-poc-uv-cache}"

COMPOSE=(docker compose --project-name "$PROJECT" -f "$COMPOSE_FILE")
STARTED_AT=$SECONDS

printf 'OCR ACL — suíte pytest integrada\n'
printf 'Repos: OCR=%s | Paperless=%s\n' "$OCR_REPO" "$PAPERLESS_REPO"
printf 'Compose isolado: %s\n\n' "$PROJECT"

printf '[PASS] configuração dos checkouts e credenciais descartáveis presentes\n'
printf '[INFO] construindo/iniciando somente o projeto Compose de integração\n'
"${COMPOSE[@]}" up -d --build --wait
printf '[PASS] serviços isolados disponíveis\n\n'

set +e
uv run --project "$PAPERLESS_REPO" --group testing pytest \
  --color=no --tb=short -v -s \
  "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_parser.py" \
  "$OCR_REPO/services/ocr-mock/tests/test_server.py" \
  "$PAPERLESS_REPO/tests/integration/test_ocr_acl_e2e.py" \
  -o addopts=''
PYTEST_STATUS=$?
set -e

ELAPSED=$((SECONDS - STARTED_AT))
printf '\nTempo total: %ss\n' "$ELAPSED"
if (( PYTEST_STATUS == 0 )); then
  printf '[PASS] Status final: PASS\n'
  exit 0
fi
printf '[FAIL] Status final: FAIL (pytest exit %s)\n' "$PYTEST_STATUS"
exit "$PYTEST_STATUS"
