"""Versioned schema definition. Incompatibilities require an explicit operator migration."""

from copy import deepcopy
from typing import Any

from search_service.errors import IndexIncompatible

SCHEMA_VERSION = 1
ACTIVE_FILTER = {"term": {"deleted": False}}
ANALYSIS = {
    "analyzer": {
        "document_text": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["lowercase", "asciifolding"],
        }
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


def index_definition(alias: str) -> dict[str, Any]:
    return {
        "settings": {
            "index": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "translog.durability": "request",
                "refresh_interval": "1s",
                "analysis": deepcopy(ANALYSIS),
            }
        },
        "mappings": {
            "dynamic": "strict",
            "_meta": {"search_service_schema": SCHEMA_VERSION},
            "properties": deepcopy(PROPERTIES),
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
        if field.get("type") in {"text", "keyword", "long", "date", "boolean"}:
            field.setdefault("index", True)
        if field.get("type") in {"keyword", "long", "date", "boolean"}:
            field.setdefault("doc_values", True)
        with_mapping_defaults(field.get("fields", {}))


def validate_index(metadata: dict[str, Any], alias: str) -> None:
    mappings = deepcopy(metadata.get("mappings", {}))
    with_mapping_defaults(mappings.get("properties", {}))
    expected = index_definition(alias)["mappings"]
    alias_config = metadata.get("aliases", {}).get(alias, {})
    settings = metadata.get("settings", {}).get("index", {})
    if (
        not contains_schema(mappings, expected)
        or mappings.get("_source", {}).get("enabled") is False
        or mappings.get("_source", {}).get("excludes")
        or mappings.get("_source", {}).get("includes")
        or not contains_schema(settings.get("analysis", {}), ANALYSIS)
        or settings.get("translog", {}).get("durability") != "request"
        or settings.get("refresh_interval") != "1s"
        or alias_config != {"filter": ACTIVE_FILTER, "is_write_index": True}
    ):
        raise IndexIncompatible()
