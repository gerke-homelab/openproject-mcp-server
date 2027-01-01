"""Relation input shared by the relation tools and create_work_package.

This module does not import ``src.server``, which imports every tool module.
"""

import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field, model_validator

from src.client import (
    OpenProjectAPIError,
    OpenProjectClient,
    UnconfirmedWriteError,
    ValueNotStoredError,
    _require_lag_support,
)
from src.tools.tool_input import ToolInput
from src.utils.formatting import RELATION_WORDS, format_failure
from src.utils.hal import embedded_resources

_API_TYPES = {words: api_type for api_type, words in RELATION_WORDS.items()}
_OPPOSITES = {
    "blocked by": "blocks",
    "duplicated by": "duplicates",
    "required by": "requires",
}


def _to_words(relation_type: Any) -> Any:
    """Accept the API name of a type too, with the direction that it has there."""
    if isinstance(relation_type, str):
        return RELATION_WORDS.get(relation_type, relation_type)
    return relation_type


RelationType = Annotated[
    Literal[
        "relates to",
        "blocks",
        "blocked by",
        "precedes",
        "follows",
        "duplicates",
        "duplicated by",
        "includes",
        "part of",
        "requires",
        "required by",
    ],
    BeforeValidator(_to_words),
]


class CreateRelationInput(ToolInput):
    """Input model for creating work package relations."""

    from_id: int = Field(..., description="Source work package ID", gt=0)
    to_id: int = Field(..., description="Target work package ID", gt=0)
    type: RelationType
    lag: int | None = Field(
        None, description="Lag in working days (only for precedes/follows)"
    )
    description: str | None = Field(None, description="Relation description")

    def api_data(self) -> dict[str, Any]:
        """Return the client's fields, in the direction that OpenProject stores."""
        ends = {"from_id": self.from_id, "to_id": self.to_id}
        if self.type in _OPPOSITES:
            ends = {"from_id": self.to_id, "to_id": self.from_id}
        api_type = _OPPOSITES.get(self.type) or _API_TYPES.get(self.type, self.type)
        data: dict[str, Any] = {**ends, "type": api_type}
        if self.lag is not None:
            data["lag"] = self.lag
        if self.description:
            data["description"] = self.description
        return data


class NewRelation(ToolInput):
    """Read as: the new work package <type> #<to_id>, e.g. blocked by #12."""

    type: RelationType
    to_id: int = Field(..., gt=0)
    lag: int | None = Field(
        None, description="Working days, for precedes/follows", ge=-2000, le=2000
    )
    description: str | None = None

    @model_validator(mode="after")
    def _refuse_unsupported_lag(self) -> "NewRelation":
        if self.lag is not None:
            _require_lag_support(self.type)
        return self


@dataclass
class AddedRelations:
    """The result of ``_add_relations``.

    ``work_package`` is the new work package after the last relation that was
    created; a relation can move its dates.
    """

    work_package: dict[str, Any]
    is_complete: bool = True
    text: str = ""


def _date_range(work_package: dict[str, Any]) -> str:
    """Return the dates of a work package; a milestone has one ``date``."""
    if work_package.get("date"):
        return str(work_package["date"])
    start, due = work_package.get("startDate"), work_package.get("dueDate")
    if not start and not due:
        return "no dates"
    return f"{start or 'no start'} to {due or 'no end'}"


async def _add_relations(
    client: OpenProjectClient, created: dict[str, Any], relations: list[NewRelation]
) -> AddedRelations:
    """Create the relations of a work package that was created a moment ago.

    A refused relation, or one that lost a value, does not stop the others. Any
    other error does, because each further request could wait for the same timeout
    while the caller does not know yet that the work package exists. The text
    gives the call for each relation that was not created.
    """
    wp_id = created["id"]
    added = AddedRelations(work_package=created)
    lines = []
    is_stopped = False
    for relation in relations:
        request = CreateRelationInput(from_id=wp_id, **relation.model_dump())
        statement = f"#{wp_id} {relation.type} #{relation.to_id}"
        arguments = request.model_dump(exclude_none=True)
        call = (
            "call create_work_package_relation "
            f"{json.dumps({'input': arguments}, ensure_ascii=False)}"
        )
        if is_stopped:
            lines.append(f"- ❌ Not sent: {statement}. To create it, {call}")
            continue
        not_stored: ValueNotStoredError | None = None
        try:
            result = await client.create_work_package_relation(request.api_data())
        except ValueNotStoredError as e:
            not_stored = e
            result = e.resource
        except Exception as e:
            added.is_complete = False
            is_stopped = not isinstance(e, OpenProjectAPIError)
            failure = format_failure(f"create relation '{statement}'", e)
            lines.append(f"- {failure}\n  If it is missing, {call}")
            if relation.type == "follows" and isinstance(e, UnconfirmedWriteError):
                lines.append(
                    f"  If it exists, it possibly moved the dates of #{wp_id}."
                )
            continue

        ends = {end.get("id"): end for end in embedded_resources(result).values()}
        other = ends.get(relation.to_id, {})
        added.work_package = {**added.work_package, **ends.get(wp_id, {})}
        if not_stored:
            added.is_complete = False
            failure = format_failure("create relation", not_stored)
            lines.append(f"- {statement}: {failure}")
            continue
        details = f"relation #{result.get('id')}"
        if result.get("lag"):
            details += f", lag {result['lag']} days"
        if relation.type == "precedes":
            details += f"; it can move the dates of #{relation.to_id}"
        lines.append(f"- {statement}: {other.get('subject', 'Unknown')} ({details})")

    before, after = _date_range(created), _date_range(added.work_package)
    if before != after:
        lines.append(
            f"OpenProject moved the dates of #{wp_id} because of the 'follows' "
            f"relation: {before} became {after}."
        )
    if lines:
        added.text = "**Relations**:\n" + "\n".join(lines) + "\n"
    return added
