#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CICD_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PAPERLESS_ROOT="$(cd "${CICD_DIR}/../.." && pwd)"
TESTS_DIR="${PAPERLESS_ROOT}/prototype/tests"

RUN_ID="${CI_JOB_ID:-local}-$(date +%s)"
PROJECT_NAME="lab9-e2e-${RUN_ID}"
VOLUME_NAMESPACE="${PROJECT_NAME}-v1"
WORK_DIR="${PAPERLESS_ROOT}/tmp/ci-e2e-${RUN_ID}"
OCR_ENV_FILE="${WORK_DIR}/.env.ocr-poc"
SEARCH_ENV_FILE="${WORK_DIR}/.env.search-integration"
NETWORK_NAME="${PROJECT_NAME}_ocr-poc-ui"
CONNECTED_SELF=false
SELF_CID=""

resolve_self_container_id() {
  local cid=""
  cid="$(grep -oE '/containers/[0-9a-f]{64}/' /proc/self/mountinfo 2>/dev/null | head -n 1 | grep -oE '[0-9a-f]{64}' || true)"
  if [[ -z "${cid}" ]]; then
    cid="$(grep -oE '[0-9a-f]{64}' /proc/self/cgroup 2>/dev/null | head -n 1 || true)"
  fi
  if [[ -z "${cid}" ]]; then
    local host
    host="$(hostname)"
    cid="$(docker ps --no-trunc -q 2>/dev/null | while read -r id; do
      if [[ "$(docker inspect -f '{{.Config.Hostname}}' "${id}" 2>/dev/null || true)" == "${host}" ]]; then
        printf '%s\n' "${id}"
        break
      fi
    done)"
  fi
  printf '%s' "${cid}"
}

COMPOSE_FILES=(
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.ocr-poc-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-integration.yml"
)

cleanup() {
  set +e
  if [[ "${CONNECTED_SELF}" == "true" && -n "${SELF_CID}" ]]; then
    docker network disconnect -f "${NETWORK_NAME}" "${SELF_CID}" >/dev/null 2>&1 || true
  fi
  if [[ -f "${OCR_ENV_FILE}" && -f "${SEARCH_ENV_FILE}" ]]; then
    (
      cd "${PAPERLESS_ROOT}"
      docker compose \
        --env-file "${OCR_ENV_FILE}" \
        --env-file "${SEARCH_ENV_FILE}" \
        "${COMPOSE_FILES[@]}" \
        down -v --remove-orphans >/dev/null 2>&1 || true
    )
  fi
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

mkdir -p "${WORK_DIR}"

python3 - "${PAPERLESS_ROOT}" "${OCR_ENV_FILE}" "${SEARCH_ENV_FILE}" "${PROJECT_NAME}" "${VOLUME_NAMESPACE}" <<'PY'
import json
import os
import pathlib
import secrets
import sys

root = pathlib.Path(sys.argv[1])
ocr_env = pathlib.Path(sys.argv[2])
search_env = pathlib.Path(sys.argv[3])
project = sys.argv[4]
namespace = sys.argv[5]

db_pass = secrets.token_hex(16)
secret_key = secrets.token_hex(24)
ocr_token = secrets.token_hex(16)
search_token = secrets.token_hex(16)

base_url = "http://paperless:8000" if pathlib.Path("/.dockerenv").exists() else "http://127.0.0.1:18000"
host_port = "0" if pathlib.Path("/.dockerenv").exists() else "18000"

ocr_lines = [
    f"PAPERLESS_OCR_POC_PROJECT_NAME={project}",
    f"PAPERLESS_OCR_POC_VOLUME_NAMESPACE={namespace}",
    f"PAPERLESS_OCR_POC_HOST_PORT={host_port}",
    f"PAPERLESS_OCR_POC_URL={base_url}",
    f"PAPERLESS_OCR_POC_DB_PASSWORD={db_pass}",
    f"PAPERLESS_OCR_POC_SECRET_KEY={secret_key}",
    f"OCR_MOCK_DEV_TOKEN={ocr_token}",
    "OCR_ENGINE=tesseract",
    "OCR_ENGINE_LANGUAGE=por+eng",
    "PAPERLESS_OCR_ACL_ENABLED=true",
    f"PAPERLESS_INTEGRATION_IMAGE={os.environ.get('PAPERLESS_INTEGRATION_IMAGE', 'paperless-integration:local')}",
    f"OCR_SERVICE_IMAGE={os.environ.get('OCR_SERVICE_IMAGE', 'paperless-ocr:tesseract')}",
]
ocr_env.write_text("\n".join(ocr_lines) + "\n", encoding="utf-8")

creds = json.dumps(
    {
        "paperless": {
            "token": search_token,
            "permissions": [
                "search:read",
                "search:index",
                "search:delete",
                "search:suggest",
                "search:similar",
                "search:inspect",
                "search:rebuild",
            ],
        }
    },
    separators=(",", ":"),
)
search_lines = [
    f"SEARCH_SERVICE_IMAGE={os.environ.get('SEARCH_SERVICE_IMAGE', 'search-service:local')}",
    f"PAPERLESS_SEARCH_SERVICE_TOKEN={search_token}",
    f"SEARCH_SERVICE_CREDENTIALS='{creds}'",
    "PAPERLESS_SEARCH_MODE=legacy",
    "PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED=true",
    "PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED=true",
]
search_env.write_text("\n".join(search_lines) + "\n", encoding="utf-8")
PY

echo "[ci-e2e] Subindo stack isolada ${PROJECT_NAME}..."
(
  cd "${PAPERLESS_ROOT}"
  docker compose \
    --env-file "${OCR_ENV_FILE}" \
    --env-file "${SEARCH_ENV_FILE}" \
    "${COMPOSE_FILES[@]}" \
    up -d --no-build --wait --wait-timeout 240
)

if [[ -f /.dockerenv ]]; then
  SELF_CID="$(resolve_self_container_id)"
  if [[ -z "${SELF_CID}" ]]; then
    echo "Erro: nao foi possivel resolver o ID do container CI no Docker." >&2
    exit 1
  fi
  echo "[ci-e2e] Conectando container CI (${SELF_CID:0:12}) na rede ${NETWORK_NAME}..."
  docker network connect "${NETWORK_NAME}" "${SELF_CID}"
  CONNECTED_SELF=true
  export PAPERLESS_URL="http://paperless:8000"
else
  export PAPERLESS_URL="http://127.0.0.1:18000"
fi

export PAPERLESS_POC_ENV_FILE="${OCR_ENV_FILE}"
export PAPERLESS_SEARCH_ENV_FILE="${SEARCH_ENV_FILE}"

echo "[ci-e2e] Preparando ambiente pytest + Playwright em prototype/tests/.venv..."
UV_CACHE_DIR="${PAPERLESS_ROOT}/.cache/uv" \
  UV_PROJECT_ENVIRONMENT="${TESTS_DIR}/.venv" \
  uv sync --locked --no-install-project --project "${TESTS_DIR}"

"${TESTS_DIR}/.venv/bin/python" -m playwright install --with-deps chromium

echo "[ci-e2e] Executando suíte de contrato + E2E..."
bash "${SCRIPT_DIR}/run-tests.sh" --suite all
