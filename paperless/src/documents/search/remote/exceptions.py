"""Sanitized failures for callers of the Search Service ACL."""


class SearchServiceError(Exception):
    """Only operational metadata is retained, never HTTP bodies or credentials."""

    retryable = False

    def __init__(
        self,
        message: str = "Search Service request failed.",
        *,
        status_code: int | None = None,
        request_id: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_id = request_id
        self.retry_after = retry_after


class SearchConfigurationError(SearchServiceError):
    pass


class ExternalIndexingDisabledError(SearchServiceError):
    pass


class SearchConnectionError(SearchServiceError):
    retryable = True


class SearchTimeoutError(SearchServiceError):
    retryable = True


class SearchUnavailableError(SearchServiceError):
    retryable = True


class SearchRateLimitError(SearchUnavailableError):
    pass


class SearchAuthenticationError(SearchServiceError):
    pass


class SearchAuthorizationError(SearchServiceError):
    pass


class SearchContractError(SearchServiceError):
    pass


class SearchSimilarityUnsupportedError(SearchContractError):
    pass


class SearchVersionConflictError(SearchServiceError):
    pass


class SearchNotFoundError(SearchServiceError):
    pass


class SearchResponseError(SearchServiceError):
    pass


class SearchUserNotAuthenticatedError(SearchAuthorizationError):
    pass


class SearchUserPermissionError(SearchAuthorizationError):
    pass


class SearchScopeResolutionError(SearchServiceError):
    pass


class SearchScopeContractError(SearchContractError):
    pass


class SearchScopeTooLargeError(SearchScopeContractError):
    pass


class SearchScopeViolationError(SearchResponseError):
    pass


class SearchRemoteError(SearchServiceError):
    pass
