# SEARCH wire snapshot; exported schemas and checksum fixtures verify compatibility.
"""Version 1 of the bounded, engine-independent advanced query language.

There is deliberately no query-string parser or caller-provided engine DSL here.
"""

from __future__ import annotations

import re
from datetime import UTC
from datetime import date
from datetime import datetime
from typing import Annotated
from typing import Any
from typing import Literal
from typing import Self

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

MAX_DEPTH = 8
MAX_NODES = 64
MAX_COMPLEXITY = 256
MAX_TEXT = 256
MAX_TERMS = 32

PublicField = Literal[
    "title",
    "content",
    "correspondent",
    "document_type",
    "storage_path",
    "original_filename",
    "tag",
    "checksum",
    "asn",
    "page_count",
    "num_notes",
    "created",
    "modified",
    "added",
    "notes.note",
    "notes.user",
    "custom_fields.name",
    "custom_fields.value",
    "barcodes.value",
    "barcodes.format",
    "document_id",
    "correspondent_id",
    "document_type_id",
    "tag_ids",
    "owner_id",
    "storage_path_id",
]
TEXT_FIELDS = frozenset(
    {
        "title",
        "content",
        "correspondent",
        "document_type",
        "storage_path",
        "original_filename",
        "tag",
        "notes.note",
        "notes.user",
        "custom_fields.name",
        "custom_fields.value",
        "barcodes.value",
        "barcodes.format",
    },
)
INTEGER_FIELDS = frozenset(
    {
        "asn",
        "page_count",
        "num_notes",
        "document_id",
        "correspondent_id",
        "document_type_id",
        "tag_ids",
        "owner_id",
        "storage_path_id",
    },
)
DATE_FIELDS = frozenset({"created", "modified", "added"})
PATTERN_FIELDS = frozenset(field for field in TEXT_FIELDS if "." not in field) | {
    "checksum",
}


class RelativeDate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    relative: Literal[
        "now",
        "today",
        "yesterday",
        "tomorrow",
        "this_week",
        "this_month",
        "this_year",
    ]
    offset_days: int = Field(default=0, ge=-36600, le=36600)


Scalar = (
    Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]
    | Annotated[int, Field(ge=0, le=2**63 - 1)]
    | RelativeDate
)


class QueryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Term(QueryModel):
    op: Literal["term"]
    field: PublicField
    value: Scalar


class Phrase(QueryModel):
    op: Literal["phrase"]
    field: PublicField
    value: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]
    slop: Annotated[int, Field(ge=0, le=16)] = Field(
        default=0,
        exclude_if=lambda v: v == 0,
    )


class Prefix(QueryModel):
    op: Literal["prefix"]
    field: PublicField
    value: Annotated[str, Field(min_length=1, max_length=128)]


class Wildcard(QueryModel):
    op: Literal["wildcard"]
    field: PublicField
    value: Annotated[str, Field(min_length=1, max_length=128)]
    syntax: Literal["literal-star-question", "glob-brackets-v1"] = Field(
        default="literal-star-question",
        exclude_if=lambda v: v == "literal-star-question",
    )


class Fuzzy(QueryModel):
    op: Literal["fuzzy"]
    field: PublicField
    value: Annotated[str, Field(min_length=2, max_length=64)]
    distance: Annotated[int, Field(ge=1, le=2)] = 1


class Range(QueryModel):
    op: Literal["range"]
    field: PublicField
    gt: Scalar | None = None
    gte: Scalar | None = None
    lt: Scalar | None = None
    lte: Scalar | None = None


class Exists(QueryModel):
    op: Literal["exists"]
    field: PublicField


class And(QueryModel):
    op: Literal["AND"]
    children: Annotated[list[Node], Field(min_length=2, max_length=MAX_NODES - 1)]


class Or(QueryModel):
    op: Literal["OR"]
    children: Annotated[list[Node], Field(min_length=2, max_length=MAX_NODES - 1)]


class Not(QueryModel):
    op: Literal["NOT"]
    child: Node


class Binary(QueryModel):
    op: Literal["ANDNOT", "ANDMAYBE", "REQUIRE"]
    left: Node
    right: Node


class Boost(QueryModel):
    op: Literal["boost"]
    child: Node
    weight: Annotated[float, Field(gt=0, le=10, allow_inf_nan=False)]


Node = Annotated[
    Term
    | Phrase
    | Prefix
    | Wildcard
    | Fuzzy
    | Range
    | Exists
    | And
    | Or
    | Not
    | Binary
    | Boost,
    Field(discriminator="op"),
]


def checked_scalar(field: str, value: str | int | RelativeDate) -> str | int:
    if isinstance(value, RelativeDate):
        raise ValueError("Relative dates require an enclosing temporal AST context.")
    if field in INTEGER_FIELDS:
        if type(value) is not int or (
            field not in {"asn", "page_count", "num_notes"} and value == 0
        ):
            raise ValueError(
                "This field requires an integer of the declared field type.",
            )
    elif field in DATE_FIELDS:
        if not isinstance(value, str):
            raise ValueError("Date fields require an ISO date or RFC 3339 timestamp.")
        if field == "created":
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
                raise ValueError("created requires an ISO YYYY-MM-DD date.")
            date.fromisoformat(value)
        else:
            from documents.search.remote.wire import TIMESTAMP_ADAPTER
            from documents.search.remote.wire import parse_timestamp

            timestamp = TIMESTAMP_ADAPTER.validate_python(parse_timestamp(value))
            try:
                timestamp.astimezone(UTC)
            except OverflowError:
                raise ValueError("Timestamp outside the UTC range.") from None
    elif not isinstance(value, str) or not value.strip():
        raise ValueError("Text fields require nonempty text.")
    return value


def validate_tree(root: Node) -> None:
    stack = [(root, 1)]
    count = cost = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        cost += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            raise ValueError("Advanced queries exceed the depth or node limit.")
        if isinstance(node, (And, Or)):
            stack.extend((child, depth + 1) for child in node.children)
        elif isinstance(node, (Not, Boost)):
            stack.append((node.child, depth + 1))
        elif isinstance(node, Binary):
            stack.extend([(node.left, depth + 1), (node.right, depth + 1)])
        elif isinstance(node, Range):
            if node.field not in INTEGER_FIELDS | DATE_FIELDS:
                raise ValueError(
                    "Ranges are available only for integer and date fields.",
                )
            if (node.gt is not None and node.gte is not None) or (
                node.lt is not None and node.lte is not None
            ):
                raise ValueError("Use a single lower bound and a single upper bound.")
            values = [
                v for v in (node.gt, node.gte, node.lt, node.lte) if v is not None
            ]
            if not values:
                raise ValueError("A range needs at least one bound.")
            for value in values:
                checked_scalar(node.field, value)
            lower = node.gt if node.gt is not None else node.gte
            upper = node.lt if node.lt is not None else node.lte
            if lower is not None and upper is not None:
                a: Any = lower
                b: Any = upper
                if node.field in {"modified", "added"}:
                    a = datetime.fromisoformat(str(lower))
                    b = datetime.fromisoformat(str(upper))
                if a > b or (a == b and (node.gt is not None or node.lt is not None)):
                    raise ValueError("The range is empty or reversed.")
        elif isinstance(node, Exists):
            # JSON paths are not existence-searchable in the reference registry.
            if "." in node.field:
                raise ValueError("Existence on JSON subpaths is not supported.")
        else:
            checked_scalar(node.field, node.value)
            if isinstance(node.value, str):
                if any(0xD800 <= ord(c) <= 0xDFFF for c in node.value):
                    raise ValueError("Text must contain Unicode scalar values.")
                cost += len(node.value)
            if isinstance(node, Phrase) and node.field not in TEXT_FIELDS:
                raise ValueError("Phrases require a text field.")
            if isinstance(node, (Prefix, Wildcard, Fuzzy)):
                if node.field not in PATTERN_FIELDS:
                    raise ValueError("This field does not support text patterns.")
                if any(c.isspace() for c in node.value):
                    raise ValueError(
                        "Patterns and fuzzy values must be a single token.",
                    )
                if isinstance(node, Wildcard):
                    # Bracket classes and escaping require a separate language version.
                    if "\\" in node.value or (
                        node.syntax == "literal-star-question"
                        and any(c in node.value for c in "[]")
                    ):
                        raise ValueError(
                            "Wildcard v1 supports only literal text, * and ?.",
                        )
                    if node.syntax == "glob-brackets-v1":
                        glob_parts(node.value)
                    wildcards = node.value.count("*") + node.value.count("?")
                    if not 1 <= wildcards <= 4 or not node.value.strip("*?"):
                        raise ValueError(
                            "Use 1..4 wildcard operators and a literal anchor.",
                        )
                    cost += 24 * wildcards
                elif any(c in node.value for c in "*?\\[]"):
                    raise ValueError("This operator requires literal text.")
                if isinstance(node, Fuzzy):
                    cost += 32 * node.distance
        if cost > MAX_COMPLEXITY:
            raise ValueError("Advanced query complexity exceeds the declared budget.")


def glob_parts(value: str) -> list[tuple[str, str]]:
    parts = []
    offset = 0
    while offset < len(value):
        char = value[offset]
        if char in "*?":
            parts.append(("operator", char))
            offset += 1
        elif char == "[":
            end = value.find("]", offset + 1)
            body = value[offset + 1 : end]
            if end < 0 or not 1 <= len(body) <= 32 or any(c in body for c in "[\\"):
                raise ValueError("Invalid bounded wildcard character class.")
            if body.startswith("!"):
                body = "^" + body[1:]
            if body in {"^", "-"}:
                raise ValueError("Empty wildcard class.")
            for i, c in enumerate(body):
                if c == "-" and 0 < i < len(body) - 1 and body[i - 1] > body[i + 1]:
                    raise ValueError("Reversed wildcard character range.")
            parts.append(("class", body))
            offset = end + 1
        else:
            end = offset + 1
            while end < len(value) and value[end] not in "*?[":
                end += 1
            parts.append(("literal", value[offset:end]))
            offset = end
    return parts


class AdvancedQuery(QueryModel):
    version: Literal[1]
    root: Node
    reference_time: str | None = Field(
        default=None,
        max_length=40,
        exclude_if=lambda v: v is None,
    )
    timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        exclude_if=lambda v: v is None,
    )

    @model_validator(mode="before")
    @classmethod
    def bound_raw_tree(cls, value: Any) -> Any:
        # Bound input before recursive Pydantic parsing (also handles malicious deep JSON).
        if isinstance(value, dict):
            if "version" in value and type(value["version"]) is not int:
                raise ValueError("The AST version must be an integer.")
            stack = [(value.get("root"), 1)]
            count = 0
            while stack:
                node, depth = stack.pop()
                count += 1
                if depth > MAX_DEPTH or count > MAX_NODES:
                    raise ValueError("Advanced queries exceed the depth or node limit.")
                if isinstance(node, dict):
                    if isinstance(node.get("children"), list):
                        if len(node["children"]) > MAX_NODES:
                            raise ValueError(
                                "Advanced queries exceed the depth or node limit.",
                            )
                        stack.extend((child, depth + 1) for child in node["children"])
                    if "child" in node:
                        stack.append((node["child"], depth + 1))
                    for name in ("left", "right"):
                        if name in node:
                            stack.append((node[name], depth + 1))
            value = resolve_relative_dates(value)
        return value

    @model_validator(mode="after")
    def validate_query(self) -> Self:
        validate_tree(self.root)
        return self


def resolve_relative_dates(value: dict[str, Any]) -> dict[str, Any]:
    from copy import deepcopy
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from zoneinfo import ZoneInfoNotFoundError

    value = deepcopy(value)
    reference = value.get("reference_time")
    zone = value.get("timezone")
    instant = None
    if reference is not None or zone is not None:
        from documents.search.remote.wire import TIMESTAMP_ADAPTER
        from documents.search.remote.wire import parse_timestamp

        if not isinstance(reference, str) or not isinstance(zone, str):
            raise ValueError(
                "Relative dates require reference_time and an IANA timezone.",
            )
        try:
            instant = TIMESTAMP_ADAPTER.validate_python(
                parse_timestamp(reference),
            ).astimezone(
                ZoneInfo(zone),
            )
        except ZoneInfoNotFoundError:
            raise ValueError("Unknown IANA timezone.") from None
        except OverflowError:
            raise ValueError(
                "Reference time is outside the supported temporal range.",
            ) from None
    # Walk iteratively with the same budgets as the AST before touching children.
    stack = [(value.get("root"), 1)]
    count = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            raise ValueError("Advanced queries exceed the depth or node limit.")
        if not isinstance(node, dict):
            continue
        if isinstance(node.get("children"), list):
            stack.extend((child, depth + 1) for child in node["children"])
        if "child" in node:
            stack.append((node["child"], depth + 1))
        for name in ("left", "right"):
            if name in node:
                stack.append((node[name], depth + 1))
        if node.get("field") not in DATE_FIELDS:
            continue
        for key in ("value", "gt", "gte", "lt", "lte"):
            relative = node.get(key)
            if not isinstance(relative, dict):
                continue
            if instant is None:
                raise ValueError(
                    "Relative dates require reference_time and an IANA timezone.",
                )
            if set(relative) - {"relative", "offset_days"}:
                raise ValueError("Invalid relative date expression.")
            offset = relative.get("offset_days", 0)
            if type(offset) is not int or not -36600 <= offset <= 36600:
                raise ValueError("Relative date offset exceeds budget.")
            keyword = relative.get("relative")
            if keyword not in {
                "now",
                "today",
                "yesterday",
                "tomorrow",
                "this_week",
                "this_month",
                "this_year",
            }:
                raise ValueError("Unknown relative date keyword.")
            resolved = instant
            if keyword != "now":
                resolved = resolved.replace(hour=0, minute=0, second=0, microsecond=0)
            if keyword == "yesterday":
                offset -= 1
            elif keyword == "tomorrow":
                offset += 1
            elif keyword == "this_week":
                offset -= resolved.weekday()
            elif keyword == "this_month":
                resolved = resolved.replace(day=1)
            elif keyword == "this_year":
                resolved = resolved.replace(month=1, day=1)
            try:
                resolved += timedelta(days=offset)
            except OverflowError:
                raise ValueError(
                    "Relative date is outside the supported temporal range.",
                ) from None
            node[key] = (
                resolved.date().isoformat()
                if node["field"] == "created"
                else (resolved.astimezone(UTC).isoformat(timespec="microseconds"))
            )
    return value
