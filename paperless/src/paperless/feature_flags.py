"""Registro central dos sinalizadores de migracao do sistema moderno.

As flags que decidem o que vai para o monolito e o que vai para os
microsservicos ficam declaradas aqui, em vez de espalhadas em chamadas soltas a
``os.getenv``. O arquivo ``prototype/toggles/flags.yml`` espelha este registro
para a operacao e para o docker-compose, e
``src/paperless/tests/test_feature_flags.py`` falha se os dois sairem de
sincronia.

Precedencia na resolucao de um valor: override de runtime gravado no banco,
depois a variavel de ambiente, depois o padrao declarado.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

logger = logging.getLogger("paperless.feature_flags")

VERDADEIROS = frozenset({"1", "true", "yes", "on"})
FALSOS = frozenset({"0", "false", "no", "off"})

BACKEND = "backend"
FRONTEND = "frontend"


class FlagDesconhecida(KeyError):
    """A flag pedida nao existe no registro."""


class ValorInvalido(ValueError):
    """O ambiente trouxe um valor fora do que a flag aceita."""


@dataclass(frozen=True)
class Flag:
    nome: str
    variavel: str
    padrao: str
    valores: tuple[str, ...]
    escopos: tuple[str, ...]
    runtime: bool
    descricao: str
    rollback: str

    @property
    def booleana(self) -> bool:
        return self.valores == ("true", "false")


REGISTRO: tuple[Flag, ...] = (
    Flag(
        nome="ocr_acl",
        variavel="PAPERLESS_OCR_ACL_ENABLED",
        padrao="false",
        valores=("true", "false"),
        escopos=(BACKEND, FRONTEND),
        runtime=False,
        descricao=(
            "Roteia o OCR do consumidor legado para o microsservico, pela ACL. "
            "Desligada, o parser local do Paperless continua atendendo."
        ),
        rollback=(
            "PAPERLESS_OCR_ACL_ENABLED=false e reiniciar o consumidor. "
            "Documentos ja processados nao sao afetados."
        ),
    ),
    Flag(
        nome="ocr_shadow",
        variavel="PAPERLESS_OCR_SHADOW_MODE",
        padrao="false",
        valores=("true", "false"),
        escopos=(BACKEND,),
        runtime=False,
        descricao=(
            "Chama o microsservico de OCR em paralelo e descarta o resultado, "
            "so para medir e comparar antes de confiar nele."
        ),
        rollback="PAPERLESS_OCR_SHADOW_MODE=false; nenhuma chamada remota e feita.",
    ),
    Flag(
        nome="search_mode",
        variavel="PAPERLESS_SEARCH_MODE",
        padrao="legacy",
        valores=("legacy", "shadow", "external"),
        escopos=(BACKEND, FRONTEND),
        runtime=True,
        descricao=(
            "Quem responde a busca: o indice legado, os dois em paralelo com "
            "comparacao, ou o microsservico de busca."
        ),
        rollback=(
            "manage.py search_cutover legacy --apply, que grava o override no "
            "banco e passa a valer sem reiniciar o processo."
        ),
    ),
    Flag(
        nome="search_external_indexing",
        variavel="PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED",
        padrao="false",
        valores=("true", "false"),
        escopos=(BACKEND,),
        runtime=False,
        descricao="Envia as escritas de indice tambem para o microsservico de busca.",
        rollback=(
            "PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED=false. O indice externo "
            "fica defasado e precisa de reconciliacao antes de religar."
        ),
    ),
    Flag(
        nome="search_legacy_index_writes",
        variavel="PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED",
        padrao="true",
        valores=("true", "false"),
        escopos=(BACKEND,),
        runtime=False,
        descricao=(
            "Mantem a escrita no indice legado. E a rede de seguranca do "
            "rollback: sem ela, voltar para legacy exige reindexar."
        ),
        rollback=(
            "Manter em true durante toda a migracao. So desligar depois que o "
            "search_mode estiver em external e estavel."
        ),
    ),
)

_POR_NOME = {f.nome: f for f in REGISTRO}


def flag(nome: str) -> Flag:
    try:
        return _POR_NOME[nome]
    except KeyError as exc:
        raise FlagDesconhecida(nome) from exc


def _normalizar(alvo: Flag, bruto: str) -> str:
    valor = bruto.strip().lower()
    if alvo.booleana:
        if valor in VERDADEIROS:
            return "true"
        if valor in FALSOS:
            return "false"
    elif valor in alvo.valores:
        return valor
    raise ValorInvalido(
        f"{alvo.variavel} recebeu {bruto!r}; aceita {', '.join(alvo.valores)}",
    )


def _override_runtime(alvo: Flag) -> str | None:
    if not alvo.runtime or alvo.nome != "search_mode":
        return None
    try:
        from documents.models import SearchRuntimeState

        estado_atual = SearchRuntimeState.objects.filter(pk=1).first()
    except Exception:
        logger.debug("Override de runtime indisponivel para %s", alvo.nome)
        return None
    if estado_atual is None or estado_atual.mode is None:
        return None
    return _normalizar(alvo, str(estado_atual.mode))


def origem(nome: str) -> str:
    alvo = flag(nome)
    if _override_runtime(alvo) is not None:
        return "runtime"
    if os.getenv(alvo.variavel) is not None:
        return "ambiente"
    return "padrao"


def valor(nome: str) -> str:
    alvo = flag(nome)
    do_banco = _override_runtime(alvo)
    if do_banco is not None:
        return do_banco
    do_ambiente = os.getenv(alvo.variavel)
    if do_ambiente is None:
        return alvo.padrao
    return _normalizar(alvo, do_ambiente)


def habilitado(nome: str) -> bool:
    alvo = flag(nome)
    if not alvo.booleana:
        raise ValorInvalido(f"{nome} nao e booleana; use valor()")
    return valor(nome) == "true"


def _publico(alvo: Flag) -> str | bool:
    return habilitado(alvo.nome) if alvo.booleana else valor(alvo.nome)


def estado_publico() -> dict[str, str | bool]:
    """O que o frontend recebe pelo /api/ui_settings/."""
    return {f.nome: _publico(f) for f in REGISTRO if FRONTEND in f.escopos}


def estado() -> dict[str, dict[str, object]]:
    """Leitura completa, para operacao e para o ensaio de rollback."""
    return {
        f.nome: {
            "valor": _publico(f),
            "origem": origem(f.nome),
            "variavel": f.variavel,
            "padrao": f.padrao,
            "valores": list(f.valores),
            "escopos": list(f.escopos),
            "runtime": f.runtime,
        }
        for f in REGISTRO
    }
