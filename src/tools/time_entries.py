"""Time entry management tools for time tracking."""

from typing import Any

from pydantic import Field

from src.server import get_client
from src.tool_registry import tracked_tool
from src.tools.tool_input import ToolInput
from src.utils.dates import IsoDate
from src.utils.formatting import (
    duration_hours,
    format_error,
    format_failure,
    format_page_footer,
    format_success,
    validate_pagination,
)
from src.utils.hal import link_target


class CreateTimeEntryInput(ToolInput):
    """Input model for creating time entries."""

    work_package_id: int = Field(..., description="Work package ID", gt=0)
    hours: float = Field(..., description="Hours spent, decimal (e.g. 1.5)", gt=0)
    spent_on: IsoDate = Field(..., description="Date spent (YYYY-MM-DD)")
    activity_id: int = Field(
        ...,
        description="Activity ID (1=Management, 2=Specification, 3=Development, 4=Testing)",
        gt=0,
    )
    comment: str | None = Field(None, description="Optional comment")


class UpdateTimeEntryInput(ToolInput):
    """Input model for updating time entries."""

    time_entry_id: int = Field(..., description="Time entry ID to update", gt=0)
    hours: float | None = Field(
        None, description="New hours spent, decimal (e.g. 1.5)", gt=0
    )
    spent_on: IsoDate | None = Field(None, description="New date (YYYY-MM-DD)")
    activity_id: int | None = Field(None, description="New activity ID", gt=0)
    comment: str | None = Field(None, description="New comment")


@tracked_tool(tags={"read", "time-entries", "time-entries-read", "list_time_entries"})
async def list_time_entries(
    work_package_id: int | None = None,
    user_id: int | None = None,
    from_date: IsoDate | None = None,
    to_date: IsoDate | None = None,
    offset: int = 0,
    page_size: int = 20,
) -> str:
    """List time entries with optional filters.

    Args:
        work_package_id: Optional filter by work package
        user_id: Optional filter by user
        from_date: Spent on or after this date (YYYY-MM-DD)
        to_date: Spent on or before this date (YYYY-MM-DD)
        offset: Start row, a multiple of page_size
        page_size: Rows, max 100

    Returns:
        One page of time entries, and the total hours of all matching entries
    """
    try:
        if err := validate_pagination(offset, page_size):
            return err

        client = get_client()

        import json

        filters = []
        if work_package_id:
            filters += [
                {"entity_type": {"operator": "=", "values": ["WorkPackage"]}},
                {"entity_id": {"operator": "=", "values": [str(work_package_id)]}},
            ]
        if user_id:
            filters.append({"user": {"operator": "=", "values": [str(user_id)]}})
        if from_date or to_date:
            filters.append(
                {
                    "spent_on": {
                        "operator": "<>d",
                        "values": [from_date or "", to_date or ""],
                    }
                }
            )

        filters_json = json.dumps(filters) if filters else None

        result = await client.get_time_entries(
            filters_json, offset=offset, page_size=page_size
        )
        page = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", len(page))

        if not total:
            return "No time entries found."

        entries = page
        if len(page) < total:
            everything = await client.get_time_entries(filters_json)
            entries = everything.get("_embedded", {}).get("elements", [])

        text = f"✅ **Found {total} time entr{'y' if total == 1 else 'ies'}:**\n\n"

        for entry in page:
            text += f"**Time Entry #{entry.get('id', 'N/A')}**\n"
            text += f"  Hours: {duration_hours(entry.get('hours')):g}\n"
            text += f"  Date: {entry.get('spentOn', 'N/A')}\n"

            work_package = link_target(entry, "workPackage")
            if work_package.id:
                text += f"  Work Package: {work_package.label}\n"
            if user := link_target(entry, "user").title:
                text += f"  User: {user}\n"
            if activity := link_target(entry, "activity").title:
                text += f"  Activity: {activity}\n"

            if entry.get("comment", {}).get("raw"):
                text += f"  Comment: {entry['comment']['raw']}\n"

            text += "\n"

        total_hours = sum(duration_hours(entry.get("hours")) for entry in entries)
        counted = (
            f"all {total}"
            if len(entries) >= total
            else f"only the first {len(entries)} of {total}"
        )
        text += f"**Total Hours**: {total_hours:g} ({counted} matching entries)\n"
        text += format_page_footer(offset, page_size, len(page), total)

        return text

    except Exception as e:
        return format_error(f"Failed to list time entries: {e!s}")


@tracked_tool(tags={"write", "time-entries", "time-entries-write", "create_time_entry"})
async def create_time_entry(input: CreateTimeEntryInput) -> str:
    """Create a new time entry for a work package.

    Activity IDs (common values):
    - 1: Management
    - 2: Specification
    - 3: Development
    - 4: Testing

    Args:
        input: Time entry data including work_package_id, hours, date, activity, and optional comment

    Returns:
        Success message with created time entry details

    Example:
        {
            "work_package_id": 123,
            "hours": 2.5,
            "spent_on": "2025-01-15",
            "activity_id": 3,
            "comment": "Implemented feature X"
        }
    """
    try:
        client = get_client()

        data = {
            "work_package_id": input.work_package_id,
            "hours": str(input.hours),
            "spent_on": input.spent_on,
            "activity_id": input.activity_id,
        }

        if input.comment:
            data["comment"] = input.comment

        result = await client.create_time_entry(data)

        text = format_success("Time entry created successfully!\n\n")
        text += f"**ID**: #{result.get('id', 'N/A')}\n"
        text += f"**Hours**: {duration_hours(result.get('hours')):g}\n"
        text += f"**Date**: {result.get('spentOn', 'N/A')}\n"

        work_package = link_target(result, "workPackage")
        if work_package.id:
            text += f"**Work Package**: {work_package.label}\n"
        if activity := link_target(result, "activity").title:
            text += f"**Activity**: {activity}\n"

        if result.get("comment", {}).get("raw"):
            text += f"**Comment**: {result['comment']['raw']}\n"

        return text

    except Exception as e:
        return format_failure("create time entry", e)


@tracked_tool(tags={"write", "time-entries", "time-entries-write", "update_time_entry"})
async def update_time_entry(input: UpdateTimeEntryInput) -> str:
    """Update an existing time entry.

    Args:
        input: Time entry update data including time_entry_id and fields to update

    Returns:
        Success message with updated time entry details
    """
    try:
        client = get_client()

        update_data: dict[str, Any] = {}

        if input.hours is not None:
            update_data["hours"] = str(input.hours)
        if input.spent_on is not None:
            update_data["spent_on"] = input.spent_on
        if input.activity_id is not None:
            update_data["activity_id"] = input.activity_id
        if input.comment is not None:
            update_data["comment"] = input.comment

        if not update_data:
            return format_error("No fields provided to update")

        result = await client.update_time_entry(input.time_entry_id, update_data)

        text = format_success(
            f"Time entry #{input.time_entry_id} updated successfully!\n\n"
        )
        text += f"**Hours**: {duration_hours(result.get('hours')):g}\n"
        text += f"**Date**: {result.get('spentOn', 'N/A')}\n"

        if activity := link_target(result, "activity").title:
            text += f"**Activity**: {activity}\n"

        if result.get("comment", {}).get("raw"):
            text += f"**Comment**: {result['comment']['raw']}\n"

        return text

    except Exception as e:
        return format_failure("update time entry", e)


@tracked_tool(tags={"write", "time-entries", "time-entries-write", "delete_time_entry"})
async def delete_time_entry(time_entry_id: int) -> str:
    """Delete a time entry.

    Args:
        time_entry_id: ID of the time entry to delete

    Returns:
        Success or error message
    """
    try:
        client = get_client()

        success = await client.delete_time_entry(time_entry_id)

        if success:
            return format_success(f"Time entry #{time_entry_id} deleted successfully")
        else:
            return format_error(f"Failed to delete time entry #{time_entry_id}")

    except Exception as e:
        return format_failure("delete time entry", e)


@tracked_tool(
    tags={
        "read",
        "time-entry-activities",
        "time-entry-activities-read",
        "list_time_entry_activities",
    }
)
async def list_time_entry_activities() -> str:
    """List available time entry activities.

    Note: This endpoint may return 404 on some OpenProject instances, but
    common activity IDs are: 1=Management, 2=Specification, 3=Development, 4=Testing

    Returns:
        List of available activities or common activity IDs
    """
    try:
        client = get_client()

        result = await client.get_time_entry_activities()
        activities = result.get("_embedded", {}).get("elements", [])

        if not activities:
            # Fallback to common activity IDs
            text = "⚠️  **Common Time Entry Activities:**\n\n"
            text += "- **Management** (ID: 1)\n"
            text += "- **Specification** (ID: 2)\n"
            text += "- **Development** (ID: 3)\n"
            text += "- **Testing** (ID: 4)\n"
            text += "\nNote: Use these IDs when creating/updating time entries.\n"
            return text

        text = "✅ **Available Time Entry Activities:**\n\n"
        for activity in activities:
            text += f"- **{activity.get('name', 'Unnamed')}** (ID: {activity.get('id', 'N/A')})\n"
            if activity.get("isDefault"):
                text += "  ✓ Default activity\n"

        return text

    except Exception:
        # Return common activities on error
        text = "⚠️  **Common Time Entry Activities:**\n\n"
        text += "- **Management** (ID: 1)\n"
        text += "- **Specification** (ID: 2)\n"
        text += "- **Development** (ID: 3)\n"
        text += "- **Testing** (ID: 4)\n"
        text += "\nNote: API endpoint unavailable. Use these common IDs.\n"
        return text
