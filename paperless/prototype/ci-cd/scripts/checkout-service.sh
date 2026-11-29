#!/usr/bin/env bash
set -euo pipefail

SERVICE="${1:-}"
PAPERLESS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
case "${SERVICE}" in
  ocr)
    URL="${OCR_CI_REPOSITORY_URL:-}"
    REVISION="${OCR_CI_REVISION:-}"
    ;;
  search)
    URL="${SEARCH_CI_REPOSITORY_URL:-}"
    REVISION="${SEARCH_CI_REVISION:-}"
    ;;
  *) echo "Uso: checkout-service.sh <ocr|search>" >&2; exit 2 ;;
esac

if [[ ! "${REVISION}" =~ ^[0-9a-fA-F]{40}$ || -z "${URL}" ]]; then
  echo "URL HTTPS e SHA completo são obrigatórios para o checkout ${SERVICE}." >&2
  exit 2
fi
if [[ -z "${CI_JOB_TOKEN:-}" ]]; then
  echo "CI_JOB_TOKEN indisponível para o checkout privado ${SERVICE}." >&2
  exit 2
fi

python3 - "${URL}" "${CI_SERVER_URL:-https://gitlab.com}" <<'PY'
from urllib.parse import urlsplit
import sys

repo, server = map(urlsplit, sys.argv[1:])
if (
    repo.scheme != "https"
    or not repo.hostname
    or not repo.path.endswith(".git")
    or repo.username
    or repo.password
    or repo.query
    or repo.fragment
    or server.scheme != "https"
    or repo.hostname != server.hostname
    or repo.port != server.port
):
    raise SystemExit("URL do repositório inválida para autenticação CI_JOB_TOKEN.")
PY

TARGET="${PAPERLESS_ROOT}/.ci/lab9-checkouts/${SERVICE}-${CI_JOB_ID:-local}"
if [[ -e "${TARGET}" ]]; then
  echo "Destino de checkout já existe; use um job isolado: ${TARGET}" >&2
  exit 1
fi
mkdir -p "$(dirname "${TARGET}")"
ASKPASS_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab9-askpass.XXXXXX")"
trap 'rm -rf "${ASKPASS_DIR}"' EXIT
cat >"${ASKPASS_DIR}/askpass" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  *Username*) printf '%s\n' gitlab-ci-token ;;
  *Password*) printf '%s\n' "${CI_JOB_TOKEN:-}" ;;
  *) exit 1 ;;
esac
EOF
chmod 700 "${ASKPASS_DIR}/askpass"

export GIT_ASKPASS="${ASKPASS_DIR}/askpass"
export GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL=/dev/null
git -c credential.helper= -c http.followRedirects=false init --quiet "${TARGET}"
git -c credential.helper= -c http.followRedirects=false -C "${TARGET}" \
  fetch --quiet --no-tags --depth=1 "${URL}" "${REVISION}"
RESOLVED="$(git -C "${TARGET}" rev-parse 'FETCH_HEAD^{commit}')"
if [[ "${RESOLVED}" != "${REVISION,,}" ]]; then
  echo "O SHA resolvido para ${SERVICE} diverge do SHA solicitado." >&2
  exit 1
fi
git -C "${TARGET}" checkout --quiet --detach "${RESOLVED}"
echo "[checkout] ${SERVICE} SHA=${RESOLVED}" >&2
printf '%s\n' "${TARGET}"
