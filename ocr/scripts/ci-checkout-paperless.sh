#!/usr/bin/env bash
set -euo pipefail
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/ocr-common.sh"
ocr_python
ocr_require git
REPORT_DIR="${OCR_REPORTS_DIR:-$OCR_REPO/reports}/checkout"
mkdir -p -- "$REPORT_DIR"
RESOLVED_COMMIT=unavailable
ASKPASS_DIR=
checkout_finished() {
  local status=$?
  trap - EXIT
  set +e
  "$PYTHON" - "$REPORT_DIR/summary.json" "$status" "$RESOLVED_COMMIT" <<'PY'
import json
import sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({"stage": "paperless-checkout", "exit_code": int(sys.argv[2]),
                                       "paperless_commit": sys.argv[3]}) + "\n", encoding="utf-8")
PY
  if [[ -n "$ASKPASS_DIR" ]]; then
    # Somente o arquivo criado neste script; sem remoção recursiva.
    rm -f -- "$ASKPASS_DIR/askpass.sh"
    rmdir -- "$ASKPASS_DIR"
  fi
  exit "$status"
}
trap checkout_finished EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

[[ -n "${PAPERLESS_CI_REPOSITORY_URL:-}" ]] || ocr_fail 'defina PAPERLESS_CI_REPOSITORY_URL (HTTPS sem credenciais).'
[[ "${PAPERLESS_CI_REVISION:-}" =~ ^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$ ]] ||
  ocr_fail 'PAPERLESS_CI_REVISION deve ser o SHA completo de um commit, nunca branch/develop.'
REQUESTED_COMMIT="$(printf '%s' "$PAPERLESS_CI_REVISION" | tr '[:upper:]' '[:lower:]')"

# Valida URL sem imprimi-la. O token efêmero só pode ser enviado ao servidor CI.
"$PYTHON" - <<'PY'
import os
from urllib.parse import urlsplit
url = urlsplit(os.environ["PAPERLESS_CI_REPOSITORY_URL"])
valid = url.scheme == "https" and url.hostname and url.path.endswith(".git")
valid = valid and not (url.username or url.password or url.query or url.fragment)
if not valid:
    raise SystemExit("[FAIL] use uma URL HTTPS .git sem credenciais, query ou fragmento.")
if os.environ.get("CI_JOB_TOKEN"):
    server = urlsplit(os.environ.get("CI_SERVER_URL", ""))
    if (url.scheme, url.hostname, url.port) != (server.scheme, server.hostname, server.port):
        raise SystemExit("[FAIL] CI_JOB_TOKEN só pode autenticar no mesmo servidor do CI.")
PY

TARGET="${PAPERLESS_REPO:-$OCR_REPO/.ci/paperless}"
[[ ! -e "$TARGET" ]] || ocr_fail 'destino do checkout Paperless já existe; use um caminho novo.'
mkdir -p -- "$(dirname -- "$TARGET")"
if [[ -n "${CI_JOB_TOKEN:-}" ]]; then
  ASKPASS_DIR="$(mktemp -d)"
  cat >"$ASKPASS_DIR/askpass.sh" <<'ASKPASS'
#!/usr/bin/env bash
case "$1" in
  *Username*) printf '%s\n' gitlab-ci-token ;;
  *Password*) printf '%s\n' "$CI_JOB_TOKEN" ;;
  *) exit 1 ;;
esac
ASKPASS
  chmod 700 "$ASKPASS_DIR/askpass.sh"
  export GIT_ASKPASS="$ASKPASS_DIR/askpass.sh"
fi
export GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL=/dev/null
# Desabilita helpers e traces herdados: nenhum token em arquivo/URL/log.
unset GIT_TRACE GIT_TRACE_CURL GIT_CURL_VERBOSE GIT_TRACE_PACKET GIT_TRACE2 GIT_TRACE2_EVENT GIT_TRACE2_PERF
git init --quiet "$TARGET"
git -C "$TARGET" remote add origin "$PAPERLESS_CI_REPOSITORY_URL"
git -c credential.helper= -C "$TARGET" fetch --quiet --no-tags --depth=1 origin "$REQUESTED_COMMIT"
RESOLVED_COMMIT="$(git -C "$TARGET" rev-parse 'FETCH_HEAD^{commit}')"
[[ "$RESOLVED_COMMIT" == "$REQUESTED_COMMIT" ]] || ocr_fail 'commit resolvido diverge da revisão fixada.'
git -C "$TARGET" checkout --quiet --detach "$RESOLVED_COMMIT"
printf '[PASS] Paperless fixado no commit %s\n' "$RESOLVED_COMMIT"
