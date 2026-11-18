#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

image="${SEARCH_TEST_IMAGE:-search-service:infra02-local}"
container="search-infra02-image-${RANDOM}-$$"
cleanup() {
    local result=$?
    trap - EXIT
    if ((result != 0)); then
        docker logs --tail 100 "$container" >&2 || echo "Container logs are unavailable." >&2
    fi
    docker rm --force "$container" >/dev/null || result=1
    exit "$result"
}
docker build --tag "$image" .
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker run --detach --name "$container" \
    --env SEARCH_ENVIRONMENT=test --env SEARCH_PORT=8000 \
    --env SEARCH_OPENSEARCH_URL=http://127.0.0.1:1 \
    --env SEARCH_OPENSEARCH_TIMEOUT_SECONDS=0.1 \
    --env SEARCH_OPENSEARCH_MAX_RETRIES=0 \
    --env SEARCH_SERVICE_CREDENTIALS='{"image-test":{"token":"infra02-image-test-token-000000000000","permissions":[]}}' \
    --health-interval=1s --health-start-period=1s --health-retries=20 \
    "$image" >/dev/null
for ((attempt=0; attempt<60; attempt++)); do
    status="$(docker inspect --format '{{.State.Health.Status}}' "$container")"
    if [[ "$status" == healthy ]]; then
        docker exec -i "$container" python - <<'PY'
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

assert os.getuid() == 10001
assert not (Path('/app') / '.git').exists()
assert not list(Path('/app').glob('.env*'))
with urlopen('http://127.0.0.1:8000/health/live', timeout=2) as response:
    assert response.status == 200
token = json.loads(os.environ['SEARCH_SERVICE_CREDENTIALS'])['image-test']['token']
for headers, expected in [({}, 401), ({'Authorization': f'Bearer {token}'}, 403)]:
    request = Request('http://127.0.0.1:8000/internal/v1/search', data=b'{}', headers=headers)
    try:
        with urlopen(request, timeout=2):
            raise AssertionError('Unauthorized search unexpectedly succeeded.')
    except HTTPError as error:
        assert error.code == expected
PY
        echo "Docker image passes non-root, health, environment isolation and 401/403 checks."
        exit 0
    fi
    if [[ "$status" == unhealthy ]]; then break; fi
    sleep 1
done
echo "Docker image did not become healthy within 60 seconds." >&2
exit 1
