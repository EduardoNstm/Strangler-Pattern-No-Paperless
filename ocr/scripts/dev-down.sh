#!/usr/bin/env bash
set -euo pipefail

OCR_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$OCR_REPO/docker/compose/docker-compose.mock.yml"
PROJECT="paperless-ocr-dev"

export OCR_MOCK_DEV_TOKEN="${OCR_MOCK_DEV_TOKEN:-ignorado-no-down}"

docker compose --project-name "$PROJECT" -f "$COMPOSE_FILE" down --remove-orphans
printf '[PASS] ambiente de desenvolvimento derrubado\n'
