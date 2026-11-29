#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CICD_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PAPERLESS_ROOT="$(cd "${CICD_DIR}/../.." && pwd)"

ENV_FILE="${CICD_DIR}/.env"
TIMEOUT=60
INTERVAL=3

usage() {
  cat <<'EOF'
Uso: healthcheck.sh [opcoes]

Verifica a saude dos containers Docker e dos endpoints HTTP dos servicos
Paperless, OCR e Search implantados na VM da Azure.

Opcoes:
  --timeout <segundos>   Tempo maximo de espera por endpoint (padrao: 60)
  --env-file <caminho>   Arquivo .env a utilizar (padrao: prototype/ci-cd/.env)
  -h, --help             Exibe esta ajuda
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --timeout)
      [[ $# -ge 2 ]] || { echo "Erro: --timeout requer um numero em segundos." >&2; exit 2; }
      TIMEOUT="$2"
      shift 2
      ;;
    --env-file)
      [[ $# -ge 2 ]] || { echo "Erro: --env-file requer um caminho." >&2; exit 2; }
      ENV_FILE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Opcao desconhecida: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

read_env_var() {
  local key="$1"
  local default_val="$2"
  if [[ -f "${ENV_FILE}" ]]; then
    local val
    val="$(grep -E "^${key}=" "${ENV_FILE}" | tail -n 1 | cut -d'=' -f2- || true)"
    if [[ -n "${val}" ]]; then
      printf '%s' "${val}"
      return 0
    fi
  fi
  printf '%s' "${default_val}"
}

PAPERLESS_PORT="${PAPERLESS_DEPLOY_PORT:-$(read_env_var PAPERLESS_DEPLOY_PORT 18000)}"
OCR_PORT="${OCR_DEPLOY_PORT:-$(read_env_var OCR_DEPLOY_PORT 18080)}"
SEARCH_PORT="${SEARCH_DEPLOY_PORT:-$(read_env_var SEARCH_DEPLOY_PORT 18081)}"

http_status() {
  local url="$1"
  if command -v curl >/dev/null 2>&1; then
    local code
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 "${url}" 2>/dev/null || true)"
    printf '%s' "${code:-000}"
  else
    python3 - "${url}" <<'PY'
import sys
import urllib.error
import urllib.request

try:
    with urllib.request.urlopen(sys.argv[1], timeout=5) as resp:
        print(resp.status)
except urllib.error.HTTPError as exc:
    print(exc.code)
except Exception:
    print("000")
PY
  fi
}

wait_for_endpoint() {
  local name="$1"
  local url="$2"
  local expected_regex="$3"
  local deadline=$(( $(date +%s) + TIMEOUT ))
  local code="000"

  while (( $(date +%s) <= deadline )); do
    code="$(http_status "${url}")"
    if [[ "${code}" =~ ^(${expected_regex})$ ]]; then
      printf '[OK]   %-16s %s (HTTP %s)\n' "${name}" "${url}" "${code}"
      return 0
    fi
    sleep "${INTERVAL}"
  done

  printf '[FAIL] %-16s %s (ultimo HTTP %s; esperado: %s)\n' "${name}" "${url}" "${code}" "${expected_regex}" >&2
  return 1
}

COMPOSE_ENV_FILE="${ENV_FILE}"
if [[ ! -f "${COMPOSE_ENV_FILE}" ]]; then
  COMPOSE_ENV_FILE="${CICD_DIR}/.env.example"
fi

COMPOSE_FILES=(
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.ocr-poc-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-build.yml"
  -f "${CICD_DIR}/docker-compose.override.yml"
)

echo "[healthcheck] Status dos containers na VM da Azure:"
(
  cd "${PAPERLESS_ROOT}"
  docker compose --env-file "${COMPOSE_ENV_FILE}" "${COMPOSE_FILES[@]}" ps
) || true

echo "[healthcheck] Validando endpoints HTTP (timeout=${TIMEOUT}s)..."
FAILED=0

wait_for_endpoint "ocr-service"    "http://127.0.0.1:${OCR_PORT}/health"                "200"           || FAILED=1
wait_for_endpoint "search-service" "http://127.0.0.1:${SEARCH_PORT}/health/ready"       "200"           || FAILED=1
wait_for_endpoint "paperless-api"  "http://127.0.0.1:${PAPERLESS_PORT}/api/documents/"  "200|401|403"   || FAILED=1

if [[ "${FAILED}" -ne 0 ]]; then
  echo "[healthcheck] Falha em um ou mais servicos na VM da Azure." >&2
  exit 1
fi

echo "[healthcheck] Todos os servicos na VM da Azure responderam com sucesso."
