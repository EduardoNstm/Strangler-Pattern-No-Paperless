from __future__ import annotations

import math
import re
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field
from typing import Self

from django.conf import settings

from documents.search.remote.exceptions import SearchConfigurationError
from paperless.network import validate_outbound_http_url

query_generation = ContextVar("query_generation", default=None)


@dataclass(frozen=True)
class SearchServiceConfig:
    """Validated configuration, constructed in the process using the client."""

    url: str = ""
    token: str = field(default="", repr=False)
    connect_timeout: float = 5.0
    read_timeout: float = 30.0
    external_indexing_enabled: bool = False
    operation_timeout: float | None = None
    # Optional physical index UUID expected by an explicit reconciliation caller.
    index_generation: str | None = None

    def __post_init__(self) -> None:
        if self.index_generation is not None and (
            not isinstance(self.index_generation, str)
            or not 1 <= len(self.index_generation) <= 128
        ):
            raise SearchConfigurationError("Invalid Search Service index generation.")
        timeouts = [self.connect_timeout, self.read_timeout]
        if self.operation_timeout is not None:
            timeouts.append(self.operation_timeout)
        for timeout in timeouts:
            if (
                isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout)
                or timeout <= 0
            ):
                raise SearchConfigurationError(
                    "Search Service timeouts must be finite positive numbers.",
                )
        if self.url:
            try:
                parsed = validate_outbound_http_url(self.url, allow_internal=True)
                if (
                    parsed.username is not None
                    or parsed.password is not None
                    or parsed.query
                    or parsed.fragment
                    or any(char.isspace() or ord(char) < 32 for char in self.url)
                    or "\\" in self.url
                    or parsed.port == 0
                ):
                    raise ValueError
            except (TypeError, ValueError):
                raise SearchConfigurationError(
                    "Search Service URL must be an HTTP(S) base URL without credentials, query or fragment.",
                ) from None
        if self.token and not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", self.token):
            raise SearchConfigurationError("Invalid Search Service Bearer token.")
        if self.external_indexing_enabled:
            self.require_connection()

    def require_connection(self) -> None:
        if not self.url or not self.token:
            raise SearchConfigurationError(
                "Search Service URL and service token are required.",
            )

    @classmethod
    def from_settings(cls) -> Self:
        return cls(
            url=settings.SEARCH_SERVICE_URL,
            token=settings.SEARCH_SERVICE_TOKEN,
            connect_timeout=settings.SEARCH_SERVICE_CONNECT_TIMEOUT,
            read_timeout=settings.SEARCH_SERVICE_TIMEOUT,
            external_indexing_enabled=settings.SEARCH_EXTERNAL_INDEXING_ENABLED,
            index_generation=query_generation.get()
            or getattr(settings, "SEARCH_EXPECTED_GENERATION", "")
            or None,
        )
