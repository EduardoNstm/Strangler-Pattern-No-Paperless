#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker info >/dev/null
port="$(uv run --no-sync python - <<'PY'
import socket

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    print(listener.getsockname()[1])
PY
)"
mkdir -p .ci-opensearch
state_dir="$(mktemp -d "$PWD/.ci-opensearch/run-XXXXXXXX")"
chmod 777 "$state_dir"
container="search03-opensearch-${state_dir##*/}"
container_id=""
export OPENSEARCH_TEST_OWNER="$(uv run --no-sync python -c 'import secrets; print(secrets.token_hex(16))')"
export OPENSEARCH_REQUIRED=1
cleanup() {
    local result=$?
    trap - EXIT
    if [[ -n "$container_id" ]]; then
        if ((result != 0)); then
            docker logs --tail 100 "$container_id" >&2 || echo "Container logs are unavailable." >&2
        fi
        owner="$(docker inspect --format '{{index .Config.Labels "search.test.owner"}}' "$container_id")"
        if [[ "$owner" == "$OPENSEARCH_TEST_OWNER" ]]; then
            docker rm --force "$container_id" >/dev/null || result=1
        else
            echo "Refusing cleanup of an unowned OpenSearch container." >&2
            result=1
        fi
    fi
    rm -f -- "$state_dir/ca.pem" || result=1
    rmdir -- "$state_dir" || result=1
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export OPENSEARCH_TEST_USERNAME=admin
export OPENSEARCH_TEST_PASSWORD='Search-CI-only-83!password'
export OPENSEARCH_TEST_CONTAINER="$container"
export OPENSEARCH_TEST_CA_CERTS="$state_dir/ca.pem"
script_path="$PWD/scripts/start-test-opensearch.sh"
mount_path="$state_dir"
if [[ "${OSTYPE:-}" == msys* || "${OSTYPE:-}" == cygwin* ]]; then
    script_path="$(cygpath -m "$script_path")"
    mount_path="$(cygpath -m "$mount_path")"
    export OPENSEARCH_TEST_CA_CERTS="$(cygpath -m "$OPENSEARCH_TEST_CA_CERTS")"
fi

# Git Bash must pass Linux container paths to Docker without path conversion.
container_id="$(MSYS_NO_PATHCONV=1 docker run --detach --name "$container" \
    --label "search.test.owner=$OPENSEARCH_TEST_OWNER" \
    --publish "${OPENSEARCH_TEST_BIND:-127.0.0.1}:$port:9200" --memory 2g --cpus 2 \
    --env OPENSEARCH_JAVA_OPTS='-Xms512m -Xmx512m' \
    --env OPENSEARCH_INITIAL_ADMIN_PASSWORD="$OPENSEARCH_TEST_PASSWORD" \
    --env OPENSEARCH_TEST_STATE_DIR=/test-state \
    --mount "type=bind,source=$script_path,target=/test-start.sh,readonly" \
    --mount "type=bind,source=$mount_path,target=/test-state" \
    --entrypoint bash opensearchproject/opensearch:3.2.0 /test-start.sh)"
export OPENSEARCH_TEST_URL="https://${OPENSEARCH_TEST_HOST:-127.0.0.1}:$port"
bash scripts/test-search.sh integration "$@"
