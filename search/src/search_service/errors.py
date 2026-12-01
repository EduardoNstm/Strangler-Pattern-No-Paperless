class ApplicationError(Exception):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class OperationNotSupported(ApplicationError):
    def __init__(self, message: str) -> None:
        super().__init__("OPERATION_NOT_SUPPORTED", message, 501)


class SearchUnavailable(ApplicationError):
    def __init__(self) -> None:
        super().__init__("SEARCH_UNAVAILABLE", "The search service is unavailable.", 503)


class InvalidSearchQuery(ApplicationError):
    def __init__(self, message: str) -> None:
        super().__init__("INVALID_SEARCH_QUERY", message, 422)


class SearchExecutionFailed(ApplicationError):
    def __init__(self) -> None:
        super().__init__("SEARCH_EXECUTION_FAILED", "The search could not be completed.", 503)


class VersionConflict(ApplicationError):
    def __init__(self) -> None:
        super().__init__(
            "VERSION_CONFLICT", "The revision conflicts with the current document state.", 409
        )


class IndexIncompatible(ApplicationError):
    def __init__(self) -> None:
        super().__init__(
            "INDEX_INCOMPATIBLE", "The document index requires an explicit schema migration.", 503
        )


class IndexMissing(ApplicationError):
    def __init__(self) -> None:
        super().__init__("INDEX_MISSING", "The document index is unavailable.", 503)


class IndexWriteFailed(ApplicationError):
    def __init__(self) -> None:
        super().__init__("INDEX_WRITE_FAILED", "The document revision could not be stored.", 503)
