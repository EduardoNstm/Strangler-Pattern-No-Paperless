#!/usr/bin/env bash
set -euo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/ocr-common.sh"
IDIOMA="${OCR_IDIOMA:-por+eng}"

ESCANEAR=0
if [[ "${1:-}" == "--escanear" ]]; then
  ESCANEAR=1
  shift
fi
[[ $# -le 1 ]] || ocr_fail 'uso: ocr-arquivo.sh [--escanear] [arquivo-ou-pasta].'
ocr_daemon

mkdir -p "$OCR_REPO/entrada" "$OCR_REPO/saida"

if [[ $# -gt 0 ]]; then
  ORIGEM_HOST="$(cd -- "$(dirname -- "$1")" && pwd)/$(basename -- "$1")"
  ORIGEM_CONTAINER="/entrada/$(basename -- "$1")"
else
  ORIGEM_HOST="$OCR_REPO/entrada"
  ORIGEM_CONTAINER="/entrada"
fi

if [[ ! -e "$ORIGEM_HOST" ]]; then
  printf '[FAIL] não achei %s\n' "$ORIGEM_HOST" >&2
  exit 2
fi

# Imagem por execução para evitar sobrescrita durante testes paralelos.
RUN_IMAGE="${OCR_IMAGE:-ocr-arquivo:tesseract-$(date +%s)-$$}"
if ! ocr_docker image inspect "$RUN_IMAGE" > /dev/null 2>&1; then
  printf '[INFO] construindo a imagem isolada do motor real\n'
  ocr_docker build --quiet --build-arg OCR_ENGINE=tesseract \
    -t "$RUN_IMAGE" "$(ocr_docker_path "$OCR_REPO/services/ocr-mock")" > /dev/null
fi

ocr_docker run --rm --network none \
  -e "OCR_ESCANEAR=$ESCANEAR" \
  -v "$(ocr_docker_path "$ORIGEM_HOST"):$ORIGEM_CONTAINER:ro" \
  -v "$(ocr_docker_path "$OCR_REPO/saida"):/saida" \
  -v "$(ocr_docker_path "$OCR_REPO/scripts/ocr-arquivo.py"):/ocr-arquivo.py:ro" \
  "$RUN_IMAGE" python /ocr-arquivo.py "$ORIGEM_CONTAINER" /saida "$IDIOMA"

printf '\nResultados em %s\n' "$OCR_REPO/saida"
