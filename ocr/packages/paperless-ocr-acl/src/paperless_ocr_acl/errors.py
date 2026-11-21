"""Typed ACL errors, shared by canonical and shadow operations."""
from documents.parsers import ParseError

class OCRACLParseError(ParseError):
    """A parser error with a stable, content-free classification code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        # A transport failure alone cannot prove that an accepted job stopped.
        self.fallback_safe = code == "CIRCUIT_OPEN"


