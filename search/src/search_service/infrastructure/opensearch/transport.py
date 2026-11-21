"""One client span per logical OpenSearch call, preserving its native retry policy."""

from collections.abc import Collection, Mapping
from typing import Any

from opensearchpy import AsyncTransport

from search_service.telemetry import current_telemetry, inject_context


def operation_name(method: str, path: str) -> str:
    # Only return constants. Paths may contain document IDs and are never exported.
    if "point_in_time" in path:
        return "opensearch.pit"
    if path.endswith("/_search/scroll"):
        return "opensearch.scroll"
    if path.endswith("/_count"):
        return "opensearch.count"
    if path.endswith("/_analyze"):
        return "opensearch.analyze"
    if path.endswith("/_search"):
        return "opensearch.search"
    if "/_cluster/health" in path:
        return "opensearch.health"
    if "/_cluster/state" in path:
        return "opensearch.state"
    if "/_alias" in path:
        return "opensearch.alias"
    if "/_doc/" in path or "/_create/" in path:
        return "opensearch.get" if method == "GET" else "opensearch.index"
    if "/_update/" in path:
        return "opensearch.update"
    return "opensearch.metadata" if method in {"GET", "HEAD"} else "opensearch.schema"


class ObservedAsyncTransport(AsyncTransport):
    async def perform_request(
        self,
        method: str,
        url: str,
        params: Mapping[str, Any] | None = None,
        body: bytes | None = None,
        timeout: int | float | None = None,  # noqa: ASYNC109 - native transport API
        ignore: Collection[int] = (),
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        telemetry = current_telemetry.get()
        if telemetry is None:
            return await super().perform_request(
                method,
                url,
                params=params,
                body=body,
                timeout=timeout,
                ignore=ignore,
                headers=headers,
            )
        with telemetry.operation(operation_name(method, url), backend=True):
            outgoing = dict(headers or {})
            with telemetry.protect("propagation"):
                inject_context(outgoing)
            return await super().perform_request(
                method,
                url,
                params=params,
                body=body,
                timeout=timeout,
                ignore=ignore,
                headers=outgoing,
            )
