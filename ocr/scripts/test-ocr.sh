#!/usr/bin/env bash
set -euo pipefail
set +x
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/ocr-common.sh"

usage() {
  cat <<'HELP'
Uso: bash scripts/testar-ocr.sh [opções]
  --suite contract|acl|integration|all  Padrão: all.
  --engine mock|tesseract              Padrão: OCR_ENGINE ou mock.
  --env-file ARQUIVO                  Dotenv opcional (padrão: OCR/.env).
  --project-name NOME                 PAPERLESS_OCR_POC_PROJECT_NAME ou projeto exclusivo por execução.
  --volume-namespace NOME             PAPERLESS_OCR_POC_VOLUME_NAMESPACE ou PROJETO-v2.
  --reports-dir DIRETÓRIO             OCR_REPORTS_DIR ou OCR/reports; subpasta única por execução.
  --cleanup                          Encerra somente o Compose selecionado ao sair, sem apagar volumes.
  -h, --help                         Mostra esta ajuda.

contract: Docker + Python >= 3.11; sem Paperless, banco, broker ou segredos.
          Tesseract inclui test_engine_real.py e a prova OCR_PROVA existente;
          reconhecimento real não pode resultar em skip.
acl:      PAPERLESS_REPO + uv + dependências nativas do Paperless, Linux/macOS/WSL2.
          uv --frozen; sem Docker/Compose. Tesseract seleciona também test_acl_real.py.
integration: Compose do PAPERLESS_REPO e credenciais descartáveis:
          PAPERLESS_OCR_POC_DB_PASSWORD, PAPERLESS_OCR_POC_SECRET_KEY, OCR_MOCK_DEV_TOKEN.
          Porta loopback dinâmica por padrão (PAPERLESS_OCR_POC_HOST_PORT=0).
          Recursos preservados, inclusive após falha.
          mock: test_ocr_acl_e2e.py; tesseract: E2E real e E2E de permissões.
all:      contract, acl, integration, em sequência; encerra na primeira falha.

CLI > ambiente explícito > dotenv > defaults. Não há source/eval do dotenv.
Paralelismo: use projeto E namespace diferentes em cada execução integrada.
JUnit/summary.json incluem contagens observadas; detalhes de falhas ficam no console.
Não é feita coleta de logs Docker, inspect, documentos, .env ou credenciais.
HELP
}

SUITE=all
ENGINE_ARG= PROJECT_ARG= NAMESPACE_ARG= REPORTS_ARG=
ENV_FILE="$OCR_REPO/.env"
EXPLICIT_ENV=0
CLEANUP=0
while (( $# )); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --cleanup) CLEANUP=1; shift ;;
    --suite|--engine|--env-file|--project-name|--volume-namespace|--reports-dir)
      (( $# >= 2 )) && [[ -n "$2" && "$2" != --* ]] || ocr_fail "valor ausente para $1."
      case "$1" in
        --suite) SUITE="$2" ;;
        --engine) ENGINE_ARG="$2" ;;
        --env-file) ENV_FILE="$2"; EXPLICIT_ENV=1 ;;
        --project-name) PROJECT_ARG="$2" ;;
        --volume-namespace) NAMESPACE_ARG="$2" ;;
        --reports-dir) REPORTS_ARG="$2" ;;
      esac
      shift 2 ;;
    *) ocr_fail "parâmetro desconhecido: $1 (use --help)." ;;
  esac
done
case "$SUITE" in contract|acl|integration|all) ;; *) ocr_fail 'suíte inválida; use contract, acl, integration ou all.' ;; esac
ocr_python
if [[ -f "$ENV_FILE" || "$EXPLICIT_ENV" == 1 ]]; then ocr_load_env "$ENV_FILE"; fi
ENGINE="${ENGINE_ARG:-${OCR_ENGINE:-mock}}"
ocr_engine "$ENGINE"
REPORTS_BASE="${REPORTS_ARG:-${OCR_REPORTS_DIR:-$OCR_REPO/reports}}"
mkdir -p -- "$REPORTS_BASE"
REPORTS_BASE="$(cd -- "$REPORTS_BASE" && pwd)"
RUN_DIR="$(mktemp -d "$REPORTS_BASE/run-XXXXXXXX")"
RUN_ID="$(printf '%s' "${RUN_DIR##*/}" | tr '[:upper:]' '[:lower:]')"
PROJECT="${PROJECT_ARG:-${PAPERLESS_OCR_POC_PROJECT_NAME:-ocr-$RUN_ID}}"
NAMESPACE="${NAMESPACE_ARG:-${PAPERLESS_OCR_POC_VOLUME_NAMESPACE:-$PROJECT-v2}}"
ocr_name projeto "$PROJECT"
ocr_name namespace "$NAMESPACE"
OCR_COMMIT=unknown
PAPERLESS_COMMIT=unavailable
ocr_require git
OCR_COMMIT="$(git -C "$OCR_REPO" rev-parse HEAD)"
OCR_DIRTY=false
[[ -z "$(git -C "$OCR_REPO" status --porcelain --untracked-files=normal)" ]] || OCR_DIRTY=true
PAPERLESS_DIRTY=unavailable
ACTIVE_SUITE=
STAGE=preflight
TESTS_STARTED=false
ACTIVE_PID=
IMAGES=()
STARTED_AT=$SECONDS
COMPOSE_STARTED=0
CLEANUP_STATUS=not-requested
COMPOSE=()

write_summary() {
  "$PYTHON" "$OCR_SUPPORT" summary --directory "$RUN_DIR/$ACTIVE_SUITE" \
    --suite "$ACTIVE_SUITE" --engine "$ENGINE" --status "$1" \
    --duration "$((SECONDS - STARTED_AT))" --ocr-commit "$OCR_COMMIT" \
    --paperless-commit "$PAPERLESS_COMMIT" --project "$PROJECT" --namespace "$NAMESPACE" \
    --ocr-dirty "$OCR_DIRTY" --paperless-dirty "$PAPERLESS_DIRTY" \
    --stage "$STAGE" --tests-started "$TESTS_STARTED" --cleanup-status "$CLEANUP_STATUS" \
    ${IMAGES[@]+"${IMAGES[@]}"}
}

runner_command() {
  local status=0
  if [[ "$1" == ocr_docker ]]; then
    shift
    if ocr_windows_shell; then
      set -- env MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' docker "$@"
    else
      set -- docker "$@"
    fi
  fi
  "$@" &
  ACTIVE_PID=$!
  wait "$ACTIVE_PID" || status=$?
  ACTIVE_PID=
  return "$status"
}

interrupted() {
  STAGE=interrupted
  if [[ -n "$ACTIVE_PID" ]]; then
    if ! kill -s "$1" "$ACTIVE_PID" 2>/dev/null; then
      printf '[INFO] filho já encerrado durante a interrupção.\n' >&2
    fi
  fi
  exit "$2"
}

finish() {
  local status=$? report_status cleanup_status=0
  trap - EXIT
  set +e
  if [[ -n "$ACTIVE_SUITE" ]]; then
    write_summary "$status"
    report_status=$?
    if (( report_status != 0 )); then
      printf '[FAIL] não foi possível concluir o relatório.\n' >&2
      if (( status == 0 )); then status=$report_status; fi
    fi
  fi
  if (( CLEANUP && COMPOSE_STARTED )); then
    "${COMPOSE[@]}" down --remove-orphans
    cleanup_status=$?
    CLEANUP_STATUS="$cleanup_status"
    if (( cleanup_status != 0 )); then
      printf '[FAIL] limpeza do projeto selecionado falhou (exit %s).\n' "$cleanup_status" >&2
      if (( status == 0 )); then status=$cleanup_status; STAGE=cleanup; fi
    fi
    if [[ -n "$ACTIVE_SUITE" ]]; then
      write_summary "$status"
      report_status=$?
      if (( status == 0 && report_status != 0 )); then status=$report_status; fi
    fi
  fi
  printf '[INFO] relatórios controlados: %s (exit %s)\n' "$RUN_DIR" "$status"
  exit "$status"
}
trap finish EXIT
trap 'interrupted INT 130' INT
trap 'interrupted TERM 143' TERM

paperless_environment() {
  ocr_paperless_platform
  ocr_require uv
  [[ -n "${PAPERLESS_REPO:-}" && -d "$PAPERLESS_REPO" ]] || ocr_fail 'defina PAPERLESS_REPO para um checkout Paperless existente.'
  PAPERLESS_REPO="$(cd -- "$PAPERLESS_REPO" && pwd)"
  local file
  for file in pyproject.toml uv.lock src/paperless/parsers/__init__.py src/documents/parsers.py; do
    [[ -f "$PAPERLESS_REPO/$file" ]] || ocr_fail "arquivo obrigatório ausente no Paperless: $file."
  done
  PAPERLESS_COMMIT="$(git -C "$PAPERLESS_REPO" rev-parse HEAD)"
  PAPERLESS_DIRTY=false
  [[ -z "$(git -C "$PAPERLESS_REPO" status --porcelain --untracked-files=normal)" ]] || PAPERLESS_DIRTY=true
  export PAPERLESS_REPO OCR_REPO
  # Cada execução possui venv própria; não sincroniza/modifica o venv do checkout.
  export UV_PROJECT_ENVIRONMENT="$RUN_DIR/work/venv"
  export UV_CACHE_DIR="${OCR_UV_CACHE_DIR:-${TMPDIR:-/tmp}/paperless-ocr-poc-uv-cache}"
  export PYTHONPATH="$OCR_REPO/scripts:$OCR_REPO/packages/paperless-ocr-acl/src:$PAPERLESS_REPO/src:$OCR_REPO/services/ocr-mock"
  export OCR_MOCK_SOURCE_DIR="$OCR_REPO/services/ocr-mock"
}

pytest_environment() {
  # Configuração de teste isolada; não exige banco, broker ou segredos externos.
  export PAPERLESS_SECRET_KEY=ocr-runner-test-key
  export PAPERLESS_DISABLE_DBHANDLER=true
  export PAPERLESS_CACHE_BACKEND=django.core.cache.backends.locmem.LocMemCache
  export PAPERLESS_CHANNELS_BACKEND=channels.layers.InMemoryChannelLayer
  export PAPERLESS_DBENGINE=sqlite
  export PAPERLESS_DB_OPTIONS=
  export PAPERLESS_DATA_DIR="$RUN_DIR/work/data"
  export PAPERLESS_LOGGING_DIR="$RUN_DIR/work/log"
  export PAPERLESS_MEDIA_ROOT="$RUN_DIR/work/media"
  export PAPERLESS_CONSUMPTION_DIR="$RUN_DIR/work/consume"
  export PAPERLESS_SCRATCH_DIR="$RUN_DIR/work/scratch"
  # Impede a leitura do paperless.conf do diretório de chamada ou do sistema.
  export PAPERLESS_CONFIGURATION_PATH="$RUN_DIR/work/paperless.conf"
  mkdir -p -- "$PAPERLESS_DATA_DIR" "$PAPERLESS_MEDIA_ROOT" "$PAPERLESS_CONSUMPTION_DIR" "$PAPERLESS_SCRATCH_DIR"
  : >"$PAPERLESS_CONFIGURATION_PATH"
}

run_contract() {
  ocr_daemon
  local image="ocr-runner-$PROJECT:$ENGINE-$RUN_ID"
  IMAGES=(--image "contract=$image")
  local user_args=()
  if ! ocr_windows_shell; then
    ocr_require id
    # Bind mount gravável no Linux/macOS sem chmod global ou execução como root.
    user_args=(--user "$(id -u):$(id -g)")
  fi
  STAGE=build
  runner_command ocr_docker build --target tests --build-arg "OCR_ENGINE=$ENGINE" -t "$image" \
    "$(ocr_docker_path "$OCR_REPO/services/ocr-mock")"
  STAGE=tests
  TESTS_STARTED=true
  runner_command ocr_docker run --rm --network none ${user_args[@]+"${user_args[@]}"} \
    -v "$(ocr_docker_path "$OCR_REPO/services/ocr-mock/tests"):/tests:ro" \
    -v "$(ocr_docker_path "$OCR_REPO/scripts"):/tools:ro" \
    -v "$(ocr_docker_path "$RUN_DIR/contract"):/reports" \
    "$image" python /tools/ocr_test_support.py contract /reports/junit.xml "$ENGINE"
}

run_acl() {
  paperless_environment
  pytest_environment
  runner_command uv run --frozen --project "$PAPERLESS_REPO" --group testing \
    python "$OCR_SUPPORT" acl-prerequisites "$ENGINE"
  local tests=("$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_parser.py"
               "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_validation.py"
               "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_contract_mapping.py"
               "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py"
               "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_limits.py"
               "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_circuit.py"
               "$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_comparison.py")
  if [[ "$ENGINE" == tesseract ]]; then
    tests+=("$OCR_REPO/packages/paperless-ocr-acl/tests/test_acl_real.py")
  fi
  # O motor da imagem integrada não vaza para o servidor controlado dos testes.
  local required_targets=() target
  for target in "${tests[@]}"; do
    required_targets+=(--ocr-required-target "${target##*/}")
  done
  if [[ "$ENGINE" == tesseract ]]; then required_targets+=(--ocr-no-skips); fi
  STAGE=tests
  TESTS_STARTED=true
  OCR_ENGINE=mock runner_command uv run --frozen --project "$PAPERLESS_REPO" --group testing \
    python -m pytest -c "$OCR_REPO/scripts/ocr-pytest.ini" -p ocr_test_support \
    --ocr-junit "$RUN_DIR/acl/junit.xml" --color=no --tb=short -v \
    "${required_targets[@]}" "${tests[@]}"
}

run_integration() {
  paperless_environment
  local tests=() required_targets=() target
  if [[ "$ENGINE" == mock ]]; then
    tests=("$PAPERLESS_REPO/tests/integration/test_ocr_acl_e2e.py")
  else
    tests=("$PAPERLESS_REPO/tests/integration/test_ocr_acl_real_e2e.py"
           "$PAPERLESS_REPO/tests/integration/test_ocr_acl_permissions_e2e.py")
  fi
  "$PYTHON" "$OCR_SUPPORT" integration-plan "$PAPERLESS_REPO" "$ENGINE" "$RUN_DIR/integration"
  for target in "${tests[@]}"; do
    printf '[INFO] alvo integrado: %s\n' "$target"
    required_targets+=(--ocr-required-target "${target##*/}")
  done
  if [[ "$ENGINE" == tesseract ]]; then required_targets+=(--ocr-no-skips); fi
  "$PYTHON" "$OCR_SUPPORT" prepare-build "$OCR_REPO" "$PAPERLESS_REPO" "$RUN_DIR" "$PROJECT" "$RUN_ID"
  ocr_compose_tools
  local variable file owner volumes volume existing_volumes
  for variable in PAPERLESS_OCR_POC_DB_PASSWORD PAPERLESS_OCR_POC_SECRET_KEY OCR_MOCK_DEV_TOKEN; do
    [[ -n "${!variable:-}" ]] || ocr_fail "variável obrigatória para integration ausente: $variable."
    export "$variable"
  done
  file="$PAPERLESS_REPO/docker/compose/docker-compose.ocr-poc-integration.yml"
  [[ -f "$file" ]] || ocr_fail 'Compose integrado ausente no Paperless.'
  export OCR_ENGINE="$ENGINE"
  export PAPERLESS_OCR_POC_PROJECT_NAME="$PROJECT"
  export PAPERLESS_OCR_POC_VOLUME_NAMESPACE="$NAMESPACE"
  # Docker escolhe uma porta livre por padrão. O E2E utiliza compose exec.
  # Uma porta/URL explícita do chamador ou dotenv mantém sua precedência.
  export PAPERLESS_OCR_POC_HOST_PORT="${PAPERLESS_OCR_POC_HOST_PORT:-0}"
  [[ "$PAPERLESS_OCR_POC_HOST_PORT" =~ ^[0-9]{1,5}$ ]] &&
    (( 10#$PAPERLESS_OCR_POC_HOST_PORT <= 65535 )) || ocr_fail 'PAPERLESS_OCR_POC_HOST_PORT deve ser uma porta entre 0 e 65535.'
  export PAPERLESS_OCR_POC_URL="${PAPERLESS_OCR_POC_URL:-http://127.0.0.1:$PAPERLESS_OCR_POC_HOST_PORT}"
  local override="$RUN_DIR/work/compose.runner.json"
  export OCR_E2E_COMPOSE_OVERRIDE="$override"
  COMPOSE=(ocr_docker compose --project-name "$PROJECT" --env-file /dev/null -f "$file" -f "$override")
  volumes="$(ocr_compose_check "$ENGINE" "$PROJECT" "$NAMESPACE" "$RUN_DIR/work/images.json")"
  existing_volumes="$("${COMPOSE[@]}" ps -aq)"
  [[ -z "$existing_volumes" ]] || ocr_fail 'projeto já possui containers; selecione projeto e namespace livres.'
  while IFS= read -r volume; do
    [[ -n "$volume" ]] || continue
    # Listagem é somente de nomes; inspect consulta exclusivamente o label público.
    existing_volumes="$(ocr_docker volume ls --format '{{.Name}}' --filter "name=^$volume$")"
    if [[ -n "$existing_volumes" ]]; then
      owner="$(ocr_docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$volume")"
      [[ "$owner" == "$PROJECT" ]] || ocr_fail 'namespace já contém volume de outro projeto; selecione um namespace livre.'
      ocr_fail 'namespace já possui volumes; não reutilize credenciais novas com dados existentes.'
    fi
  done <<<"$volumes"
  COMPOSE_STARTED=1
  STAGE=build-startup
  runner_command "${COMPOSE[@]}" up -d --build --wait --wait-timeout "${OCR_COMPOSE_WAIT_SECONDS:-300}"
  # Harness de host: sem configuração Django, plugins automáticos ou conftest global.
  export PYTHONPATH="$OCR_REPO/scripts:$PAPERLESS_REPO/tests/integration"
  export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
  unset DJANGO_SETTINGS_MODULE PYTEST_ADDOPTS PYTEST_PLUGINS
  STAGE=tests
  TESTS_STARTED=true
  runner_command uv run --frozen --project "$PAPERLESS_REPO" --group testing \
    python -m pytest -c "$PAPERLESS_REPO/tests/integration/pytest.ini" \
    --confcutdir "$PAPERLESS_REPO/tests/integration" -p ocr_test_support \
    --ocr-junit "$RUN_DIR/integration/junit.xml" --color=no --tb=short -v \
    "${required_targets[@]}" "${tests[@]}"
}

SUITES=("$SUITE")
if [[ "$SUITE" == all ]]; then SUITES=(contract acl integration); fi
for selected_suite in "${SUITES[@]}"; do
  ACTIVE_SUITE="$selected_suite"
  STAGE=preflight
  TESTS_STARTED=false
  IMAGES=()
  STARTED_AT=$SECONDS
  mkdir -p -- "$RUN_DIR/$ACTIVE_SUITE"
  printf '[INFO] suíte=%s motor=%s projeto=%s namespace=%s\n' "$ACTIVE_SUITE" "$ENGINE" "$PROJECT" "$NAMESPACE"
  "run_$selected_suite"
  STAGE=completed
  write_summary 0
done
