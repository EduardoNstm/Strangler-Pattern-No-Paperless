#!/usr/bin/env python3
"""Ferramenta de operacao dos sinalizadores de migracao.

Le prototype/toggles/flags.yml e resolve cada flag contra o ambiente atual, sem
subir o Django. Serve para conferir o estado antes e depois de um rollback e
para gerar o bloco de ambiente do docker-compose a partir do registro.

    python toggles.py estado
    python toggles.py estado --json
    python toggles.py compose-env
    python toggles.py rollback-plano
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

REGISTRO = Path(__file__).resolve().parent / "flags.yml"
VERDADEIROS = {"1", "true", "yes", "on"}
FALSOS = {"0", "false", "no", "off"}


def carregar() -> list[dict]:
    dados = yaml.safe_load(REGISTRO.read_text(encoding="utf-8"))
    return dados["flags"]


def booleana(flag: dict) -> bool:
    return flag["valores"] == ["true", "false"]


def normalizar(flag: dict, bruto: str) -> str:
    valor = bruto.strip().lower()
    if booleana(flag):
        if valor in VERDADEIROS:
            return "true"
        if valor in FALSOS:
            return "false"
    elif valor in flag["valores"]:
        return valor
    aceitos = ", ".join(flag["valores"])
    raise SystemExit(f"{flag['variavel']} recebeu {bruto!r}; aceita {aceitos}")


def resolver(flag: dict) -> tuple[str, str]:
    bruto = os.getenv(flag["variavel"])
    if bruto is None:
        return flag["padrao"], "padrao"
    return normalizar(flag, bruto), "ambiente"


def comando_estado(args: argparse.Namespace) -> int:
    flags = carregar()
    resolvidas = {f["nome"]: resolver(f) for f in flags}
    if args.json:
        saida = {
            f["nome"]: {
                "valor": resolvidas[f["nome"]][0],
                "origem": resolvidas[f["nome"]][1],
                "variavel": f["variavel"],
                "escopos": f["escopos"],
            }
            for f in flags
        }
        print(json.dumps(saida, indent=2, ensure_ascii=False))
        return 0
    largura = max(len(f["nome"]) for f in flags)
    for f in flags:
        valor, origem = resolvidas[f["nome"]]
        escopos = "+".join(f["escopos"])
        print(f"{f['nome']:<{largura}}  {valor:<9} ({origem:<8}) {escopos}")
    return 0


def comando_compose_env(args: argparse.Namespace) -> int:
    for f in carregar():
        print(f"      {f['variavel']}: ${{{f['variavel']}:-{f['padrao']}}}")
    return 0


def comando_rollback_plano(args: argparse.Namespace) -> int:
    for f in carregar():
        valor, origem = resolver(f)
        if valor == f["padrao"]:
            continue
        print(f"{f['nome']}: {valor} (origem {origem}) -> {f['padrao']}")
        print(f"  {f['rollback']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="comando", required=True)

    p_estado = sub.add_parser("estado", help="mostra o valor efetivo de cada flag")
    p_estado.add_argument("--json", action="store_true")
    p_estado.set_defaults(func=comando_estado)

    p_env = sub.add_parser("compose-env", help="bloco environment para o compose")
    p_env.set_defaults(func=comando_compose_env)

    p_roll = sub.add_parser(
        "rollback-plano", help="o que esta fora do padrao e como voltar"
    )
    p_roll.set_defaults(func=comando_rollback_plano)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
