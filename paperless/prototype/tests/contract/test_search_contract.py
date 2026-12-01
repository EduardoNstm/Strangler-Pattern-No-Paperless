"""Testes de contrato entre o monólito Paperless-ngx e o microsserviço Search."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from conftest import PAPERLESS_ROOT
from conftest import _compose_base_args
from conftest import has_compose_service
from conftest import run_compose_python

PROBES_DIR = Path(__file__).resolve().parent / "probes"
CONTRACT_FIXTURE = (
    PAPERLESS_ROOT / "src/documents/tests/search/fixtures/search-producer-contract-1.0.json"
)


def test_search_producer_contract_and_checksums() -> None:
    """Valida DTOs, checksum canônico SHA-256 e roteamento contra search-producer-contract-1.0.json."""
    contract_json = CONTRACT_FIXTURE.read_text(encoding="utf-8")
    probe_code = (PROBES_DIR / "search_contract_probe.py").read_text(encoding="utf-8")

    # Passa apenas os campos necessários do contrato via env para evitar limites de linha
    contract_data = json.loads(contract_json)
    minimal_contract = json.dumps(
        {
            "contract_version": contract_data["contract_version"],
            "checksum_algorithm": contract_data["checksum_algorithm"],
            "checksum_vectors": contract_data["checksum_vectors"],
        }
    )

    cmd = [
        *_compose_base_args(),
        "exec",
        "-T",
        "-e",
        f"SEARCH_CONTRACT_JSON={minimal_contract}",
        "paperless",
        "python3",
        "manage.py",
        "shell",
    ]
    proc = subprocess.run(
        cmd,
        cwd=PAPERLESS_ROOT,
        input=probe_code,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    last_line = [line for line in proc.stdout.splitlines() if line.strip().startswith("{")][-1]
    data = json.loads(last_line)

    assert data["contract_version"] == "1.0"
    assert data["checksum_algorithm"] == "sha256-canonical-json-v1"
    assert data["vector_count"] > 0
    assert data["all_checksums_matched"] is True
    assert data["extra_field_rejected"] is True
    assert data["search_request_query"] == "contrato"
    assert data["search_mode"] in {"legacy", "shadow", "external"}


def test_search_service_http_contract_and_auth() -> None:
    """Valida /health/ready, /internal/v1/capabilities e bloqueio sem Bearer token no search-service."""
    if not has_compose_service("search-service"):
        pytest.skip("search-service não está em execução neste Compose")

    proc = run_compose_python("paperless", PROBES_DIR / "search_service_probe.py")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    data = json.loads(proc.stdout.strip())

    assert data["health_status"] == 200
    assert data["capabilities_status"] == 200
    caps_body = data["capabilities_body"]
    assert caps_body["contract_version"] == "1.0"
    assert caps_body["checksum_algorithm"] == "sha256-canonical-json-v1"
    assert isinstance(caps_body["schema_version"], int) and caps_body["schema_version"] >= 1
    assert isinstance(caps_body["index_generation"], str) and caps_body["index_generation"]
    caps = caps_body["capabilities"]
    for required in (
        "synchronous_indexing",
        "persistent_tombstones",
        "monotonic_source_versions",
        "idempotent_replay",
        "payload_checksum",
        "authorization_before_pagination",
    ):
        assert caps.get(required) is True, f"Capability ausente/false: {required}"

    assert data["unauth_caps_status"] in {401, 403}
    assert data["unauth_put_status"] in {401, 403}
    assert data["unauth_search_status"] in {401, 403}
