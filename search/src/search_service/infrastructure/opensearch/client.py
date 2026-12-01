from opensearchpy import AsyncOpenSearch

from search_service.config import Settings
from search_service.infrastructure.opensearch.transport import ObservedAsyncTransport


def create_client(settings: Settings) -> AsyncOpenSearch:
    auth = None
    if settings.opensearch_username is not None and settings.opensearch_password is not None:
        auth = (settings.opensearch_username, settings.opensearch_password.get_secret_value())
    return AsyncOpenSearch(
        transport_class=ObservedAsyncTransport,
        hosts=[str(settings.opensearch_url)],
        http_auth=auth,
        verify_certs=True,
        ca_certs=str(settings.opensearch_ca_certs) if settings.opensearch_ca_certs else None,
        timeout=settings.opensearch_timeout_seconds,
        max_retries=settings.opensearch_max_retries,
        retry_on_timeout=True,
        retry_on_status=(429, 502, 503, 504),
        http_compress=True,
    )
