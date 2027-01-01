"""The multi-value ID parameter shared by the work-package query tools."""

import json
import re
from typing import Annotated, Any

from pydantic import SkipValidation

ID_LIST_SHAPE = (
    'a list of integers (e.g. [1, 2]) or a comma-separated string of IDs (e.g. "1,2")'
)

IdList = Annotated[list[int] | int | str | None, SkipValidation]
"""Validation is left to `parse_ids`, so every refusal carries its message."""


def parse_ids(param: str, value: Any) -> list[str]:
    """Return the IDs in `value` as the strings an OpenProject filter takes.

    Raises:
        ValueError: If `value` is not one or more positive integer IDs.
    """
    items: Any = value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                items = json.loads(text)
            except ValueError:
                items = None
        else:
            parts = [part.strip() for part in text.split(",")]
            items = [int(p) if re.fullmatch("[0-9]+", p) else None for p in parts]
    elif type(value) is int:
        items = [value]

    if (
        not isinstance(items, list)
        or not items
        or any(type(item) is not int or item < 1 for item in items)
    ):
        got = json.dumps(value, ensure_ascii=False, default=str)
        raise ValueError(f"{param} must be {ID_LIST_SHAPE}. Got: {got}.")
    return [str(item) for item in items]


def id_filter(field: str, param: str, value: Any) -> list[dict[str, Any]]:
    """Build the filter for a multi-value ID parameter; None means "no filter"."""
    if value is None:
        return []
    return [{field: {"operator": "=", "values": parse_ids(param, value)}}]
