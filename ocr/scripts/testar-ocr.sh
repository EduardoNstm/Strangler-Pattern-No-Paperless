#!/usr/bin/env bash
set -euo pipefail

OCR_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

# No Git Bash o Docker quer o caminho em formato Windows, e a conversão automática do MSYS estragaria o lado de dentro do contêiner.
export MSYS_NO_PATHCONV=1
caminho() {
  if command -v cygpath > /dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi
}

CONTEXTO="$(caminho "$OCR_REPO/services/ocr-mock")"
TESTES="$(caminho "$OCR_REPO/services/ocr-mock/tests")"
PROVA="$(caminho "$OCR_REPO/scripts/ocr-arquivo.py")"

printf 'OCR — teste dos dois motores\n\n'

printf '[1/5] construindo a imagem do motor mock\n'
docker build --quiet --build-arg OCR_ENGINE=mock -t ocr-engine:mock "$CONTEXTO" > /dev/null
printf '      imagem de %s\n\n' "$(docker images --format '{{.Size}}' ocr-engine:mock)"

printf '[2/5] construindo a imagem do motor real\n'
docker build --quiet --build-arg OCR_ENGINE=tesseract -t ocr-engine:tesseract "$CONTEXTO" > /dev/null
printf '      imagem de %s\n\n' "$(docker images --format '{{.Size}}' ocr-engine:tesseract)"

passo=3
for motor in mock tesseract; do
  printf '[%d/5] suíte do contrato no motor %s\n' "$passo" "$motor"
  docker run --rm --network none -v "$TESTES:/app/tests:ro" \
    "ocr-engine:$motor" python -m unittest discover -s /app/tests 2>&1 | tail -3
  passo=$((passo + 1))
done

printf '[5/5] prova de que o motor real leu o documento\n'
docker run --rm --network none -e OCR_PROVA=1 -v "$PROVA:/ocr-arquivo.py:ro" \
  ocr-engine:tesseract python /ocr-arquivo.py ignorado /tmp/prova

printf '\n[PASS] mesmo contrato, mesma suíte, dois motores\n'
