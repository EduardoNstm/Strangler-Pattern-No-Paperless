"""Testes do registro central de sinalizadores de migracao."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest
import yaml
from rest_framework import status
from rest_framework.test import APITestCase

from paperless import feature_flags
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import UserFactory

REGISTRO_YAML = (
    Path(__file__).resolve().parents[3] / "prototype" / "toggles" / "flags.yml"
)


def test_valor_cai_no_padrao_quando_o_ambiente_nao_define(monkeypatch) -> None:
    for alvo in feature_flags.REGISTRO:
        monkeypatch.delenv(alvo.variavel, raising=False)
    for alvo in feature_flags.REGISTRO:
        assert feature_flags.valor(alvo.nome) == alvo.padrao
        assert feature_flags.origem(alvo.nome) == "padrao"


@pytest.mark.parametrize("bruto", ["1", "true", "TRUE", " yes ", "on"])
def test_sinonimos_booleanos_sao_aceitos(monkeypatch, bruto) -> None:
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", bruto)
    assert feature_flags.habilitado("ocr_acl") is True
    assert feature_flags.origem("ocr_acl") == "ambiente"


@pytest.mark.parametrize("bruto", ["0", "false", "OFF", " no "])
def test_sinonimos_falsos_sao_aceitos(monkeypatch, bruto) -> None:
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", bruto)
    assert feature_flags.habilitado("ocr_acl") is False


def test_valor_fora_do_registro_falha_em_vez_de_virar_padrao(monkeypatch) -> None:
    monkeypatch.setenv("PAPERLESS_SEARCH_MODE", "externo")
    with pytest.raises(feature_flags.ValorInvalido) as erro:
        feature_flags.valor("search_mode")
    assert "legacy, shadow, external" in str(erro.value)


def test_flag_inexistente_falha(monkeypatch) -> None:
    with pytest.raises(feature_flags.FlagDesconhecida):
        feature_flags.valor("nao_existe")


def test_habilitado_recusa_flag_de_varios_valores(monkeypatch) -> None:
    monkeypatch.setenv("PAPERLESS_SEARCH_MODE", "external")
    with pytest.raises(feature_flags.ValorInvalido):
        feature_flags.habilitado("search_mode")


def test_estado_publico_so_entrega_o_que_e_de_frontend(monkeypatch) -> None:
    for alvo in feature_flags.REGISTRO:
        monkeypatch.delenv(alvo.variavel, raising=False)
    publico = feature_flags.estado_publico()
    esperado = {
        alvo.nome
        for alvo in feature_flags.REGISTRO
        if feature_flags.FRONTEND in alvo.escopos
    }
    assert set(publico) == esperado
    assert publico["ocr_acl"] is False
    assert publico["search_mode"] == "legacy"
    assert "search_legacy_index_writes" not in publico


def test_estado_descreve_origem_e_rollback_de_cada_flag(monkeypatch) -> None:
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", "true")
    monkeypatch.delenv("PAPERLESS_SEARCH_MODE", raising=False)
    completo = feature_flags.estado()
    assert completo["ocr_acl"]["valor"] is True
    assert completo["ocr_acl"]["origem"] == "ambiente"
    assert completo["search_mode"]["origem"] == "padrao"
    assert completo["search_mode"]["valores"] == ["legacy", "shadow", "external"]
    for alvo in feature_flags.REGISTRO:
        assert alvo.rollback.strip()
        assert alvo.descricao.strip()


def test_o_yaml_de_operacao_nao_saiu_de_sincronia_com_o_registro() -> None:
    assert REGISTRO_YAML.is_file(), f"registro ausente em {REGISTRO_YAML}"
    do_arquivo = yaml.safe_load(REGISTRO_YAML.read_text(encoding="utf-8"))["flags"]
    do_codigo = [
        {
            "nome": alvo.nome,
            "variavel": alvo.variavel,
            "padrao": alvo.padrao,
            "valores": list(alvo.valores),
            "escopos": list(alvo.escopos),
            "runtime": alvo.runtime,
        }
        for alvo in feature_flags.REGISTRO
    ]
    comparavel = [{chave: item[chave] for chave in do_codigo[0]} for item in do_arquivo]
    assert comparavel == do_codigo


@pytest.mark.django_db
def test_override_de_runtime_vence_o_ambiente(monkeypatch) -> None:
    from documents.models import SearchRuntimeState

    monkeypatch.setenv("PAPERLESS_SEARCH_MODE", "legacy")
    assert feature_flags.valor("search_mode") == "legacy"

    SearchRuntimeState.objects.update_or_create(pk=1, defaults={"mode": "external"})

    assert feature_flags.valor("search_mode") == "external"
    assert feature_flags.origem("search_mode") == "runtime"
    assert feature_flags.estado_publico()["search_mode"] == "external"


@pytest.mark.django_db
def test_ensaio_de_rollback_devolve_a_busca_ao_legado(monkeypatch) -> None:
    from documents.models import SearchRuntimeState
    from documents.search import routing

    monkeypatch.setenv("PAPERLESS_SEARCH_MODE", "legacy")

    SearchRuntimeState.objects.update_or_create(pk=1, defaults={"mode": "external"})
    assert feature_flags.valor("search_mode") == "external"
    assert routing.uses_external_search() is True

    SearchRuntimeState.objects.update_or_create(pk=1, defaults={"mode": "legacy"})
    assert feature_flags.valor("search_mode") == "legacy"
    assert routing.uses_external_search() is False
    assert feature_flags.estado_publico()["search_mode"] == "legacy"


class TestFlagsNoUiSettings(DirectoriesMixin, APITestCase):
    ENDPOINT = "/api/ui_settings/"

    def setUp(self) -> None:
        super().setUp()
        self.user = UserFactory(username="flags", superuser=True)
        self.client.force_authenticate(user=self.user)

    def test_o_frontend_recebe_as_flags_pelo_ui_settings(self) -> None:
        response = self.client.get(self.ENDPOINT, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        flags = response.json()["settings"]["feature_flags"]
        self.assertEqual(
            sorted(flags),
            ["ocr_acl", "search_mode"],
        )
        self.assertIsInstance(flags["ocr_acl"], bool)
        self.assertIn(flags["search_mode"], ["legacy", "shadow", "external"])

    def test_virar_a_flag_muda_o_que_o_frontend_recebe(self) -> None:
        antes = self.client.get(self.ENDPOINT, format="json")
        self.assertFalse(antes.json()["settings"]["feature_flags"]["ocr_acl"])

        with mock.patch.dict(os.environ, {"PAPERLESS_OCR_ACL_ENABLED": "true"}):
            depois = self.client.get(self.ENDPOINT, format="json")

        self.assertTrue(depois.json()["settings"]["feature_flags"]["ocr_acl"])
