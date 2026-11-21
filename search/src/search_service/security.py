"""Service identities and capabilities, independent of end-user permissions."""

import hashlib
import hmac
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from search_service.errors import ApplicationError

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/-]+={0,2}", re.ASCII)
ServiceId = Annotated[str, Field(strict=True, pattern=r"^[a-z][a-z0-9-]{0,62}$")]


class ServicePermission(StrEnum):
    READ = "search:read"
    INDEX = "search:index"
    DELETE = "search:delete"
    SUGGEST = "search:suggest"
    SIMILAR = "search:similar"
    INSPECT = "search:inspect"
    REBUILD = "search:rebuild"


class ServiceCredential(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    token: SecretStr = Field(repr=False)
    # Grant READ only to the Paperless component trusted to supply document allowlists.
    permissions: frozenset[ServicePermission] = frozenset()

    @field_validator("token")
    @classmethod
    def validate_token(cls, token: SecretStr) -> SecretStr:
        value = token.get_secret_value()
        if not 32 <= len(value) <= 512 or TOKEN_PATTERN.fullmatch(value) is None:
            raise ValueError("Service tokens must contain 32-512 Bearer-compatible characters.")
        return token


@dataclass(frozen=True, slots=True)
class AuthenticationContext:
    service_id: str
    permissions: frozenset[ServicePermission]
    request_id: str


class AuthenticationRequired(ApplicationError):
    def __init__(self) -> None:
        super().__init__("UNAUTHORIZED", "Service authentication is required.", 401)


class PermissionDenied(ApplicationError):
    def __init__(self) -> None:
        super().__init__(
            "FORBIDDEN", "The service is not permitted to perform this operation.", 403
        )


class ServiceAuthenticator:
    def __init__(self, credentials: dict[str, ServiceCredential]) -> None:
        # Retain fixed-size digests, never raw tokens, in the runtime authenticator.
        self._services = tuple(
            (
                hashlib.sha256(credential.token.get_secret_value().encode("ascii")).digest(),
                service_id,
                credential.permissions,
            )
            for service_id, credential in credentials.items()
        )

    def authenticate(self, token: str, request_id: str) -> AuthenticationContext:
        supplied = hashlib.sha256(token.encode("ascii")).digest()
        authenticated = None
        # Check every configured identity; do not reveal which entry matched by early return.
        for expected, service_id, permissions in self._services:
            if hmac.compare_digest(supplied, expected):
                authenticated = AuthenticationContext(service_id, permissions, request_id)
        if authenticated is None:
            raise AuthenticationRequired()
        return authenticated
