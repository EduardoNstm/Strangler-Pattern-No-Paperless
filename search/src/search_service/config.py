import ipaddress
import json
import re
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from search_service.security import ServiceCredential, ServiceId


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SEARCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    service_name: str = Field(
        default="search-service", min_length=1, max_length=63, pattern=r"^[a-z][a-z0-9-]*$"
    )
    environment: Literal["development", "test", "staging", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "text"] = "json"
    metrics_enabled: bool = True
    otel_sdk_disabled: bool = Field(default=False, validation_alias="OTEL_SDK_DISABLED")
    otel_service_name: str | None = Field(
        default=None, min_length=1, max_length=63, validation_alias="OTEL_SERVICE_NAME"
    )
    otel_traces_exporter: Literal["none", "otlp"] = Field(
        default="none", validation_alias="OTEL_TRACES_EXPORTER"
    )
    otel_exporter_otlp_protocol: Literal["http/protobuf"] = Field(
        default="http/protobuf", validation_alias="OTEL_EXPORTER_OTLP_PROTOCOL"
    )
    otel_exporter_otlp_traces_protocol: Literal["http/protobuf"] | None = Field(
        default=None, validation_alias="OTEL_EXPORTER_OTLP_TRACES_PROTOCOL"
    )
    otel_exporter_otlp_endpoint: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://127.0.0.1:4318"), validation_alias="OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    otel_exporter_otlp_traces_endpoint: AnyHttpUrl | None = Field(
        default=None, validation_alias="OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
    )
    otel_exporter_otlp_timeout: float = Field(
        default=2, gt=0, le=30, allow_inf_nan=False, validation_alias="OTEL_EXPORTER_OTLP_TIMEOUT"
    )
    otel_exporter_otlp_traces_timeout: float | None = Field(
        default=None,
        gt=0,
        le=30,
        allow_inf_nan=False,
        validation_alias="OTEL_EXPORTER_OTLP_TRACES_TIMEOUT",
    )
    otel_exporter_otlp_headers: SecretStr | None = Field(
        default=None, repr=False, validation_alias="OTEL_EXPORTER_OTLP_HEADERS"
    )
    otel_exporter_otlp_traces_headers: SecretStr | None = Field(
        default=None, repr=False, validation_alias="OTEL_EXPORTER_OTLP_TRACES_HEADERS"
    )
    otel_traces_sampler: Literal[
        "always_on",
        "always_off",
        "traceidratio",
        "parentbased_always_on",
        "parentbased_always_off",
        "parentbased_traceidratio",
    ] = Field(default="parentbased_traceidratio", validation_alias="OTEL_TRACES_SAMPLER")
    otel_traces_sampler_arg: float = Field(
        default=1, ge=0, le=1, allow_inf_nan=False, validation_alias="OTEL_TRACES_SAMPLER_ARG"
    )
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
    embedding_model_path: Path | None = None
    public_search_language: Literal["none", "English", "Portuguese"] = "none"

    @field_validator("public_search_language", mode="before")
    @classmethod
    def normalize_search_language(cls, value: object) -> object:
        return (
            {"en": "English", "pt": "Portuguese"}.get(value, value)
            if isinstance(value, str)
            else value
        )

    inventory_cursor_secret: SecretStr | None = Field(default=None, min_length=32, repr=False)
    inventory_cursor_ttl_seconds: int = Field(default=300, ge=10, le=900)
    service_credentials: Annotated[dict[ServiceId, ServiceCredential], NoDecode] = Field(
        default_factory=dict, repr=False
    )

    @field_validator("otel_exporter_otlp_endpoint", "otel_exporter_otlp_traces_endpoint")
    @classmethod
    def validate_collector_url(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None and (
            value.username or value.password or value.query or value.fragment
        ):
            raise ValueError("Use a collector URL without credentials, query or fragment.")
        return value

    @field_validator("service_credentials", mode="before")
    @classmethod
    def parse_service_credentials(cls, value: object) -> object:
        # Keep the registry atomic across settings sources. Automatic dict decoding would
        # merge lower-priority identities/permissions into an explicit replacement.
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                raise ValueError("Service credentials must be a JSON object.") from None
        return value

    @model_validator(mode="after")
    def validate_service_credentials(self) -> Self:
        if self.environment in {"staging", "production"} and not self.service_credentials:
            raise ValueError("Service credentials are required outside development and tests.")
        tokens = [entry.token.get_secret_value() for entry in self.service_credentials.values()]
        if len(tokens) != len(set(tokens)):
            raise ValueError("Each service must have a distinct credential.")
        return self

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
