#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CICD_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PAPERLESS_ROOT="$(cd "${CICD_DIR}/../.." && pwd)"
TESTS_DIR="${PAPERLESS_ROOT}/prototype/tests"

SUITE="contract"
REPORTS_DIR="${CICD_DIR}/reports"

usage() {
  cat <<'EOF'
Uso: run-tests.sh [opcoes]

Executa a suite de testes de contrato e/ou E2E em prototype/tests/ com geracao
de relatorio JUnit XML para integracao com o GitLab CI.

Opcoes:
  --suite <contract|e2e|all>   Suite a executar (padrao: contract)
  --reports-dir <caminho>      Diretorio de saida dos relatorios JUnit XML
  -h, --help                   Exibe esta ajuda
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --suite)
      [[ $# -ge 2 ]] || { echo "Erro: --suite requer contract, e2e ou all." >&2; exit 2; }
      SUITE="$2"
      shift 2
      ;;
    --reports-dir)
      [[ $# -ge 2 ]] || { echo "Erro: --reports-dir requer um caminho." >&2; exit 2; }
      REPORTS_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Opcao desconhecida: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "${SUITE}" in
  contract)
    TEST_TARGETS=("${TESTS_DIR}/contract")
    ;;
  e2e)
    TEST_TARGETS=("${TESTS_DIR}/e2e")
    ;;
  all)
    TEST_TARGETS=("${TESTS_DIR}/contract" "${TESTS_DIR}/e2e")
    ;;
  *)
    echo "Erro: --suite invalido '${SUITE}'. Use contract, e2e ou all." >&2
    exit 2
    ;;
esac

mkdir -p "${REPORTS_DIR}"
JUNIT_PATH="${REPORTS_DIR}/junit-${SUITE}.xml"

if [[ -x "${TESTS_DIR}/.venv/bin/pytest" ]]; then
  PYTEST_CMD=("${TESTS_DIR}/.venv/bin/pytest")
elif command -v uv >/dev/null 2>&1; then
  PYTEST_CMD=(uv run --project "${TESTS_DIR}" pytest)
elif command -v pytest >/dev/null 2>&1; then
  PYTEST_CMD=(pytest)
else
  echo "Erro: pytest nao encontrado. Configure prototype/tests/.venv ou instale uv/pytest." >&2
  exit 127
fi

echo "[run-tests] Executando suite '${SUITE}' (JUnit: ${JUNIT_PATH})..."
"${PYTEST_CMD[@]}" -v --junitxml="${JUNIT_PATH}" "${TEST_TARGETS[@]}"
