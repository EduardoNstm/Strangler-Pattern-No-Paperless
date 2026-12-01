"""Validate engine output and expose only the existing response contract."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from search_service.contracts import (
    Identifier,
    Pagination,
    ResultPagination,
    SearchResponse,
    SourceVersion,
    Timestamp,
)
from search_service.contracts import SearchResult as Result
from search_service.errors import SearchExecutionFailed
from search_service.infrastructure.opensearch.highlights import (
    DEFAULT_HIGHLIGHT_OPTIONS,
    MAX_PRESENTATION_BYTES,
    HighlightOptions,
    convert_highlights,
)


class EngineModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class HitSource(EngineModel):
    document_id: Identifier
    source_version: SourceVersion | None = None
    indexed_at: Timestamp | None = None


class Hit(EngineModel):
    source: HitSource = Field(alias="_source")
    score: Annotated[float, Field(ge=0, allow_inf_nan=False)] = Field(alias="_score")
    # Presentation is optional and validated separately; malformed highlights must not hide hits.
    highlight: object = None


class Total(EngineModel):
    value: Annotated[int, Field(ge=0)]
    relation: Literal["eq"]


class Hits(EngineModel):
    total: Total
    hits: list[Hit]


class Shards(EngineModel):
    total: Annotated[int, Field(gt=0)]
    successful: Annotated[int, Field(gt=0)]
    failed: Literal[0]


class EngineResponse(EngineModel):
    timed_out: Literal[False]
    shards: Shards = Field(alias="_shards")
    hits: Hits
    terminated_early: Literal[False] = False


def convert_search_response(
    response: object,
    pagination: Pagination,
    *,
    highlight_options: HighlightOptions = DEFAULT_HIGHLIGHT_OPTIONS,
    include_highlights: bool = True,
    include_metadata: bool = False,
) -> SearchResponse:
    try:
        parsed = EngineResponse.model_validate(response)
    except ValidationError:
        raise SearchExecutionFailed() from None
    hits, total = parsed.hits.hits, parsed.hits.total.value
    offset = (pagination.page - 1) * pagination.page_size
    if (
        parsed.shards.successful != parsed.shards.total
        or len(hits) != min(pagination.page_size, max(0, total - offset))
        or len({hit.source.document_id for hit in hits}) != len(hits)
    ):
        raise SearchExecutionFailed()
    results: list[Result] = []
    remaining_bytes = MAX_PRESENTATION_BYTES
    for hit in hits:
        result = Result(document_id=hit.source.document_id, score=hit.score)
        highlights = (
            convert_highlights(hit.highlight, highlight_options) if include_highlights else []
        )
        while highlights:
            candidate = Result(
                document_id=hit.source.document_id,
                score=hit.score,
                snippet=highlights[0].fragment,
                highlights=highlights,
            )
            size = len(candidate.model_dump_json().encode("utf-8"))
            if size <= remaining_bytes:
                remaining_bytes -= size
                result = candidate
                break
            highlights.pop()
        if include_metadata:
            result = result.model_copy(
                update={
                    "source_version": hit.source.source_version,
                    "indexed_at": hit.source.indexed_at,
                }
            )
        results.append(result)
    return SearchResponse(
        results=results,
        pagination=ResultPagination(**pagination.model_dump(), total=total),
    )
