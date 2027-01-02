"""Work package relation management tools (follows, blocks, relates, etc.)."""

from typing import Any

from pydantic import Field

from src.server import get_client
from src.tool_registry import tracked_tool
from src.tools.tool_input import ToolInput
from src.utils.formatting import (
    format_error,
    format_incomplete,
    format_relation,
    format_relation_for,
    format_success,
)


class CreateRelationInput(ToolInput):
    """Input model for creating work package relations."""

    from_id: int = Field(..., description="Source work package ID", gt=0)
    to_id: int = Field(..., description="Target work package ID", gt=0)
    type: str = Field(
        ...,
        description="Relation type (relates, duplicates, blocks, precedes, follows, includes, requires, partof)",
    )
    lag: int | None = Field(
        None, description="Lag in working days (only for precedes/follows)"
    )
    description: str | None = Field(None, description="Relation description")


class UpdateRelationInput(ToolInput):
    """Input model for updating work package relations."""

    relation_id: int = Field(..., description="Relation ID to update", gt=0)
    lag: int | None = Field(
        None, description="New lag in working days (only for precedes/follows)"
    )
    description: str | None = Field(None, description="New description")


@tracked_tool(
    tags={
        "write",
        "relations",
        "relations-write",
        "create_work_package_relation",
    }
)
async def create_work_package_relation(input: CreateRelationInput) -> str:
    """Create a relation between two work packages.

    Relation types:
    - relates: General association
    - duplicates: Work package A duplicates B
    - blocks: Work package A blocks B
    - precedes: Work package A precedes B (A must finish before B starts)
    - follows: Work package A follows B (B must finish before A starts)
    - includes: Work package A includes B (part-of relationship)
    - requires: Work package A requires B
    - partof: Work package A is part of B

    OpenProject can store the reverse type with the ends swapped (A precedes B
    becomes B follows A). The result shows the relation as stored.

    Args:
        input: Relation data including from_id, to_id, type, and optional lag/description

    Returns:
        Success message with created relation details

    Example:
        {
            "from_id": 123,
            "to_id": 456,
            "type": "follows",
            "lag": 2,
            "description": "Wait 2 days after completion"
        }
    """
    try:
        client = get_client()

        data = {
            "from_id": input.from_id,
            "to_id": input.to_id,
            "type": input.type,
        }

        if input.lag is not None:
            data["lag"] = input.lag
        if input.description:
            data["description"] = input.description

        result = await client.create_work_package_relation(data)

        text = format_success("Relation created successfully!\n\n")
        text += f"**ID**: #{result.get('id', 'N/A')}\n"
        text += format_relation(result)

        return text

    except Exception as e:
        return format_error(f"Failed to create relation: {e!s}")


@tracked_tool(
    tags={
        "read",
        "relations",
        "relations-read",
        "list_work_package_relations",
    }
)
async def list_work_package_relations(work_package_id: int) -> str:
    """List all relations for a work package.

    Args:
        work_package_id: The work package ID

    Returns:
        List of all relations, each stated from the side of this work package
        (for example "blocked by #12: subject")
    """
    try:
        client = get_client()

        # Get relations for a specific work package
        import json

        filters = json.dumps(
            [{"involved": {"operator": "=", "values": [str(work_package_id)]}}]
        )
        result = await client.list_work_package_relations(filters)
        relations = result.get("_embedded", {}).get("elements", [])

        if not relations:
            return f"Work package #{work_package_id} has no relations."

        text = f"✅ **Relations for Work Package #{work_package_id} ({len(relations)}):**\n\n"
        text += f"Read each line as: #{work_package_id} <relation> <other work package>.\n\n"
        for rel in relations:
            text += format_relation_for(rel, work_package_id)
        text += format_incomplete(result)

        return text

    except Exception as e:
        return format_error(f"Failed to list relations: {e!s}")


@tracked_tool(
    tags={
        "read",
        "relations",
        "relations-read",
        "get_work_package_relation",
    }
)
async def get_work_package_relation(relation_id: int) -> str:
    """Get detailed information about a specific relation.

    Args:
        relation_id: The relation ID

    Returns:
        Detailed relation information
    """
    try:
        client = get_client()
        rel = await client.get_work_package_relation(relation_id)

        text = f"✅ **Relation #{rel.get('id')}**\n\n"
        text += format_relation(rel)

        return text

    except Exception as e:
        return format_error(f"Failed to get relation: {e!s}")


@tracked_tool(
    tags={
        "write",
        "relations",
        "relations-write",
        "update_work_package_relation",
    }
)
async def update_work_package_relation(input: UpdateRelationInput) -> str:
    """Update a work package relation (modify lag or description).

    Args:
        input: Relation update data including relation_id and fields to update

    Returns:
        Success message with updated relation details
    """
    try:
        client = get_client()

        update_data: dict[str, Any] = {}

        if input.lag is not None:
            update_data["lag"] = input.lag
        if input.description is not None:
            update_data["description"] = input.description

        if not update_data:
            return format_error("No fields provided to update")

        result = await client.update_work_package_relation(
            input.relation_id, update_data
        )

        text = format_success(
            f"Relation #{input.relation_id} updated successfully!\n\n"
        )
        text += format_relation(result)

        return text

    except Exception as e:
        return format_error(f"Failed to update relation: {e!s}")


@tracked_tool(
    tags={
        "write",
        "relations",
        "relations-write",
        "delete_work_package_relation",
    }
)
async def delete_work_package_relation(relation_id: int) -> str:
    """Delete a work package relation.

    Args:
        relation_id: ID of the relation to delete

    Returns:
        Success or error message
    """
    try:
        client = get_client()

        success = await client.delete_work_package_relation(relation_id)

        if success:
            return format_success(f"Relation #{relation_id} deleted successfully")
        else:
            return format_error(f"Failed to delete relation #{relation_id}")

    except Exception as e:
        return format_error(f"Failed to delete relation: {e!s}")
