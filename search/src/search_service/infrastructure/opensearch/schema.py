"""Versioned schema definition. Incompatibilities require an explicit operator migration."""

from copy import deepcopy
from typing import Any

from search_service.errors import IndexIncompatible

SCHEMA_VERSION = 3
ACTIVE_FILTER = {"term": {"deleted": False}}
ANALYSIS: dict[str, Any] = {
    "analyzer": {
        "public_text": {
            "type": "custom",
            "tokenizer": "public_words",
            "filter": ["public_word_length", "lowercase", "asciifolding"],
        },
        "public_simple": {
            "type": "custom",
            "tokenizer": "keyword",
            "filter": ["lowercase", "asciifolding"],
        },
        "public_cjk": {
            "type": "custom",
            "tokenizer": "public_cjk_runs",
            "filter": ["public_bigrams", "lowercase"],
        },
        "document_text": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["lowercase", "asciifolding"],
        },
    },
    "tokenizer": {
        "public_words": {"type": "pattern", "group": "0", "pattern": r"[\p{L}\p{N}]+"},
        "public_cjk_runs": {
            "type": "pattern",
            "group": "0",
            "pattern": r"[\p{IsHan}\p{IsHiragana}\p{IsKatakana}\p{IsHangul}ーｰ〆ﾞﾟ]+",
        },
    },
    "filter": {
        "public_bigrams": {"type": "ngram", "min_gram": "2", "max_gram": "2"},
        "public_word_length": {"type": "length", "min": "0", "max": "128"},
    },
    "normalizer": {"title_sort": {"type": "custom", "filter": ["lowercase", "asciifolding"]}},
}
PROPERTIES: dict[str, Any] = {
    name: {"type": "long", "coerce": False, "index": True, "doc_values": True}
    for name in (
        "document_id",
        "correspondent_id",
        "document_type_id",
        "tag_ids",
        "owner_id",
        "source_version",
    )
}
PROPERTIES.update(
    title={
        "type": "text",
        "analyzer": "document_text",
        "index": True,
        "fields": {
            "sort": {
                "type": "keyword",
                "normalizer": "title_sort",
                "ignore_above": 1024,
                "index": True,
                "doc_values": True,
            }
        },
    },
    content={"type": "text", "analyzer": "document_text", "index": True},
    created_at={
        "type": "date",
        "format": "strict_date_optional_time_nanos",
        "index": True,
        "doc_values": True,
    },
    modified_at={
        "type": "date",
        "format": "strict_date_optional_time_nanos",
        "index": True,
        "doc_values": True,
    },
    deleted={"type": "boolean", "index": True, "doc_values": True},
)

PUBLIC_TEXT = {"type": "text", "analyzer": "public_text", "index": True}
PUBLIC_METADATA: dict[str, Any] = {
    name: deepcopy(PUBLIC_TEXT)
    for name in ("correspondent", "document_type", "storage_path", "original_filename", "tag")
}
PUBLIC_METADATA.update(
    checksum={"type": "keyword"},
    asn={"type": "long", "coerce": False},
    page_count={"type": "long", "coerce": False},
    storage_path_id={"type": "long", "coerce": False},
    added={"type": "date", "format": "strict_date_optional_time_nanos"},
)
for object_name, names in (
    ("notes", ("note", "user")),
    ("custom_fields", ("name", "value")),
    ("barcodes", ("value", "format")),
):
    # Object arrays intentionally retain the reference's document-level JSON-path matching.
    PUBLIC_METADATA[object_name] = {
        "type": "object",
        "dynamic": "strict",
        "properties": {name: deepcopy(PUBLIC_TEXT) for name in names},
    }
PUBLIC_METADATA["custom_fields"]["properties"].update(
    field_id={"type": "long", "coerce": False},
    data_type={"type": "keyword"},
    typed_value={"type": "object", "enabled": False},
)
PUBLIC_SEARCH = deepcopy(PUBLIC_METADATA)
PUBLIC_SEARCH.pop("storage_path_id")
PUBLIC_SEARCH.update(
    title=deepcopy(PUBLIC_TEXT),
    content=deepcopy(PUBLIC_TEXT),
    simple_title={"type": "text", "analyzer": "public_simple"},
    simple_content={"type": "text", "analyzer": "public_simple"},
    cjk_title={"type": "text", "analyzer": "public_cjk"},
    cjk_content={"type": "text", "analyzer": "public_cjk"},
    cjk_correspondent={"type": "text", "analyzer": "public_cjk"},
    cjk_document_type={"type": "text", "analyzer": "public_cjk"},
    cjk_tag={"type": "text", "analyzer": "public_cjk"},
    created={"type": "date", "format": "strict_date"},
    # Numeric epoch microseconds avoid date's millisecond loss and date_nanos' year limits.
    modified={"type": "long", "coerce": False},
    added={"type": "long", "coerce": False},
    num_notes={"type": "long", "coerce": False},
)
PROPERTIES["public_metadata"] = {
    "type": "object",
    "dynamic": "strict",
    "properties": PUBLIC_METADATA,
}
PROPERTIES["public_search"] = {
    "type": "object",
    "dynamic": "strict",
    "properties": PUBLIC_SEARCH,
}
PROPERTIES["raw_search"] = {
    "type": "object",
    "dynamic": "strict",
    "properties": {name: {"type": "wildcard"} for name in ("title", "content", "correspondent")},
}
PROPERTIES.update(
    payload_checksum={"type": "keyword"},
    indexed_at={"type": "date", "format": "strict_date_optional_time_nanos"},
    suggestions={"type": "keyword", "normalizer": "title_sort", "ignore_above": 256},
    embedding={"type": "knn_vector", "dimension": 384, "data_type": "float", "doc_values": True},
    embedding_model={"type": "keyword"},
    typed_custom_fields={
        "type": "nested",
        "dynamic": "strict",
        "properties": {
            "field_id": {"type": "long", "coerce": False},
            "text": {"type": "keyword"},
            "integer": {"type": "long", "coerce": False},
            "number": {"type": "double", "coerce": False},
            "date": {"type": "date", "format": "strict_date"},
            "boolean": {"type": "boolean"},
        },
    },
)


def index_definition(alias: str, language: str = "none") -> dict[str, Any]:
    properties = deepcopy(PROPERTIES)
    with_mapping_defaults(properties)
    analysis = deepcopy(ANALYSIS)
    if language != "none":
        analysis["filter"]["public_stem"] = {"type": "snowball", "language": language}
        analysis["analyzer"]["public_text"]["filter"].append("public_stem")
    return {
        "settings": {
            "index": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "translog.durability": "request",
                "refresh_interval": "1s",
                "analysis": analysis,
            }
        },
        "mappings": {
            "dynamic": "strict",
            "_meta": {"search_service_schema": SCHEMA_VERSION},
            "properties": properties,
        },
        "aliases": {alias: {"filter": deepcopy(ACTIVE_FILTER), "is_write_index": True}},
    }


def contains_schema(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains_schema(actual[key], value) for key, value in expected.items()
        )
    return bool(actual == expected)


def with_mapping_defaults(properties: dict[str, Any]) -> None:
    # OpenSearch omits explicit defaults in GET mappings. Compare effective settings,
    # still rejecting an explicit index=false or doc_values=false.
    for field in properties.values():
        if "properties" in field:
            field.setdefault("type", "object")
            field.setdefault("enabled", True)
        if field.get("type") in {"text", "keyword", "long", "double", "date", "boolean"}:
            field.setdefault("index", True)
        if field.get("type") in {"keyword", "long", "double", "date", "boolean"}:
            field.setdefault("doc_values", True)
        if field.get("type") == "knn_vector":
            field.setdefault("doc_values", True)
            field.setdefault("data_type", "float")
        with_mapping_defaults(field.get("fields", {}))
        with_mapping_defaults(field.get("properties", {}))


def validate_index(metadata: dict[str, Any], alias: str, language: str = "none") -> None:
    mappings = deepcopy(metadata.get("mappings", {}))
    with_mapping_defaults(mappings.get("properties", {}))
    definition = index_definition(alias, language)
    expected = definition["mappings"]
    alias_config = metadata.get("aliases", {}).get(alias, {})
    settings = metadata.get("settings", {}).get("index", {})
    if (
        not contains_schema(mappings, expected)
        or mappings.get("_source", {}).get("enabled") is False
        or mappings.get("_source", {}).get("excludes")
        or mappings.get("_source", {}).get("includes")
        or settings.get("analysis", {}) != definition["settings"]["index"]["analysis"]
        or settings.get("translog", {}).get("durability") != "request"
        or settings.get("refresh_interval") != "1s"
        or alias_config != {"filter": ACTIVE_FILTER, "is_write_index": True}
    ):
        raise IndexIncompatible()
