#!/usr/bin/env bash
set -euo pipefail

# Ensaio de rollback pelos sinalizadores, contra a stack do Compose ja no ar.
#
#   ./rollback.sh busca     volta o search_mode para legacy sem reiniciar nada
#   ./rollback.sh ocr       devolve o OCR ao parser local do Paperless
#   ./rollback.sh estado    so mostra onde cada flag esta agora

AQUI="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RAIZ="$(cd -- "$AQUI/../.." && pwd)"
COMPOSE_OCR="$RAIZ/docker/compose/docker-compose.ocr-poc-integration.yml"
SERVICO_WEB="${SERVICO_WEB:-paperless-webserver}"

mostrar_estado() {
    echo "--- registro local ---"
    python3 "$AQUI/toggles.py" estado
    echo
    echo "--- o que o frontend recebe ---"
    docker compose -f "$COMPOSE_OCR" exec -T "$SERVICO_WEB" \
        python -c "from paperless import feature_flags; import json; print(json.dumps(feature_flags.estado_publico(), indent=2))"
}

rollback_busca() {
    echo "==> antes"
    mostrar_estado
    echo
    echo "==> gravando o override de runtime para legacy"
    docker compose -f "$COMPOSE_OCR" exec -T "$SERVICO_WEB" \
        python manage.py search_cutover legacy --apply
    echo
    echo "==> depois (sem reiniciar o processo)"
    mostrar_estado
}

rollback_ocr() {
    echo "==> antes"
    mostrar_estado
    echo
    echo "==> desligando a flag e recriando o consumidor"
    PAPERLESS_OCR_ACL_ENABLED=false docker compose -f "$COMPOSE_OCR" up -d \
        --force-recreate --no-deps "$SERVICO_WEB"
    echo
    echo "==> depois"
    PAPERLESS_OCR_ACL_ENABLED=false mostrar_estado
}

case "${1:-estado}" in
    busca) rollback_busca ;;
    ocr) rollback_ocr ;;
    estado) mostrar_estado ;;
    *)
        echo "uso: $0 [busca|ocr|estado]" >&2
        exit 2
        ;;
esac
