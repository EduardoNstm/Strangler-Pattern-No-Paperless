# SEARCH wire snapshot; exported schemas and checksum fixtures verify compatibility.
import math
from datetime import date
from typing import Literal
from typing import Self

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

FieldType = Literal["text", "integer", "number", "date", "boolean"]


def validate_typed(kind: str, value: object) -> None:
    valid = {
        "text": isinstance(value, str),
        "integer": type(value) is int and -(2**63) <= value < 2**63,
        "number": isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value),
        "boolean": type(value) is bool,
        "date": isinstance(value, str),
    }[kind]
    if not valid:
        raise ValueError("Custom field value does not match its declared type.")
    if kind == "date":
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError("Use an ISO date.")
        date.fromisoformat(value)


class CustomFieldFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    field_id: int = Field(gt=0, le=2**63 - 1)
    data_type: FieldType
    operator: Literal["eq", "gt", "gte", "lt", "lte", "exists"] = "eq"
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def typed(self) -> Self:
        if self.operator == "exists":
            if self.value is not None:
                raise ValueError("Existence does not accept a value.")
        else:
            validate_typed(self.data_type, self.value)
            if self.operator != "eq" and self.data_type not in {
                "integer",
                "number",
                "date",
            }:
                raise ValueError("Ranges require a numeric or date field.")
        return self
