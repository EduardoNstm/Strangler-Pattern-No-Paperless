#!/usr/bin/env bash
set -euo pipefail

OCR_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$OCR_REPO/docker/compose/docker-compose.mock.yml"
PROJECT="paperless-ocr-dev"
ENV_FILE="$OCR_REPO/.env"

if [[ ! -f "$ENV_FILE" ]]; then
  printf '[FAIL] .env ausente. Copie o modelo e preencha os valores:\n' >&2
  printf '       cp %s/.env.example %s\n' "$OCR_REPO" "$ENV_FILE" >&2
  exit 2
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

if [[ -z "${OCR_MOCK_DEV_TOKEN:-}" ]]; then
  printf '[FAIL] OCR_MOCK_DEV_TOKEN vazio no .env. Gere um valor descartável:\n' >&2
  printf '       python -c "import secrets; print(secrets.token_urlsafe(32))"\n' >&2
  exit 2
fi

COMPOSE=(docker compose --project-name "$PROJECT" -f "$COMPOSE_FILE")

printf 'OCR Mock — ambiente de desenvolvimento\n'
printf 'Projeto Compose: %s\n\n' "$PROJECT"

printf '[INFO] construindo e iniciando o serviço\n'
"${COMPOSE[@]}" up -d --build --wait
printf '[PASS] healthcheck verde\n'

printf '[INFO] conferindo /health de dentro da rede isolada\n'
"${COMPOSE[@]}" exec -T ocr-mock python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=5).read().decode())"
printf '[PASS] contrato respondendo\n\n'

printf 'A rede ocr-poc é interna: o serviço não publica porta no host.\n'
printf 'Quem consome usa o nome do serviço, como no compose de integração:\n'
printf '  PAPERLESS_OCR_ACL_ENDPOINT=http://ocr-mock:8080\n\n'
printf 'Chamar de fora  docker compose --project-name %s -f %s exec ocr-mock python -c ...\n' "$PROJECT" "$COMPOSE_FILE"
printf 'Logs com        docker compose --project-name %s -f %s logs -f\n' "$PROJECT" "$COMPOSE_FILE"
printf 'Derrubar        ./scripts/dev-down.sh\n'
