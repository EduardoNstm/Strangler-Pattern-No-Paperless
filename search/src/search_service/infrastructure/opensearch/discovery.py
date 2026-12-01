"""Suggestions and similarity operate only on the caller's authorized document set."""

import re
from typing import Any

from opensearchpy import TransportError

from search_service.application.search import validate_result_window
from search_service.contracts import (
    ResultPagination,
    SearchResponse,
    SimilarRequest,
    SuggestRequest,
    SuggestResponse,
)
from search_service.infrastructure.opensearch.query import build_metadata_filters
from search_service.infrastructure.opensearch.results import convert_search_response
from search_service.infrastructure.opensearch.store import OpenSearchStore, infrastructure_error


def scope_query(ids: list[int]) -> dict[str, Any]:
    return {
        "bool": {
            "filter": [
                {"term": {"deleted": False}},
                {"terms": {"document_id": ids}} if ids else {"match_none": {}},
            ]
        }
    }


class Discovery:
    def __init__(self, store: OpenSearchStore) -> None:
        self.store = store

    async def suggest(self, request: SuggestRequest) -> SuggestResponse:
        try:
            generation = await self.store.get_generation()
            physical = self.store.index
            if not request.authorization_scope.allowed_document_ids:
                return SuggestResponse(suggestions=[], index_generation=generation)
            analyzed = await self.store.client.indices.analyze(
                body={
                    "tokenizer": "keyword",
                    "filter": ["lowercase", "asciifolding"],
                    "text": request.query,
                }
            )
            prefix = analyzed["tokens"][0]["token"]
            # Lucene regex is constructed from literal input, not query syntax.
            from search_service.infrastructure.opensearch.public_query import regex_literal

            response = await self.store.client.search(
                index=physical,
                body={
                    "size": 0,
                    "query": scope_query(request.authorization_scope.allowed_document_ids),
                    "aggs": {
                        "suggestions": {
                            "terms": {
                                "field": "suggestions",
                                "include": regex_literal(prefix) + ".*",
                                "size": request.limit,
                                "order": {"_key": "asc"},
                            }
                        }
                    },
                },
            )
            if response.get("timed_out") or response.get("_shards", {}).get("failed", 0):
                from search_service.errors import SearchExecutionFailed

                raise SearchExecutionFailed()
            suggestions = [
                item["key"] for item in response["aggregations"]["suggestions"]["buckets"]
            ]
            if len(suggestions) > request.limit or len(suggestions) != len(set(suggestions)):
                from search_service.errors import SearchExecutionFailed

                raise SearchExecutionFailed()
            return SuggestResponse(suggestions=suggestions, index_generation=generation)
        except TransportError as exc:
            raise infrastructure_error(exc) from None

    async def similar(self, request: SimilarRequest) -> SearchResponse:
        validate_result_window(request.pagination)
        try:
            generation = await self.store.get_generation()
            physical = self.store.index
            empty = SearchResponse(
                results=[],
                index_generation=generation,
                pagination=ResultPagination(**request.pagination.model_dump(), total=0),
            )
            allowed = request.authorization_scope.allowed_document_ids
            # Do not even look up an unauthorized origin, and expose the same empty response.
            if request.document_id not in allowed:
                return empty
            query = scope_query(allowed)
            query["bool"]["filter"].append({"term": {"document_id": request.document_id}})
            response = await self.store.client.search(
                index=physical,
                body={
                    "query": query,
                    "size": 1,
                    "_source": ["title", "content"],
                },
            )
            if response.get("timed_out") or response.get("_shards", {}).get("failed", 0):
                from search_service.errors import SearchExecutionFailed

                raise SearchExecutionFailed()
            hits = response["hits"]["hits"]
            if not hits:
                return empty
            source = hits[0]["_source"]
            # Tokenize actual stored OCR; no ID distance, title equality or global term list.
            text = source["content"] + " " + source["title"]
            tokens: list[str] = []
            for match in re.finditer(r"[^\W_]+", text.lower()):
                token = match[0]
                if len(token.encode("utf-8")) <= 128 and token not in tokens:
                    if len(" ".join([*tokens, token])) > 4096:
                        break
                    tokens.append(token)
                if len(tokens) == 32:
                    break
            if not tokens:
                return empty
            query = scope_query(allowed)
            query["bool"].update(
                must_not=[{"term": {"document_id": request.document_id}}],
                must=[
                    {
                        "multi_match": {
                            "query": " ".join(tokens),
                            "fields": ["title", "content"],
                            "operator": "or",
                        }
                    }
                ],
            )
            query["bool"]["filter"].extend(build_metadata_filters(request.filters))
            response = await self.store.client.search(
                index=physical,
                body={
                    "query": query,
                    "from": (request.pagination.page - 1) * request.pagination.page_size,
                    "size": request.pagination.page_size,
                    "track_total_hits": True,
                    "sort": [{"_score": "desc"}, {"document_id": "asc"}],
                    "_source": ["document_id", "source_version", "indexed_at"],
                },
            )
            result = convert_search_response(
                response, request.pagination, include_highlights=False, include_metadata=True
            )
            return result.model_copy(update={"index_generation": generation})
        except TransportError as exc:
            raise infrastructure_error(exc) from None
