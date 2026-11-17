from dataclasses import dataclass
from typing import Any, Protocol


class ConcurrentWrite(Exception):
    """The atomic create/compare-and-swap failed; reload before retrying."""


@dataclass(frozen=True)
class StoredRevision:
    source: dict[str, Any]
    sequence_number: int
    primary_term: int


class DocumentStore(Protocol):
    async def get(self, document_id: int) -> StoredRevision | None: ...

    async def put(self, source: dict[str, Any], *, expected: StoredRevision | None) -> None:
        """Durably replace the full source, atomically checking the expected revision.

        With no expected revision, create only if absent. Raise ConcurrentWrite on races.
        Return only after persistence and search visibility have been acknowledged.
        """
        ...
