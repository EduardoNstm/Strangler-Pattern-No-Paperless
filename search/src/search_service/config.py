import ipaddress
import re
from pathlib import Path
from typing import Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SEARCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    service_name: str = Field(
        default="search-service", min_length=1, max_length=63, pattern=r"^[a-z][a-z0-9-]*$"
    )
    environment: Literal["development", "test", "staging", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    version: str = Field(
        default="0.1.0",
        max_length=64,
        pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$",
    )
    shutdown_timeout_seconds: int = Field(default=15, ge=1, le=300)
    keep_alive_timeout_seconds: int = Field(default=5, ge=1, le=300)
    opensearch_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:9200")
    opensearch_index: str = Field(
        default="search-documents-v1",
        min_length=1,
        max_length=200,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
    )
    opensearch_username: str | None = Field(default=None, min_length=1, repr=False)
    opensearch_password: SecretStr | None = Field(default=None, repr=False)
    opensearch_ca_certs: Path | None = None
    # The official async client applies this total timeout to connection establishment and I/O.
    opensearch_timeout_seconds: float = Field(default=10, gt=0, le=300, allow_inf_nan=False)
    opensearch_max_retries: int = Field(default=2, ge=0, le=5)
    opensearch_conflict_retries: int = Field(default=3, ge=0, le=10)
    readiness_timeout_seconds: float = Field(default=2, gt=0, le=30, allow_inf_nan=False)
    snippet_fragment_size: int = Field(default=240, ge=32, le=1000)
    snippet_max_fragments: int = Field(default=3, ge=1, le=5)

    @field_validator("opensearch_url")
    @classmethod
    def validate_opensearch_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if value.username or value.password or value.query or value.fragment or value.path != "/":
            raise ValueError("Use an origin URL without credentials, a path, query or fragment.")
        return value

    @model_validator(mode="after")
    def validate_opensearch_credentials(self) -> Self:
        if (self.opensearch_username is None) != (self.opensearch_password is None):
            raise ValueError("OpenSearch username and password must be configured together.")
        if self.opensearch_password is not None and not self.opensearch_password.get_secret_value():
            raise ValueError("OpenSearch password must not be empty.")
        return self

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value)
        except ValueError:
            labels = value.split(".")
            if len(value) > 253 or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in labels
            ):
                raise ValueError("Host must be an IP address or a hostname.") from None

            if all(label.isdigit() for label in labels):
                raise ValueError("Invalid IP address.") from None
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value
