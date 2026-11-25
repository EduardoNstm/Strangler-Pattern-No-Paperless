#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CICD_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PAPERLESS_ROOT="$(cd "${CICD_DIR}/../.." && pwd)"

ENV_FILE="${CICD_DIR}/.env"
REMOVE_VOLUMES=false

usage() {
  cat <<'EOF'
Uso: stop-stack.sh [opcoes]

Encerra e remove os containers da stack implantada na VM da Azure por deploy-azure.sh.

Opcoes:
  -v, --volumes          Remove tambem os volumes de dados (PostgreSQL, OpenSearch, media)
  --env-file <caminho>   Arquivo .env a utilizar (padrao: prototype/ci-cd/.env)
  -h, --help             Exibe esta ajuda
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -v|--volumes)
      REMOVE_VOLUMES=true
      shift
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

if [[ ! -f "${ENV_FILE}" ]]; then
  ENV_FILE="${CICD_DIR}/.env.example"
fi

COMPOSE_FILES=(
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.ocr-poc-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-build.yml"
  -f "${CICD_DIR}/docker-compose.override.yml"
)

DOWN_ARGS=(down --remove-orphans)
if [[ "${REMOVE_VOLUMES}" == "true" ]]; then
  DOWN_ARGS+=(--volumes)
fi

echo "[stop-stack] Encerrando stack na VM da Azure..."
(
  cd "${PAPERLESS_ROOT}"
  docker compose --env-file "${ENV_FILE}" "${COMPOSE_FILES[@]}" "${DOWN_ARGS[@]}"
)
echo "[stop-stack] Stack encerrada."
