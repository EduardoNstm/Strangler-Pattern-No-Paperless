import dataclasses
import hmac
import json
import secrets
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from search_service.config import Settings
from search_service.security import (
    AuthenticationContext,
    AuthenticationRequired,
    ServiceAuthenticator,
    ServiceCredential,
    ServicePermission,
)


@pytest.mark.parametrize("service_id", ["paperless", "reader", "indexer", "deleter", "disabled"])
def test_credentials_resolve_to_their_own_identity_and_capabilities(
    service_credentials: dict[str, ServiceCredential], service_id: str
) -> None:
    credential = service_credentials[service_id]
    authenticator = ServiceAuthenticator(service_credentials)
    with patch("search_service.security.hmac.compare_digest", wraps=hmac.compare_digest) as compare:
        context = authenticator.authenticate(credential.token.get_secret_value(), "correlation-1")
    assert context == AuthenticationContext(service_id, credential.permissions, "correlation-1")
    assert compare.call_count == len(service_credentials)
    assert all(len(call.args[0]) == len(call.args[1]) == 32 for call in compare.call_args_list)
    assert {field.name for field in dataclasses.fields(context)} == {
        "service_id",
        "permissions",
        "request_id",
    }
    assert credential.token.get_secret_value() not in repr(context)
    with pytest.raises(dataclasses.FrozenInstanceError):
        context.__setattr__("service_id", "forged")


def test_unknown_credential_does_not_match_any_identity(
    service_credentials: dict[str, ServiceCredential],
) -> None:
    with patch("search_service.security.hmac.compare_digest", wraps=hmac.compare_digest) as compare:
        with pytest.raises(AuthenticationRequired) as captured:
            ServiceAuthenticator(service_credentials).authenticate(secrets.token_urlsafe(32), "req")
    assert captured.value.status_code == 401
    assert compare.call_count == len(service_credentials)


def test_permissions_default_to_no_capabilities() -> None:
    credential = ServiceCredential(token=secrets.token_urlsafe(32))
    assert credential.permissions == frozenset()


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("source", ["absent", "empty"])
def test_non_development_startup_requires_credentials(
    monkeypatch: pytest.MonkeyPatch,
    environment: Literal["staging", "production"],
    source: str,
) -> None:
    if source == "absent":
        monkeypatch.delenv("SEARCH_SERVICE_CREDENTIALS")
    else:
        monkeypatch.setenv("SEARCH_SERVICE_CREDENTIALS", "{}")
    with pytest.raises(ValidationError, match="Service credentials are required"):
        Settings(environment=environment)


@pytest.mark.parametrize("environment", ["development", "test"])
def test_local_configuration_without_credentials_grants_nothing(
    environment: Literal["development", "test"],
) -> None:
    settings = Settings(environment=environment, service_credentials={})
    with pytest.raises(AuthenticationRequired):
        ServiceAuthenticator(settings.service_credentials).authenticate(
            secrets.token_urlsafe(32), "r"
        )


@pytest.mark.parametrize("problem", ["duplicate", "unknown_permission", "unknown_field", "bad_id"])
def test_invalid_registry_is_rejected_without_disclosing_secrets(problem: str) -> None:
    token = secrets.token_urlsafe(32)
    entries: dict[str, Any] = {"paperless": {"token": token, "permissions": ["search:read"]}}
    if problem == "duplicate":
        entries["another"] = {"token": token}
    elif problem == "unknown_permission":
        entries["paperless"]["permissions"] = ["search:admin"]
    elif problem == "unknown_field":
        entries["paperless"]["admin"] = True
    else:
        entries["unknown service"] = entries.pop("paperless")
    with pytest.raises(ValidationError) as captured:
        Settings(service_credentials=entries)
    assert token not in str(captured.value)


@pytest.mark.parametrize("token", ["", "short", "x" * 513, "x" * 31, "x" * 31 + " ", "á" * 32])
def test_invalid_configured_tokens_are_rejected_safely(token: str) -> None:
    with pytest.raises(ValidationError) as captured:
        Settings(service_credentials={"paperless": {"token": token}})
    assert "input_value" not in str(captured.value)


def test_credentials_load_only_from_trusted_configuration(
    monkeypatch: pytest.MonkeyPatch, service_credentials: dict[str, ServiceCredential]
) -> None:
    token = service_credentials["reader"].token.get_secret_value()
    monkeypatch.setenv(
        "SEARCH_SERVICE_CREDENTIALS",
        json.dumps({"paperless": {"token": token, "permissions": ["search:read"]}}),
    )
    settings = Settings(environment="production")
    context = ServiceAuthenticator(settings.service_credentials).authenticate(token, "req")
    assert context.permissions == frozenset({ServicePermission.READ})
    assert context.service_id == "paperless"
    assert token not in repr(settings)
    assert token not in settings.model_dump_json()


def test_environment_registry_replaces_dotenv_without_retaining_identities_or_permissions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    old_token, new_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    (tmp_path / ".env").write_text(
        "SEARCH_SERVICE_CREDENTIALS="
        + json.dumps(
            {
                "retired": {"token": old_token, "permissions": ["search:delete"]},
                "paperless": {"token": old_token, "permissions": ["search:delete"]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "SEARCH_SERVICE_CREDENTIALS",
        json.dumps(
            {
                "paperless": {"token": new_token, "permissions": ["search:read"]},
            }
        ),
    )
    settings = Settings(environment="production")
    assert set(settings.service_credentials) == {"paperless"}
    authenticator = ServiceAuthenticator(settings.service_credentials)
    assert authenticator.authenticate(new_token, "r").permissions == frozenset(
        {ServicePermission.READ}
    )
    with pytest.raises(AuthenticationRequired):
        authenticator.authenticate(old_token, "r")
