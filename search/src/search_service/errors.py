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
