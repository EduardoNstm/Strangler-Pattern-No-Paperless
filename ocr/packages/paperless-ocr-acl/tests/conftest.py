"""Each test owns its endpoint health history; production workers share it."""
import pytest
from paperless_ocr_acl import circuit


@pytest.fixture(autouse=True)
def isolated_circuit_registry(monkeypatch):
    monkeypatch.setattr(circuit, "_REGISTRY", {})
