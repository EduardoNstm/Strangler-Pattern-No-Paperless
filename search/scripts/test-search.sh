#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
export UV_LINK_MODE=copy

mode="${1:-all}"
if (($# > 0)); then shift; fi
case "$mode" in
    quality|unit|contract|integration|all|build|docker) ;;
    *) echo "Usage: $0 [quality|unit|contract|integration|all|build|docker] [pytest arguments]" >&2; exit 2 ;;
esac

if [[ "$mode" == docker ]]; then
    exec bash scripts/test-docker.sh "$@"
fi

uv sync --locked --all-extras
mkdir -p reports/tmp

run_tests() {
    local suite="$1"
    local selection="$2"
    shift 2
    COVERAGE_FILE="reports/.coverage-$suite" uv run --no-sync pytest \
        -m "$selection" --basetemp="reports/tmp/$suite" \
        -o "cache_dir=reports/pytest-cache-$suite" \
        --junitxml="reports/junit-$suite.xml" \
        --cov=search_service --cov-report=term-missing:skip-covered \
        --cov-report="xml:reports/coverage-$suite.xml" "$@"
}

quality() {
    uv run --no-sync ruff format --check .
    uv run --no-sync ruff check .
    uv run --no-sync mypy
}

integration() {
    if [[ -z "${OPENSEARCH_TEST_URL:-}" ]]; then
        exec bash scripts/test-opensearch.sh "$@"
    fi
    uv run --no-sync python scripts/check-search.py wait
    export OPENSEARCH_REQUIRED=1
    export EMBEDDING_TEST_MODEL_PATH="${EMBEDDING_TEST_MODEL_PATH:-$PWD/.models/minilm}"
    if [[ ! -f "$EMBEDDING_TEST_MODEL_PATH/manifest.json" ]]; then
        uv run --no-sync python scripts/prepare-model.py "$EMBEDDING_TEST_MODEL_PATH"
    fi
    run_tests integration integration "$@"
}

build() {
    uv build --no-build-isolation
    uv run --no-sync python scripts/check-search.py package
}

case "$mode" in
    quality) quality ;;
    unit) run_tests unit 'not integration and not contract' "$@" ;;
    contract) run_tests contract contract "$@" ;;
    integration) integration "$@" ;;
    build) build ;;
    all)
        quality
        run_tests unit 'not integration and not contract' "$@"
        run_tests contract contract "$@"
        # A child invocation owns the disposable cluster and returns before the builds.
        bash scripts/test-search.sh integration "$@"
        build
        bash scripts/test-docker.sh
        ;;
esac
