#!/usr/bin/env bash
set -euo pipefail

PAPERLESS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
SERVICES=("$@")
if [[ ${#SERVICES[@]} -eq 0 ]]; then
  echo "Uso: build-images.sh <paperless|ocr-mock|search-service> [...]" >&2
  exit 2
fi

for service in "${SERVICES[@]}"; do
  case "${service}" in
    paperless|ocr-mock|search-service) ;;
    *) echo "Serviço desconhecido: ${service}" >&2; exit 2 ;;
  esac
done

COMPOSE_FILES=(
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.ocr-poc-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-integration.yml"
  -f "${PAPERLESS_ROOT}/docker/compose/docker-compose.search-build.yml"
  -f "${PAPERLESS_ROOT}/prototype/ci-cd/docker-compose.override.yml"
)

WORKSPACE_ROOT="$(dirname "${PAPERLESS_ROOT}")"
CLEANUP_DIRS=()
cleanup() {
  for dir in "${CLEANUP_DIRS[@]}"; do
    if [[ -n "${dir}" && -d "${dir}" ]]; then
      rm -rf "${dir}"
    fi
  done
}
trap cleanup EXIT

if [[ "$*" == *paperless* || "$*" == *ocr-mock* ]]; then
  if [[ -n "${CI_JOB_ID:-}" && -n "${OCR_CI_REPOSITORY_URL:-}" ]]; then
    OCR_REPO="$(bash "${PAPERLESS_ROOT}/prototype/ci-cd/scripts/checkout-service.sh" ocr)"
    CLEANUP_DIRS+=("${OCR_REPO}")
  else
    OCR_REPO="${OCR_REPO:-${WORKSPACE_ROOT}/ocr}"
    if [[ ! -d "${OCR_REPO}/packages/paperless-ocr-acl" || ! -d "${OCR_REPO}/services/ocr-mock" ]]; then
      OCR_REPO="$(bash "${PAPERLESS_ROOT}/prototype/ci-cd/scripts/checkout-service.sh" ocr)"
      CLEANUP_DIRS+=("${OCR_REPO}")
    fi
  fi
  export OCR_REPO
fi
if [[ "$*" == *search-service* ]]; then
  if [[ -n "${CI_JOB_ID:-}" && -n "${SEARCH_CI_REPOSITORY_URL:-}" ]]; then
    SEARCH_REPO="$(bash "${PAPERLESS_ROOT}/prototype/ci-cd/scripts/checkout-service.sh" search)"
    CLEANUP_DIRS+=("${SEARCH_REPO}")
  else
    SEARCH_REPO="${SEARCH_REPO:-${WORKSPACE_ROOT}/search}"
    if [[ ! -f "${SEARCH_REPO}/Dockerfile" ]]; then
      SEARCH_REPO="$(bash "${PAPERLESS_ROOT}/prototype/ci-cd/scripts/checkout-service.sh" search)"
      CLEANUP_DIRS+=("${SEARCH_REPO}")
    fi
  fi
  export SEARCH_REPO
fi

echo "[build-images] Construindo: ${SERVICES[*]}"
docker compose \
  --env-file "${PAPERLESS_ROOT}/prototype/ci-cd/.env.example" \
  "${COMPOSE_FILES[@]}" \
  build "${SERVICES[@]}"
