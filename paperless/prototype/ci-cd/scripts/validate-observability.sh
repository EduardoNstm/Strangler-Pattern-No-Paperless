#!/usr/bin/env bash
set -euo pipefail

PAPERLESS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab9-observability.XXXXXX")"
trap 'rm -rf "${WORK_DIR}"' EXIT

python3 "${PAPERLESS_ROOT}/scripts/prepare_observability.py" \
  --search-env-file "${PAPERLESS_ROOT}/prototype/ci-cd/.env.example" \
  --output "${WORK_DIR}/private" >/dev/null

TEST_REVISION="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
env \
  PAPERLESS_INTEGRATION_IMAGE="paperless:git-${TEST_REVISION}" \
  OCR_SERVICE_IMAGE="ocr:git-${TEST_REVISION}" \
  SEARCH_SERVICE_IMAGE="search:git-${TEST_REVISION}" \
  PAPERLESS_REVISION="${TEST_REVISION}" \
  OCR_REVISION="${TEST_REVISION}" \
  SEARCH_REVISION="${TEST_REVISION}" \
  python3 "${PAPERLESS_ROOT}/scripts/check_search_compose.py" \
  --env-file "${PAPERLESS_ROOT}/prototype/ci-cd/.env.example" \
  --env-file "${WORK_DIR}/private/observability.env" \
  --prebuilt \
  --observability
