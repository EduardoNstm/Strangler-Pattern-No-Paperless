#!/usr/bin/env bash
set -euo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/ocr-common.sh"
COMPOSE_FILE="$OCR_REPO/docker/compose/docker-compose.mock.yml"
ENV_FILE="${OCR_ENV_FILE:-$OCR_REPO/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  printf '[FAIL] .env ausente. Copie o modelo e preencha os valores:\n' >&2
  printf '       cp "%s/.env.example" "%s"\n' "$OCR_REPO" "$ENV_FILE" >&2
  exit 2
fi

ocr_python
ocr_load_env "$ENV_FILE"
PROJECT="${PAPERLESS_OCR_POC_PROJECT_NAME:-paperless-ocr-dev}"
ocr_name projeto "$PROJECT"
ocr_engine "${OCR_ENGINE:-mock}"
ocr_compose_tools
COMPOSE_FILE="$(ocr_docker_path "$COMPOSE_FILE")"
ENV_FILE="$(ocr_docker_path "$ENV_FILE")"
COMPOSE=(ocr_docker compose --project-name "$PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE")
EXPECTED_ENGINE="$(ocr_compose_check "${OCR_ENGINE:-mock}" "$PROJECT")"

printf 'OCR — ambiente de desenvolvimento\n'
printf 'Projeto Compose: %s\n' "$PROJECT"
printf 'Motor esperado: %s\n\n' "$EXPECTED_ENGINE"

printf '[INFO] construindo e iniciando o serviço\n'
"${COMPOSE[@]}" up -d --build --wait --wait-timeout 120
printf '[PASS] healthcheck verde\n'

printf '[INFO] conferindo /health e a identidade do motor\n'
"${COMPOSE[@]}" exec -T ocr-mock python - "$EXPECTED_ENGINE" <<'PY'
import json
import sys
import urllib.request

import engine

expected = sys.argv[1]
with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=5) as response:
    health = json.load(response)

# O health antigo não informa o motor. Nesse caso, consulte a aplicação,
# cuja seleção vem do OCR_ENGINE gravado no estágio da imagem.
names = {"ocr-mock": "mock", "ocrmypdf-tesseract": "tesseract"}
app_engine = names.get(engine.nome_do_motor(), "desconhecido")
observed = names.get(health.get("engine", engine.nome_do_motor()), "desconhecido")
print(f"Motor esperado: {expected}; motor observado: {observed}", flush=True)
if observed != expected or app_engine != expected:
    raise SystemExit("[FAIL] motor observado diverge do solicitado.")
if health.get("status") != "ok" or health.get("ready", True) is not True:
    raise SystemExit("[FAIL] aplicação sem prontidão no /health.")
PY
printf '[PASS] contrato respondendo com o motor solicitado\n\n'

printf 'A rede ocr-poc é interna: o serviço não publica porta no host.\n'
printf 'Quem consome usa PAPERLESS_OCR_ACL_ENDPOINT=http://ocr-mock:8080\n\n'
printf 'Logs:\n'
printf '  docker compose --project-name %q --env-file %q -f %q logs -f\n' "$PROJECT" "$ENV_FILE" "$COMPOSE_FILE"
printf 'Derrubar: bash "%s/scripts/dev-down.sh"\n' "$OCR_REPO"
