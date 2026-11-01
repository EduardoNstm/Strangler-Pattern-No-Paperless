#!/usr/bin/env bash
set -euo pipefail

OCR_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
IDIOMA="${OCR_IDIOMA:-por+eng}"

# No Git Bash o Docker quer o caminho em formato Windows, e a conversão automática do MSYS estragaria o lado de dentro do contêiner.
export MSYS_NO_PATHCONV=1
caminho() {
  if command -v cygpath > /dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi
}

ESCANEAR=0
if [[ "${1:-}" == "--escanear" ]]; then
  ESCANEAR=1
  shift
fi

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

if ! docker image inspect ocr-engine:tesseract > /dev/null 2>&1; then
  printf '[INFO] construindo a imagem do motor real, só na primeira vez\n'
  docker build --quiet --build-arg OCR_ENGINE=tesseract \
    -t ocr-engine:tesseract "$(caminho "$OCR_REPO/services/ocr-mock")" > /dev/null
fi

docker run --rm --network none \
  -e "OCR_ESCANEAR=$ESCANEAR" \
  -v "$(caminho "$ORIGEM_HOST"):$ORIGEM_CONTAINER:ro" \
  -v "$(caminho "$OCR_REPO/saida"):/saida" \
  -v "$(caminho "$OCR_REPO/scripts/ocr-arquivo.py"):/ocr-arquivo.py:ro" \
  ocr-engine:tesseract python /ocr-arquivo.py "$ORIGEM_CONTAINER" /saida "$IDIOMA"

printf '\nResultados em %s\n' "$OCR_REPO/saida"
