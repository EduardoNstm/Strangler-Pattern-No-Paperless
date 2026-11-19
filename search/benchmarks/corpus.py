"""Seeded synthetic OCR and contract-aware query expectations."""

import hashlib
import json
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from search_service.contracts import IndexDocumentRequest, SearchRequest


@dataclass(frozen=True)
class Document:
    document_id: int
    payload: dict[str, Any]


@dataclass(frozen=True)
class Scenario:
    name: str
    request: SearchRequest
    expected_ids: tuple[int, ...]
    require_highlights: bool = False


def generate_corpus(count: int, seed: int, base_id: int = 0) -> list[Document]:
    rng = random.Random(seed)  # noqa: S311 -- Reproducible synthetic text, never credentials.
    start = datetime(2024, 1, 1, tzinfo=UTC)
    documents = []
    for index in range(count):
        words = rng.choices(("arquivo", "registro", "sintetico", "texto", "pagina"), k=40)
        prefix = "benchcommon benchoriginal "
        if index % 50 == 0:
            prefix += "benchrare "
        if index % 4 == 0:
            prefix += "benchcompound "
        title = f"benchtitle {index:05d}"
        if index % 2:
            title += " documento sintetico de demonstracao para pesquisa"
        date = start + timedelta(days=index % 365)
        payload = IndexDocumentRequest.model_validate(
            {
                "title": title,
                "content": prefix + (" ".join(words) + " ") * (1, 12, 120)[index % 3],
                "created_at": date.isoformat(),
                "modified_at": date.isoformat(),
                "tag_ids": [1, 10 + index % 3],
                "document_type_id": 1 + index % 2,
                "correspondent_id": 1 + index % 4,
                "owner_id": 1 + index % 5,
                "source_version": 1,
            }
        ).model_dump(mode="json")
        documents.append(Document(base_id + index + 1, payload))
    return documents


def corpus_digest(documents: list[Document]) -> str:
    # IDs are namespaced by execution; content remains comparable across executions.
    canonical = json.dumps([doc.payload for doc in documents], sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()


def scenario(
    name: str,
    documents: list[Document],
    *,
    query: str = "benchcommon",
    allowed_ids: list[int] | None = None,
    expected_ids: list[int] | None = None,
    filters: dict[str, Any] | None = None,
    page: int = 1,
    page_size: int = 10,
    highlights: bool = False,
) -> Scenario:
    all_ids = [doc.document_id for doc in documents]
    return Scenario(
        name,
        SearchRequest.model_validate(
            {
                "query": query,
                "filters": filters or {},
                "authorization_scope": {
                    "allowed_document_ids": all_ids if allowed_ids is None else allowed_ids
                },
                "sort": {"field": "document_id", "direction": "asc"},
                "pagination": {"page": page, "page_size": page_size},
            }
        ),
        tuple(sorted(all_ids if expected_ids is None else expected_ids)),
        highlights,
    )


def search_scenarios(documents: list[Document]) -> list[Scenario]:
    ids = [doc.document_id for doc in documents]
    scoped = ids[::2]
    filtered = [
        doc.document_id
        for doc in documents
        if 11 in doc.payload["tag_ids"]
        and doc.payload["document_type_id"] == 2
        and doc.payload["correspondent_id"] == 2
    ]
    dated = [
        doc.document_id
        for doc in documents
        if "2024-01-11" <= doc.payload["created_at"] <= "2024-01-21T23:59:59Z"
    ]
    page_size = min(10, max(1, len(ids) // 2))
    return [
        scenario("common", documents),
        scenario("rare", documents, query="benchrare", expected_ids=ids[::50]),
        scenario("absent", documents, query="benchabsent", expected_ids=[]),
        # The real API uses OR between text terms, so the expected union is the full corpus.
        scenario("multiple_terms", documents, query="benchcommon benchcompound"),
        scenario("title", documents, query="benchtitle"),
        scenario(
            "filters",
            documents,
            filters={"tag_ids": [1, 11], "document_type_ids": [2], "correspondent_ids": [2]},
            expected_ids=filtered,
        ),
        scenario(
            "dates",
            documents,
            filters={
                "created_at_from": "2024-01-11T00:00:00Z",
                "created_at_to": "2024-01-21T23:59:59Z",
            },
            expected_ids=dated,
        ),
        scenario("page_first", documents, page_size=page_size),
        scenario("page_deep", documents, page=max(2, len(ids) // page_size), page_size=page_size),
        # Highlights are always included by this contract; there is no on/off request flag.
        scenario("highlights", documents, highlights=True),
        scenario("authorized_scope", documents, allowed_ids=scoped, expected_ids=scoped),
        scenario("empty_scope", documents, allowed_ids=[], expected_ids=[]),
    ]
