#!/usr/bin/env bash
set -euo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/ocr-common.sh"
COMPOSE_FILE="$OCR_REPO/docker/compose/docker-compose.mock.yml"
ENV_FILE="${OCR_ENV_FILE:-$OCR_REPO/.env}"

# Permite encerrar o projeto mesmo se o .env local já tiver sido removido.
if [[ ! -f "$ENV_FILE" ]]; then
  ENV_FILE="$OCR_REPO/.env.example"
fi
ocr_python
ocr_load_env "$ENV_FILE"
PROJECT="${PAPERLESS_OCR_POC_PROJECT_NAME:-paperless-ocr-dev}"
ocr_name projeto "$PROJECT"
export OCR_MOCK_DEV_TOKEN="${OCR_MOCK_DEV_TOKEN:-ignorado-no-down}"
ocr_daemon
ocr_require docker
COMPOSE_FILE="$(ocr_docker_path "$COMPOSE_FILE")"
ENV_FILE="$(ocr_docker_path "$ENV_FILE")"
COMPOSE=(ocr_docker compose --project-name "$PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE")

"${COMPOSE[@]}" down --remove-orphans
printf '[PASS] ambiente de desenvolvimento derrubado (projeto %s)\n' "$PROJECT"
