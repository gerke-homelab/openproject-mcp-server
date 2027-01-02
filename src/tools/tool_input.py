"""Shared base class for tool input models."""

from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, model_validator


class ToolInput(BaseModel):
    """Base for every tool input model; rejects keys that the model lacks."""

    model_config = ConfigDict(extra="forbid")


def _omit_null_defaults(schema: dict[str, Any]) -> None:
    """Drop `default: null` from a schema in which null is not a no-op."""
    for prop in schema["properties"].values():
        if prop.get("default", ...) is None:
            del prop["default"]


class ClearableInput(ToolInput):
    """Base for update inputs in which an explicit null clears a field.

    An omitted field keeps its value.
    """

    model_config = ConfigDict(json_schema_extra=_omit_null_defaults)

    _NOT_CLEARABLE: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode="after")
    def _reject_null_for_required_fields(self) -> "ClearableInput":
        nulls = [
            name
            for name in self._NOT_CLEARABLE
            if name in self.model_fields_set and getattr(self, name) is None
        ]
        if nulls:
            raise ValueError(
                f"{', '.join(nulls)} cannot be null. Omit a field to keep its "
                f"value; null clears a field, and these cannot be cleared."
            )
        return self
