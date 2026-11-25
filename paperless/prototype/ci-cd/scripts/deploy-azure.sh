#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CICD_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PAPERLESS_ROOT="$(cd "${CICD_DIR}/../.." && pwd)"

ENV_FILE="${CICD_DIR}/.env"
BUILD_FLAG="--build"
OCR_ENGINE_OVERRIDE=""
SKIP_HEALTHCHECK=false
WAIT_TIMEOUT=300

usage() {
  cat <<'EOF'
Uso: deploy-azure.sh [opcoes]

Executa o deploy automatizado da stack integrada (Paperless + OCR + Search +
PostgreSQL + Redis + OpenSearch) na VM da Azure utilizando docker-compose.override.yml
e valida a saude dos servicos via healthcheck.sh.

Opcoes:
  --no-build               Nao executa rebuild das imagens (usa imagens ja construidas/baixadas)
  --engine <mock|tesseract> Define o motor OCR (sobrescreve OCR_ENGINE)
  --env-file <caminho>     Arquivo .env a utilizar (padrao: prototype/ci-cd/.env)
  --timeout <segundos>     Timeout de espera do docker compose --wait (padrao: 300)
  --skip-healthcheck       Pula a verificacao final via healthcheck.sh
  -h, --help               Exibe esta ajuda
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-build)
      BUILD_FLAG=""
      shift
      ;;
    --engine)
      [[ $# -ge 2 ]] || { echo "Erro: --engine requer um valor (mock|tesseract)." >&2; exit 2; }
      OCR_ENGINE_OVERRIDE="$2"
      shift 2
      ;;
    --env-file)
      [[ $# -ge 2 ]] || { echo "Erro: --env-file requer um caminho." >&2; exit 2; }
      ENV_FILE="$2"
      shift 2
      ;;
    --timeout)
      [[ $# -ge 2 ]] || { echo "Erro: --timeout requer um numero em segundos." >&2; exit 2; }
      WAIT_TIMEOUT="$2"
      shift 2
      ;;
    --skip-healthcheck)
      SKIP_HEALTHCHECK=true
      shift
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

generate_env_file() {
  local template="${CICD_DIR}/.env.example"
  local target="$1"

  if [[ ! -f "${template}" ]]; then
    echo "Erro: template ${template} nao encontrado." >&2
    exit 1
  fi

  echo "[deploy-azure] Gerando ${target} com credenciais de ambiente na VM..."
  python3 - "${template}" "${target}" <<'PY'
import pathlib
import secrets
import sys

template_path = pathlib.Path(sys.argv[1])
target_path = pathlib.Path(sys.argv[2])

content = template_path.read_text(encoding="utf-8")
replacements = {
    "CHANGE_ME_AZURE_DB_PASSWORD_32CHARS": secrets.token_hex(16),
    "CHANGE_ME_AZURE_SECRET_KEY_32CHARS": secrets.token_hex(24),
    "CHANGE_ME_AZURE_OCR_TOKEN_32CHARS": secrets.token_hex(16),
    "CHANGE_ME_AZURE_SEARCH_TOKEN_32CHARS": secrets.token_hex(16),
}
for placeholder, value in replacements.items():
    content = content.replace(placeholder, value)

target_path.write_text(content, encoding="utf-8")
PY
  chmod 600 "${target}"
}

if [[ ! -f "${ENV_FILE}" ]]; then
  generate_env_file "${ENV_FILE}"
fi

if [[ -n "${OCR_ENGINE_OVERRIDE}" ]]; then
  if [[ "${OCR_ENGINE_OVERRIDE}" != "mock" && "${OCR_ENGINE_OVERRIDE}" != "tesseract" ]]; then
    echo "Erro: --engine deve ser 'mock' ou 'tesseract'." >&2
    exit 2
  fi
  export OCR_ENGINE="${OCR_ENGINE_OVERRIDE}"
fi

COMPOSE_FILES=(
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.ocr-poc-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-build.yml"
  -f "${CICD_DIR}/docker-compose.override.yml"
)

echo "[deploy-azure] Implantando stack integrada na VM da Azure (env: ${ENV_FILE})..."
UP_ARGS=(up -d --wait --wait-timeout "${WAIT_TIMEOUT}")
if [[ -n "${BUILD_FLAG}" ]]; then
  UP_ARGS+=(--build)
fi

(
  cd "${PAPERLESS_ROOT}"
  docker compose --env-file "${ENV_FILE}" "${COMPOSE_FILES[@]}" "${UP_ARGS[@]}"
)

if [[ "${SKIP_HEALTHCHECK}" == "false" ]]; then
  echo "[deploy-azure] Executando verificacao de healthcheck pos-deploy..."
  bash "${SCRIPT_DIR}/healthcheck.sh" --env-file "${ENV_FILE}"
fi

echo "[deploy-azure] Deploy na VM da Azure concluido com sucesso."
