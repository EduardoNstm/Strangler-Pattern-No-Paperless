#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# Alias histórico: agora testa somente a ACL, sem iniciar o Compose/E2E.
exec bash "$SCRIPT_DIR/test-ocr.sh" --suite acl "$@"
