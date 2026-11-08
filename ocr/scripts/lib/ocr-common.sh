#!/usr/bin/env bash
# Biblioteca dos runners; os entrypoints ativam set -euo pipefail.
OCR_REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
OCR_SUPPORT="$OCR_REPO/scripts/ocr_test_support.py"

ocr_fail() { printf '[FAIL] %s\n' "$*" >&2; exit 2; }
ocr_require() { command -v "$1" >/dev/null 2>&1 || ocr_fail "ferramenta obrigatória ausente: $1"; }
ocr_python() {
  local candidate
  local candidates=(python3 python)
  if ocr_windows_shell; then candidates=(python python3); fi
  for candidate in "${candidates[@]}"; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
      PYTHON="$candidate"
      return
    fi
  done
  ocr_fail 'Python >= 3.11 é necessário para configuração e relatórios.'
}
ocr_windows_shell() {
  case "${OSTYPE:-}" in msys*|mingw*|cygwin*) return 0 ;; *) return 1 ;; esac
}
ocr_docker() {
  if ocr_windows_shell; then
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' docker "$@"
  else
    docker "$@"
  fi
}
ocr_docker_path() {
  if ocr_windows_shell; then cygpath -am "$1"; else printf '%s' "$1"; fi
}
ocr_paperless_platform() {
  if ocr_windows_shell || [[ "${OS:-}" == Windows_NT ]]; then
    ocr_fail 'ACL e integration exigem Linux/macOS ou WSL2 com uv e dependências do Paperless; o lockfile não suporta Windows nativo.'
  fi
  case "$OSTYPE" in linux*|darwin*) ;; *) ocr_fail 'plataforma não suportada para o ambiente Paperless.' ;; esac
}
ocr_name() {
  [[ "$2" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] ||
    ocr_fail "$1 deve ter 1–63 caracteres: minúsculas, dígitos, _ ou -, começando por letra/dígito."
}
ocr_engine() {
  case "$1" in mock|tesseract) ;; *) ocr_fail 'motor inválido; use mock ou tesseract.' ;; esac
}
ocr_daemon() {
  ocr_require docker
  ocr_docker info --format '{{.ServerVersion}}' >/dev/null 2>&1 || ocr_fail 'Docker daemon indisponível.'
}
ocr_compose_tools() {
  ocr_daemon
  local version
  version="$(ocr_docker compose version --short)" || ocr_fail 'Docker Compose v2 ausente.'
  "$PYTHON" "$OCR_SUPPORT" compose-version "$version"
  [[ "${DOCKER_BUILDKIT:-1}" != 0 ]] || ocr_fail 'BuildKit é necessário para additional_contexts.'
  ocr_docker buildx version >/dev/null 2>&1 || ocr_fail 'Docker Buildx é necessário para os builds Compose.'
}
ocr_load_env() {
  # Somente dados: nunca source/eval. O ambiente explícito, inclusive vazio,
  # prevalece sobre o arquivo. A saída NUL não permite interpretação pelo shell.
  local file="$1" temporary name value
  [[ -f "$file" ]] || ocr_fail 'arquivo de configuração não encontrado.'
  temporary="$(mktemp)"
  if "$PYTHON" "$OCR_SUPPORT" dotenv "$file" >"$temporary"; then
    while IFS= read -r -d '' name && IFS= read -r -d '' value; do
      export "$name=$value"
    done <"$temporary"
    rm -f -- "$temporary"
  else
    rm -f -- "$temporary"
    ocr_fail 'configuração inválida; use atribuições dotenv de uma linha.'
  fi
}
ocr_compose_check() {
  # O JSON contém segredos: processar via pipe, sem persistir/imprimir.
  "${COMPOSE[@]}" config --format json 2>/dev/null |
    "$PYTHON" "$OCR_SUPPORT" compose-check "$@"
}
