"""Exact cosine search with prefiltered candidates; hybrid uses RRF(k=60)."""

from typing import Any

from search_service.contracts import ResultPagination, SearchRequest, SearchResponse
from search_service.embeddings import MODEL_ID
from search_service.errors import InvalidSearchQuery, SearchUnavailable
from search_service.infrastructure.opensearch.results import convert_search_response
from search_service.infrastructure.opensearch.store import OpenSearchStore

HYBRID_WINDOW = 1000


class VectorSearch:
    def __init__(self, store: OpenSearchStore) -> None:
        self.store = store

    async def ready(self, index: str | None = None, allowed_ids: list[int] | None = None) -> bool:
        if not self.store.embeddings.ready:
            return False
        filters: list[dict[str, Any]] = [{"term": {"deleted": False}}]
        if allowed_ids is not None:
            filters.append({"terms": {"document_id": allowed_ids}})
        response = await self.store.client.count(
            index=index or self.store.index,
            body={
                "query": {
                    "bool": {
                        "filter": filters,
                        "must_not": [
                            {
                                "bool": {
                                    "filter": [
                                        {"exists": {"field": "embedding"}},
                                        {"term": {"embedding_model": MODEL_ID}},
                                    ]
                                }
                            }
                        ],
                    }
                }
            },
        )
        shards = response.get("_shards", {})
        return bool(response["count"] == 0 and not shards.get("failed", 0))

    async def search(
        self, request: SearchRequest, lexical: dict[str, Any], physical: str | None = None
    ) -> SearchResponse:
        store = self.store
        physical = physical or store.index
        if not await self.ready(physical, request.authorization_scope.allowed_document_ids):
            raise SearchUnavailable()
        if request.strategy == "hybrid" and (
            request.pagination.page * request.pagination.page_size > HYBRID_WINDOW
        ):
            raise InvalidSearchQuery("Hybrid pagination exceeds the 1000-candidate window.")
        vector = await store.embeddings.encode(request.query)
        # Reuse filters including allowlist and typed metadata, before cosine evaluation.
        filters = lexical["query"]["bool"]["filter"]
        filters = [
            *filters,
            {"term": {"embedding_model": MODEL_ID}},
        ]
        pit = await store.client.create_pit(index=physical, params={"keep_alive": "2m"})
        try:
            snapshot = {"id": pit["pit_id"], "keep_alive": "2m"}
            # Materialize only authorized identifiers BEFORE scoring, in the same PIT.
            # Lucene bundled with OpenSearch 3.2 can throw in BooleanScorerSupplier
            # for filtered script_score over mixed vector/tombstone segments. A single
            # numeric terms query avoids that path while retaining all scoped filters.
            identifiers: list[int] = []
            after = None
            while True:
                selection: dict[str, Any] = {
                    "pit": snapshot,
                    "query": {"bool": {"filter": filters}},
                    "size": 500,
                    "sort": [{"document_id": "asc"}],
                    "_source": ["document_id"],
                    "track_total_hits": False,
                }
                if after is not None:
                    selection["search_after"] = after
                response = await store.client.search(body=selection)
                if response.get("timed_out") or response["_shards"]["failed"]:
                    raise SearchUnavailable()
                batch = response["hits"]["hits"]
                identifiers.extend(hit["_source"]["document_id"] for hit in batch)
                if len(identifiers) > len(set(request.authorization_scope.allowed_document_ids)):
                    raise SearchUnavailable()
                if len(batch) < 500:
                    break
                after = batch[-1]["sort"]
            if not identifiers:
                return SearchResponse(
                    results=[],
                    pagination=ResultPagination(**request.pagination.model_dump(), total=0),
                )
            semantic = {
                **lexical,
                "pit": snapshot,
                "query": {
                    "script_score": {
                        "query": {"terms": {"document_id": identifiers}},
                        "script": {
                            "lang": "knn",
                            "source": "knn_score",
                            "params": {
                                "field": "embedding",
                                "query_value": vector,
                                "space_type": "cosinesimil",
                            },
                        },
                    }
                },
            }
            semantic.pop("highlight", None)
            if request.strategy == "semantic":
                response = await store.client.search(body=semantic)
                return convert_search_response(
                    response,
                    request.pagination,
                    include_highlights=False,
                    include_metadata=request.include_metadata,
                )
            lists = []
            truncated = False
            for body in (lexical, semantic):
                body = {
                    **body,
                    "from": 0,
                    "size": HYBRID_WINDOW,
                    "pit": snapshot,
                }
                response = await store.client.search(body=body)
                if response.get("timed_out") or response["_shards"]["failed"]:
                    raise SearchUnavailable()
                lists.append(response["hits"]["hits"])
                truncated |= response["hits"]["total"]["value"] > HYBRID_WINDOW
            scores: dict[int, float] = {}
            hits: dict[int, Any] = {}
            for ranking in lists:
                for rank, hit in enumerate(ranking, 1):
                    identifier = hit["_source"]["document_id"]
                    scores[identifier] = scores.get(identifier, 0.0) + 1 / (60 + rank)
                    hits.setdefault(identifier, hit)
            ordered = sorted(scores, key=lambda identifier: (-scores[identifier], identifier))
            truncated |= len(ordered) > HYBRID_WINDOW
            ordered = ordered[:HYBRID_WINDOW]
            start = (request.pagination.page - 1) * request.pagination.page_size
            page = []
            for identifier in ordered[start : start + request.pagination.page_size]:
                page.append({**hits[identifier], "_score": scores[identifier]})
            response = {
                "timed_out": False,
                "_shards": {"total": 1, "successful": 1, "failed": 0},
                "hits": {"total": {"value": len(ordered), "relation": "eq"}, "hits": page},
            }
            result = convert_search_response(
                response, request.pagination, include_metadata=request.include_metadata
            )
            if truncated:
                result.pagination.total_relation = "gte"
            return result
        finally:
            await store.client.delete_pit(body={"pit_id": [pit["pit_id"]]})
