"""Work package management tools."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar, Self

from pydantic import Field, GetJsonSchemaHandler, model_validator
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from src.client import (
    OpenProjectClient,
    UnconfirmedWriteError,
    ValueNotStoredError,
)
from src.server import allows_tool, get_client
from src.tool_registry import tracked_tool
from src.tools.relation_writes import NewRelation, _add_relations
from src.tools.tool_input import ClearableInput, ToolInput
from src.utils import dates
from src.utils.concurrency import started
from src.utils.dates import IsoDate
from src.utils.formatting import (
    change_texts,
    comment_text,
    due_date_of,
    format_error,
    format_failure,
    format_incomplete,
    format_page_footer,
    format_success,
    format_work_package_detail,
    format_work_package_list,
    validate_pagination,
)
from src.utils.hal import activity_author, embedded_resources, resolve_user_names
from src.utils.id_filters import IdList, id_filter
from src.utils.list_details import read_row_details
from src.utils.list_fields import with_closed_statuses

logger = logging.getLogger(__name__)


def _own_tool(resource: str, name: str) -> tuple[str, frozenset[str]]:
    return name, frozenset({"write", resource, f"{resource}-write", name})


OWN_TOOLS = {
    "parent_id": _own_tool("hierarchy", "set_work_package_parent"),
    "relations": _own_tool("relations", "create_work_package_relation"),
    "comment": _own_tool("activities", "add_work_package_comment"),
}


class CombinedWriteInput(ToolInput):
    """Input whose fields can do the write of another tool.

    If the tag filter hides that tool, the field is refused and is not in the
    definition. Otherwise a filter on the tool would not prevent its write.
    """

    @model_validator(mode="after")
    def _refuse_writes_of_hidden_tools(self) -> Self:
        for field, (tool, tags) in OWN_TOOLS.items():
            if getattr(self, field, None) and not allows_tool(tags):
                raise ValueError(
                    f"{field} is not available: the tag filter of this server hides "
                    f"{tool}, which does the same write. Nothing was written."
                )
        return self

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = handler.resolve_ref_schema(schema)["properties"]
        for field, (_, tags) in OWN_TOOLS.items():
            if not allows_tool(tags):
                properties.pop(field, None)
        return schema


# Pydantic models for type-safe input validation
class CreateWorkPackageInput(CombinedWriteInput):
    """Input model for creating work packages with validation."""

    project_id: int = Field(
        ..., description="Project ID where work package will be created", gt=0
    )
    subject: str = Field(
        ..., description="Work package title/subject", min_length=1, max_length=255
    )
    type_id: int = Field(
        ..., description="Type ID (use list_types to see available types)", gt=0
    )
    description: str | None = Field(
        None, description="Detailed description in raw format"
    )
    start_date: IsoDate | None = Field(None, description="Start date (YYYY-MM-DD)")
    due_date: IsoDate | None = Field(None, description="Due date (YYYY-MM-DD)")
    assignee_id: int | None = Field(None, description="Assignee user ID", gt=0)
    status_id: int | None = Field(None, description="Status ID", gt=0)
    priority_id: int | None = Field(None, description="Priority ID", gt=0)
    version_id: int | None = Field(
        None, description="Version/milestone ID to assign work package to", gt=0
    )
    custom_fields: dict[str, Any] | None = Field(
        None,
        description=(
            "Custom field values keyed by API name, e.g. "
            '{"customField12": "JIRA-123"}. Use the OpenProject /api/v3/work_packages/'
            "form (or the admin custom-fields page) to find a field's customField<N> id. "
            "List, user, version and hierarchy fields are not supported."
        ),
    )
    parent_id: int | None = Field(None, description="Parent work package ID", gt=0)
    relations: list[NewRelation] | None = Field(None, max_length=10)

    @model_validator(mode="after")
    def _refuse_relations_that_openproject_refuses(self) -> "CreateWorkPackageInput":
        targets = [relation.to_id for relation in self.relations or []]
        repeated = sorted({i for i in targets if targets.count(i) > 1})
        if repeated:
            raise ValueError(
                "OpenProject allows one relation between two work packages; given "
                f"more than once: {', '.join(f'#{i}' for i in repeated)}."
            )
        if self.parent_id in targets:
            raise ValueError(
                f"#{self.parent_id} is the parent; OpenProject refuses a relation to "
                "it."
            )
        return self


class UpdateWorkPackageInput(CombinedWriteInput, ClearableInput):
    """Input model for updating work packages with validation.

    An omitted field keeps its value. An explicit null clears the field.
    """

    _NOT_CLEARABLE: ClassVar[tuple[str, ...]] = (
        "subject",
        "type_id",
        "status_id",
        "priority_id",
        "custom_fields",
    )

    work_package_id: int = Field(..., description="Work package ID to update", gt=0)
    subject: str | None = Field(
        None, description="New subject/title", min_length=1, max_length=255
    )
    description: str | None = Field(None, description="New description; null clears it")
    type_id: int | None = Field(None, description="New type ID", gt=0)
    status_id: int | None = Field(None, description="New status ID", gt=0)
    priority_id: int | None = Field(None, description="New priority ID", gt=0)
    assignee_id: int | None = Field(
        None, description="New assignee user ID; null unassigns", gt=0
    )
    start_date: IsoDate | None = Field(
        None,
        description=(
            "New start date (YYYY-MM-DD); null clears it "
            "(on a milestone, clear start_date and due_date together)"
        ),
    )
    due_date: IsoDate | None = Field(
        None,
        description=(
            "New due date (YYYY-MM-DD); null clears it "
            "(on a milestone, clear start_date and due_date together)"
        ),
    )
    percentage_done: int | None = Field(
        None,
        description=(
            "Progress percentage (0-100); null clears it, and also clears the "
            "remaining work if the work package has a work estimate"
        ),
        ge=0,
        le=100,
    )
    version_id: int | None = Field(
        None,
        description="Version/milestone ID to assign work package to; null removes it",
        gt=0,
    )
    custom_fields: dict[str, Any] | None = Field(
        None,
        description=(
            'Custom field values keyed by API name, e.g. {"customField12": "JIRA-123"}. '
            "List, user, version and hierarchy fields are not supported."
        ),
    )
    validate_status_transition: bool = Field(
        True,
        description=(
            "When changing status_id, first verify the target is a legal "
            "workflow transition from the current status and fail early with the "
            "allowed options if not. Set False to skip the check (e.g. trusted "
            "bulk loads / migrations where the status is known-valid)."
        ),
    )
    comment: str | None = Field(
        None,
        description="Comment (markdown) to add if the update succeeds",
        pattern=r"\S",
    )


@tracked_tool(
    tags={"read", "work-packages", "work-packages-read", "list_work_packages"}
)
async def list_work_packages(
    project_id: int | None = None,
    assignee_id: int | None = None,
    active_only: bool = True,
    offset: int = 0,
    page_size: int = 20,
    priority_ids: IdList = None,
    type_ids: IdList = None,
    status_ids: IdList = None,
    version_ids: IdList = None,
    due_before: IsoDate | None = None,
    due_after: IsoDate | None = None,
    created_after: IsoDate | None = None,
    updated_after: IsoDate | None = None,
    unassigned_only: bool = False,
    overdue_only: bool = False,
    percentage_done_min: int | None = None,
    percentage_done_max: int | None = None,
    author_id: int | None = None,
    parent_id: int | None = None,
    no_parent_only: bool = False,
    details: bool = False,
) -> str:
    """List work packages (tasks). All filters combine with AND.

    Args:
        project_id: Project ID to filter by
        assignee_id: Assignee user ID (ignored if unassigned_only=True)
        active_only: If True, only show open work packages (default: True)
        offset: Start row, a multiple of page_size
        page_size: Number of results per page (default: 20, max: 100)
        priority_ids: Priority IDs: [1, 2] or "1,2"
        type_ids: Type IDs: [1, 2] or "1,2"
        status_ids: Status IDs: [1, 2] or "1,2" (overrides active_only)
        version_ids: Version IDs: [1, 2] or "1,2"
        due_before: Due on or before this date (YYYY-MM-DD)
        due_after: Due on or after this date (YYYY-MM-DD)
        created_after: Created on or after this UTC date (YYYY-MM-DD)
        updated_after: Updated on or after this UTC date (YYYY-MM-DD)
        unassigned_only: If True, only show tasks without assignee
        overdue_only: If True, only show tasks due before today (ignores
            due_before and due_after)
        percentage_done_min: Minimum completion percentage (0-100)
        percentage_done_max: Maximum completion percentage (0-100)
        author_id: User ID of the author
        parent_id: Parent work package ID (direct children only)
        no_parent_only: If True, only show top-level tasks (ignores parent_id)
        details: Also show parent, version, % done, last update, open blockers and
            the newest comment (page_size max 50). To brief on many work packages,
            use this in place of one get_work_package for each.

    Returns:
        Formatted list of work packages matching all specified filters

    Examples:
        Find tasks of two types due in one week:
        {
            "type_ids": [1, 2],
            "due_after": "2025-12-08",
            "due_before": "2025-12-15"
        }

        Find overdue unassigned tasks in project #5:
        {
            "project_id": 5,
            "unassigned_only": true,
            "overdue_only": true
        }
    """
    try:
        client = get_client()

        # Build filters list
        filters_list: list[dict[str, Any]] = []

        # === STATUS FILTER ===
        # Priority: status_ids > overdue_only > active_only
        if status_filter := id_filter("status", "status_ids", status_ids):
            filters_list.extend(status_filter)
        elif overdue_only:
            # Overdue mode: must be open
            filters_list.append({"status": {"operator": "o", "values": []}})
        elif active_only:
            # Open status only
            filters_list.append({"status": {"operator": "o", "values": []}})
        else:
            # All statuses (open + closed)
            filters_list.append({"status": {"operator": "*", "values": []}})

        # === ASSIGNEE FILTER ===
        if unassigned_only:
            # Unassigned takes priority over assignee_id
            filters_list.append({"assignee": {"operator": "!*", "values": []}})
        elif assignee_id:
            filters_list.append(
                {"assignee": {"operator": "=", "values": [str(assignee_id)]}}
            )

        # === PRIORITY FILTER ===
        filters_list.extend(id_filter("priority", "priority_ids", priority_ids))

        # === TYPE FILTER ===
        filters_list.extend(id_filter("type", "type_ids", type_ids))

        # === VERSION FILTER ===
        filters_list.extend(id_filter("version", "version_ids", version_ids))

        # === DATE FILTERS ===
        # Overdue filter (special case)
        if overdue_only:
            filters_list.append(_due_before_today(dates.today()))
        else:
            # Regular due date filters
            if due_before and due_after:
                # Date range
                filters_list.append(
                    {"dueDate": {"operator": "<>d", "values": [due_after, due_before]}}
                )
            elif due_before:
                # Before specific date (use range from old date to due_before)
                filters_list.append(
                    {
                        "dueDate": {
                            "operator": "<>d",
                            "values": ["2000-01-01", due_before],
                        }
                    }
                )
            elif due_after:
                # After specific date (use range from due_after to far future)
                filters_list.append(
                    {
                        "dueDate": {
                            "operator": "<>d",
                            "values": [due_after, "2099-12-31"],
                        }
                    }
                )

        # Created after filter
        if created_after:
            # Use date range from created_after to far future
            filters_list.append(
                {
                    "createdAt": {
                        "operator": "<>d",
                        "values": [created_after, "2099-12-31"],
                    }
                }
            )

        # Updated after filter
        if updated_after:
            # Use date range from updated_after to far future
            filters_list.append(
                {
                    "updatedAt": {
                        "operator": "<>d",
                        "values": [updated_after, "2099-12-31"],
                    }
                }
            )

        # === PERCENTAGE FILTER ===
        if percentage_done_min is not None and percentage_done_max is not None:
            # Range filter
            if percentage_done_min > percentage_done_max:
                return format_error(
                    "percentage_done_min cannot be greater than percentage_done_max"
                )
            # Use two filters: >= min AND <= max
            filters_list.append(
                {
                    "percentageDone": {
                        "operator": ">=",
                        "values": [str(percentage_done_min)],
                    }
                }
            )
            filters_list.append(
                {
                    "percentageDone": {
                        "operator": "<=",
                        "values": [str(percentage_done_max)],
                    }
                }
            )
        elif percentage_done_min is not None:
            # Minimum only
            if percentage_done_min < 0 or percentage_done_min > 100:
                return format_error("percentage_done_min must be between 0 and 100")
            filters_list.append(
                {
                    "percentageDone": {
                        "operator": ">=",
                        "values": [str(percentage_done_min)],
                    }
                }
            )
        elif percentage_done_max is not None:
            # Maximum only
            if percentage_done_max < 0 or percentage_done_max > 100:
                return format_error("percentage_done_max must be between 0 and 100")
            filters_list.append(
                {
                    "percentageDone": {
                        "operator": "<=",
                        "values": [str(percentage_done_max)],
                    }
                }
            )

        # === AUTHOR FILTER ===
        if author_id:
            filters_list.append(
                {"author": {"operator": "=", "values": [str(author_id)]}}
            )

        # === PARENT FILTER ===
        if no_parent_only:
            # Top-level tasks only (no parent)
            filters_list.append({"parent": {"operator": "!*", "values": []}})
        elif parent_id:
            # Specific parent
            filters_list.append(
                {"parent": {"operator": "=", "values": [str(parent_id)]}}
            )

        # Convert filters to JSON
        filters = json.dumps(filters_list) if filters_list else None

        # Validate pagination parameters
        if err := validate_pagination(offset, page_size, details):
            return err

        result, closed = await with_closed_statuses(
            client,
            client.get_work_packages(
                project_id=project_id,
                filters=filters,
                offset=offset,
                page_size=page_size,
                list_fields_only=not details,
            ),
            open_only=not status_filter and (overdue_only or active_only),
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", len(work_packages))

        # Format response
        text = format_work_package_list(
            work_packages,
            closed,
            details=await read_row_details(client, work_packages) if details else None,
        )

        text += format_page_footer(offset, page_size, len(work_packages), total)

        return text

    except Exception as e:
        return format_error(f"Failed to list work packages: {e!s}")


_EXTRA_SEARCH_SECONDS = 10


def _search_filters(query: str, active_only: bool, full_text: bool) -> str:
    return json.dumps(
        [
            {
                "search" if full_text else "subjectOrId": {
                    "operator": "**",
                    "values": [query],
                }
            },
            {"status": {"operator": "o" if active_only else "*", "values": []}},
        ]
    )


async def _count_matches(project_id: int | None, filters: str) -> int | None:
    """Count the matches of another search, or return None if that fails."""
    try:
        async with asyncio.timeout(_EXTRA_SEARCH_SECONDS):
            result = await get_client().get_work_packages(
                project_id=project_id, filters=filters, offset=0, page_size=1
            )
        return int(result["total"])
    except Exception:
        return None


async def _explain_empty_search(
    query: str, project_id: int | None, active_only: bool, full_text: bool
) -> str:
    """Say what was searched, and which other parameters find something."""
    fields = (
        "subject, description, comments and custom fields"
        if full_text
        else "subject and ID"
    )
    status = "open" if active_only else "open and closed"
    place = f"project #{project_id}" if project_id else "all visible projects"
    text = (
        f"🔍 No work packages found matching '{query}'. "
        f"Searched: {fields} of {status} work packages in {place}."
    )
    others = []
    if active_only:
        others.append(
            (
                "Closed",
                f"{'full_text=true, ' if full_text else ''}active_only=false",
                _search_filters(query, False, full_text),
            )
        )
    if not full_text:
        others.append(
            (
                "Full text, open and closed",
                "full_text=true, active_only=false",
                _search_filters(query, False, True),
            )
        )
    counts = await asyncio.gather(
        *[_count_matches(project_id, filters) for _, _, filters in others]
    )
    for (name, parameters, _), count in zip(others, counts, strict=True):
        if count is None:
            text += f"\n- {name}: could not be checked."
        elif count == 0:
            text += f"\n- {name}: none match."
        else:
            text += f"\n- {name}: {count} match. To see them, use {parameters}."
    return text


@tracked_tool(
    tags={"read", "work-packages", "work-packages-read", "search_work_packages"}
)
async def search_work_packages(
    query: str,
    project_id: int | None = None,
    active_only: bool = True,
    offset: int = 0,
    page_size: int = 20,
    full_text: bool = False,
) -> str:
    """Search work packages by subject or ID.

    Args:
        query: Search text to match against work package subject or ID
        project_id: Optional project ID to limit search to a specific project
        active_only: If True, only search open work packages (default: True)
        offset: Start row, a multiple of page_size
        page_size: Number of results per page (default: 20, max: 100)
        full_text: If True, match subject, description, comments and custom fields,
            but not the ID (default: False)

    Returns:
        Formatted list of matching work packages

    Example:
        To search for tasks containing "login":
        {
            "query": "login"
        }

        To search by work package ID:
        {
            "query": "123"
        }
    """
    try:
        client = get_client()

        # Validate input
        if not query or not query.strip():
            return format_error("Search query cannot be empty")

        query = query.strip()
        filters = _search_filters(query, active_only, full_text)

        # Validate pagination parameters
        if err := validate_pagination(offset, page_size):
            return err

        result, closed = await with_closed_statuses(
            client,
            client.get_work_packages(
                project_id=project_id,
                filters=filters,
                offset=offset,
                page_size=page_size,
                list_fields_only=True,
            ),
            open_only=active_only,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", len(work_packages))

        # Format response with search context
        if not work_packages:
            if total:
                return (
                    f"🔍 {total} work package(s) match '{query}', "
                    f"but offset={offset} is after the last one."
                )
            return await _explain_empty_search(
                query, project_id, active_only, full_text
            )

        text = f"🔍 **Search Results for '{query}'**: Found {total} work package(s)\n\n"
        text += format_work_package_list(work_packages, closed)

        text += format_page_footer(offset, page_size, len(work_packages), total)

        return text

    except Exception as e:
        return format_error(f"Failed to search work packages: {e!s}")


async def _complete_create(
    client: OpenProjectClient,
    result: dict[str, Any],
    relations: list[NewRelation],
    not_stored: ValueNotStoredError | None,
) -> str:
    """Create the relations of a new work package and describe the result."""
    wp_id = result["id"]
    wp_subject = result.get("subject")

    added = await _add_relations(client, result, relations)
    if not_stored:
        failure = format_failure("create work package", not_stored)
        return f"{failure}\n\n{added.text}".rstrip()

    if added.is_complete:
        text = format_success(f"Work package #{wp_id} created successfully!\n\n")
    else:
        text = (
            f"⚠️ Work package #{wp_id} was created. Do not repeat "
            f"create_work_package; complete only the steps marked ❌.\n\n"
        )
    text += f"**Subject**: {wp_subject}\n"

    embedded = embedded_resources(result)
    if "type" in embedded:
        text += f"**Type**: {embedded['type'].get('name', 'Unknown')}\n"
    if "status" in embedded:
        text += f"**Status**: {embedded['status'].get('name', 'Unknown')}\n"
    if "priority" in embedded:
        text += f"**Priority**: {embedded['priority'].get('name', 'Unknown')}\n"
    if "assignee" in embedded:
        text += f"**Assignee**: {embedded['assignee'].get('name', 'Unassigned')}\n"

    if "parent" in embedded:
        parent = embedded["parent"]
        text += f"**Parent**: #{parent.get('id')} {parent.get('subject')}\n"

    if added.work_package.get("startDate"):
        text += f"**Start Date**: {added.work_package['startDate']}\n"
    if added.work_package.get("dueDate"):
        text += f"**Due Date**: {added.work_package['dueDate']}\n"

    return text + added.text


@tracked_tool(
    tags={"write", "work-packages", "work-packages-write", "create_work_package"}
)
async def create_work_package(input: CreateWorkPackageInput) -> str:
    """Create a new work package (task).

    Args:
        input: Work package data including project_id, subject, type_id, and optional fields

    Returns:
        Success message with created work package ID and details

    Example:
        To create a bug in project 5:
        {
            "project_id": 5,
            "subject": "Fix login issue",
            "type_id": 1,
            "description": "Users cannot login with valid credentials",
            "priority_id": 3,
            "assignee_id": 7,
            "due_date": "2025-01-15"
        }
    """
    try:
        client = get_client()

        # Build data dict for API
        data = {
            "project": input.project_id,
            "subject": input.subject,
            "type": input.type_id,
        }

        # Add optional fields
        if input.description is not None:
            data["description"] = input.description
        if input.status_id is not None:
            data["status_id"] = input.status_id
        if input.priority_id is not None:
            data["priority_id"] = input.priority_id
        if input.assignee_id is not None:
            data["assignee_id"] = input.assignee_id
        if input.version_id is not None:
            data["version_id"] = input.version_id
        if input.parent_id is not None:
            data["parent_id"] = input.parent_id

        # Add date fields (use camelCase for API)
        if input.start_date is not None:
            data["startDate"] = input.start_date
        if input.due_date is not None:
            data["dueDate"] = input.due_date

        # Custom fields (keyed by API name, e.g. customField12) pass through as-is.
        if input.custom_fields:
            data["custom_fields"] = input.custom_fields

        if input.relations:
            await client.require_relation_targets([r.to_id for r in input.relations])

        not_stored: ValueNotStoredError | None = None
        try:
            result = await client.create_work_package(data)
        except ValueNotStoredError as e:
            not_stored = e
            result = e.resource

        try:
            return await _complete_create(
                client, result, input.relations or [], not_stored
            )
        except Exception as e:
            return (
                f"⚠️ Work package #{result['id']} was created. Do not repeat "
                f"create_work_package. A later answer from OpenProject was not "
                f"readable ({type(e).__name__}: {e}). Check the work package and its "
                f"relations with get_work_package, then add only what is missing."
            )

    except Exception as e:
        text = format_failure("create work package", e)
        if input.relations:
            text += "\n\nNo relation was created."
        return text


def _comment_call(work_package_id: int, comment: str) -> str:
    arguments = {"work_package_id": work_package_id, "comment": comment}
    return f"call add_work_package_comment {json.dumps(arguments, ensure_ascii=False)}"


@tracked_tool(
    tags={"write", "work-packages", "work-packages-write", "update_work_package"}
)
async def update_work_package(input: UpdateWorkPackageInput) -> str:
    """Update an existing work package (task).

    Only the fields you provide are changed.

    Omit a field to keep its value. Pass null to clear it: this works for
    description, assignee_id, version_id, start_date, due_date and percentage_done.

    Args:
        input: Work package update data including work_package_id and fields to update

    Returns:
        Success message with updated work package details

    Example:
        To update work package #123 status and assignee:
        {
            "work_package_id": 123,
            "status_id": 5,
            "assignee_id": 7,
            "percentage_done": 50,
            "due_date": "2025-01-20"
        }
    """
    try:
        client = get_client()

        api_names = {"start_date": "startDate", "due_date": "dueDate"}
        provided = input.model_dump(
            exclude_unset=True,
            exclude={"work_package_id", "validate_status_transition", "comment"},
        )
        data: dict[str, Any] = {
            api_names.get(name, name): value
            for name, value in provided.items()
            if not (name == "custom_fields" and not value)
        }
        if "status_id" in data:
            data["validate_status_transition"] = input.validate_status_transition

        if not data:
            hint = ". For a comment alone, use add_work_package_comment"
            return format_error(
                f"No fields provided to update{hint if input.comment else ''}"
            )

        result = await client.update_work_package(input.work_package_id, data)
        wp_id = result.get("id")
        wp_subject = result.get("subject")

        details = f"**Subject**: {wp_subject}\n"
        embedded = embedded_resources(result)
        if "type" in embedded:
            details += f"**Type**: {embedded['type'].get('name', 'Unknown')}\n"
        if "status" in embedded:
            details += f"**Status**: {embedded['status'].get('name', 'Unknown')}\n"
        if "priority" in embedded:
            details += f"**Priority**: {embedded['priority'].get('name', 'Unknown')}\n"
        if "assignee" in embedded:
            details += (
                f"**Assignee**: {embedded['assignee'].get('name', 'Unassigned')}\n"
            )

        if result.get("startDate"):
            details += f"**Start Date**: {result['startDate']}\n"
        if result.get("dueDate"):
            details += f"**Due Date**: {result['dueDate']}\n"
        if result.get("percentageDone") is not None:
            details += f"**Progress**: {result['percentageDone']}%\n"

        comment_line = ""
        text = format_success(f"Work package #{wp_id} updated successfully!\n\n")
        if input.comment:
            try:
                activity = await client.add_work_package_comment(
                    input.work_package_id, input.comment
                )
                comment_line = f"**Comment**: added (activity #{activity.get('id')})\n"
            except ValueNotStoredError as e:
                comment_line = f"{format_failure('add comment', e)}\n"
            except Exception as e:
                text = (
                    f"⚠️ Work package #{wp_id} was updated. Do not repeat "
                    f"update_work_package; complete only the step marked ❌.\n\n"
                )
                comment_line = (
                    f"{format_failure('add comment', e)}\n"
                    "If it is missing, "
                    f"{_comment_call(input.work_package_id, input.comment)}"
                )
        return text + details + comment_line

    except Exception as e:
        text = format_failure("update work package", e)
        if input.comment:
            text += "\n\nThe comment was not added. "
            if isinstance(e, (ValueNotStoredError, UnconfirmedWriteError)):
                call = _comment_call(input.work_package_id, input.comment)
                text += f"If you do not repeat the update, {call}"
            else:
                text += "Repeat the update together with the comment."
        return text


@tracked_tool(
    tags={"write", "work-packages", "work-packages-write", "delete_work_package"}
)
async def delete_work_package(work_package_id: int) -> str:
    """Delete a work package (task).

    Args:
        work_package_id: ID of the work package to delete

    Returns:
        Success or error message
    """
    try:
        client = get_client()

        success = await client.delete_work_package(work_package_id)

        if success:
            return format_success(
                f"Work package #{work_package_id} deleted successfully"
            )
        else:
            return format_error(f"Failed to delete work package #{work_package_id}")

    except Exception as e:
        return format_failure("delete work package", e)


@tracked_tool(tags={"read", "types", "types-read", "list_types"})
async def list_types(project_id: int | None = None) -> str:
    """List available work package types (Bug, Task, Feature, etc.).

    Args:
        project_id: Optional project ID to filter types by project

    Returns:
        List of work package types with IDs
    """
    try:
        client = get_client()

        result = await client.get_types(project_id)
        types = result.get("_embedded", {}).get("elements", [])

        if not types:
            return "No work package types found."

        text = "✅ **Available Work Package Types:**\n\n"
        for type_item in types:
            text += f"- **{type_item.get('name', 'Unnamed')}** (ID: {type_item.get('id', 'N/A')})\n"
            if type_item.get("isDefault"):
                text += "  ✓ Default type\n"
            if type_item.get("isMilestone"):
                text += "  ✓ Milestone\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list work package types: {e!s}")


@tracked_tool(tags={"read", "statuses", "statuses-read", "list_statuses"})
async def list_statuses() -> str:
    """List available work package statuses (New, In Progress, Closed, etc.).

    Returns:
        List of work package statuses with IDs and properties
    """
    try:
        client = get_client()

        result = await client.get_statuses()
        statuses = result.get("_embedded", {}).get("elements", [])

        if not statuses:
            return "No statuses found."

        text = "✅ **Available Work Package Statuses:**\n\n"
        for status in statuses:
            text += f"- **{status.get('name', 'Unnamed')}** (ID: {status.get('id', 'N/A')})\n"
            text += f"  Position: {status.get('position', 'N/A')}\n"
            if status.get("isDefault"):
                text += "  ✓ Default status\n"
            if status.get("isClosed"):
                text += "  ✓ Closed status\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list work package statuses: {e!s}")


@tracked_tool(tags={"read", "priorities", "priorities-read", "list_priorities"})
async def list_priorities() -> str:
    """List available work package priorities (Low, Normal, High, Immediate).

    Returns:
        List of work package priorities with IDs
    """
    try:
        client = get_client()

        result = await client.get_priorities()
        priorities = result.get("_embedded", {}).get("elements", [])

        if not priorities:
            return "No priorities found."

        text = "✅ **Available Work Package Priorities:**\n\n"
        for priority in priorities:
            text += f"- **{priority.get('name', 'Unnamed')}** (ID: {priority.get('id', 'N/A')})\n"
            text += f"  Position: {priority.get('position', 'N/A')}\n"
            if priority.get("isDefault"):
                text += "  ✓ Default priority\n"
            if priority.get("isActive"):
                text += "  ✓ Active\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list work package priorities: {e!s}")


@tracked_tool(
    tags={
        "write",
        "work-packages",
        "work-packages-write",
        "assign_work_package",
    }
)
async def assign_work_package(work_package_id: int, assignee_id: int) -> str:
    """Assign a work package (task) to a user.

    This is a convenience tool that makes it easy to assign tasks to team members.
    It's equivalent to updating the work package's assignee field.

    Args:
        work_package_id: ID of the work package to assign
        assignee_id: ID of the user to assign the work package to

    Returns:
        Success message with updated work package details

    Example:
        To assign work package #123 to user #7:
        {
            "work_package_id": 123,
            "assignee_id": 7
        }
    """
    try:
        client = get_client()

        # Update work package with new assignee
        data = {"assignee_id": assignee_id}
        result = await client.update_work_package(work_package_id, data)

        # Format success response
        wp_id = result.get("id")
        wp_subject = result.get("subject")

        text = format_success(f"Work package #{wp_id} assigned successfully!\n\n")
        text += f"**Subject**: {wp_subject}\n"

        embedded = result.get("_embedded", {})
        if "assignee" in embedded:
            assignee_name = embedded["assignee"].get("name", "Unknown")
            text += f"**Assigned to**: {assignee_name}\n"

        if "type" in embedded:
            text += f"**Type**: {embedded['type'].get('name', 'Unknown')}\n"
        if "status" in embedded:
            text += f"**Status**: {embedded['status'].get('name', 'Unknown')}\n"
        if "priority" in embedded:
            text += f"**Priority**: {embedded['priority'].get('name', 'Unknown')}\n"

        if result.get("dueDate"):
            text += f"**Due Date**: {result['dueDate']}\n"

        return text

    except Exception as e:
        return format_failure("assign work package", e)


@tracked_tool(
    tags={
        "write",
        "work-packages",
        "work-packages-write",
        "unassign_work_package",
    }
)
async def unassign_work_package(work_package_id: int) -> str:
    """Unassign a work package (remove assignee from task).

    This removes the current assignee from a work package, making it unassigned.

    Args:
        work_package_id: ID of the work package to unassign

    Returns:
        Success message confirming the work package is now unassigned
    """
    try:
        client = get_client()

        result = await client.update_work_package(
            work_package_id, {"assignee_id": None}
        )

        wp_id = result.get("id")
        wp_subject = result.get("subject")

        text = format_success(f"Work package #{wp_id} unassigned successfully!\n\n")
        text += f"**Subject**: {wp_subject}\n"
        text += "**Assigned to**: Unassigned\n"

        embedded = result.get("_embedded", {})
        if "type" in embedded:
            text += f"**Type**: {embedded['type'].get('name', 'Unknown')}\n"
        if "status" in embedded:
            text += f"**Status**: {embedded['status'].get('name', 'Unknown')}\n"

        return text

    except Exception as e:
        return format_failure("unassign work package", e)


@tracked_tool(
    tags={"write", "activities", "activities-write", "add_work_package_comment"}
)
async def add_work_package_comment(
    work_package_id: int, comment: str, internal: bool = False
) -> str:
    """Add a comment/activity to a work package.

    Args:
        work_package_id: ID of the work package to comment on
        comment: Comment text (supports markdown formatting)
        internal: If True, comment is only visible to team members (default: False)

    Returns:
        The activity ID and visibility of the comment, without its text

    Example:
        To add a progress update:
        {
            "work_package_id": 123,
            "comment": "## Progress Update\\n\\n- Completed database migration\\n- Started API integration",
            "internal": false
        }
    """
    try:
        client = get_client()

        result = await client.add_work_package_comment(
            work_package_id=work_package_id, comment=comment, internal=internal
        )

        visibility = "internal" if result.get("internal") else "not internal"
        return format_success(
            f"Comment added to work package #{work_package_id}: "
            f"activity #{result.get('id')}, {visibility}, text stored as sent."
        )

    except Exception as e:
        return format_failure("add comment", e)


@tracked_tool(
    tags={"read", "activities", "activities-read", "list_work_package_activities"}
)
async def list_work_package_activities(work_package_id: int) -> str:
    """List all activities (comments, changes) for a work package.

    This shows the activity history including comments, status changes, and field updates.
    Useful for reviewing task history and communication.

    Args:
        work_package_id: ID of the work package

    Returns:
        Formatted list of activities with details
    """
    try:
        client = get_client()

        result = await client.get_work_package_activities(work_package_id)
        activities = result.get("_embedded", {}).get("elements", [])

        if not activities:
            return f"No activities found for work package #{work_package_id}."

        text = format_success(
            f"Work Package #{work_package_id} Activities ({len(activities)}):\n\n"
        )
        user_names = await resolve_user_names(client, activities)

        for activity in activities:
            activity_id = activity.get("id", "N/A")
            activity_type = activity.get("_type", "Activity")
            created_at = activity.get("createdAt", "Unknown")

            text += f"**Activity #{activity_id}** - {activity_type}\n"
            text += f"  By: {activity_author(activity, user_names)}\n"
            text += f"  Date: {created_at}\n"

            # Show comment if available
            comment_data = activity.get("comment", {})
            if comment_data:
                comment_raw = comment_data.get("raw", "")
                if comment_raw:
                    # Truncate long comments
                    comment_preview = comment_raw[:150]
                    if len(comment_raw) > 150:
                        comment_preview += "..."
                    text += f"  Comment: {comment_preview}\n"

            # Show if internal
            if activity.get("internal"):
                text += "  🔒 Internal comment\n"

            # Show details of changes (if available)
            changes = change_texts(activity)
            if changes:
                text += "  Changes:\n"
                for change in changes[:3]:
                    text += f"    - {change}\n"
                if len(changes) > 3:
                    text += (
                        f"    - {len(changes) - 3} more:"
                        f" `get_activity` with ID {activity_id}\n"
                    )

            text += "\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list activities: {e!s}")


async def _optional(
    request: Callable[..., Awaitable[dict[str, Any]]], *args: Any
) -> dict[str, Any] | Exception:
    """Return the answer to ``request(*args)``, or the error if it fails."""
    try:
        return await request(*args)
    except Exception as e:
        logger.info("Part of a work package is not available: %s", e)
        return e


async def _read_schema(client: Any, wp: dict[str, Any]) -> dict[str, Any]:
    """Read the schema of a work package, which names its custom fields."""
    path = wp["_links"]["schema"]["href"].partition("/api/v3")[2]
    schema: dict[str, Any] = await client.get(path)
    return schema


@tracked_tool(tags={"read", "work-packages", "work-packages-read", "get_work_package"})
async def get_work_package(work_package_id: int, all_comments: bool = False) -> str:
    """Get full details of a single work package by ID.

    Returns all fields the AI needs to understand and act on a work package:
    header fields, description, custom fields (with human-readable labels and
    API keys for updates), relations, and comment history. All sections are
    always present — empty state is explicit so you know the data was fetched.

    Args:
        work_package_id: ID of the work package to retrieve
        all_comments: Show every comment in full. By default a long history
            has older comments as one line each, except those labelled [DECISION]
            or [NAME:DECISION]. A line can hide a decision without the label: read
            all, or one with get_activity, before you act on a decision or change
            the plan.

    Returns:
        Full detail formatted as markdown
    """
    try:
        client = get_client()

        async with started(
            _optional(client.get_work_package_activities, work_package_id)
        ) as read_activities:
            wp = await client.get_work_package(work_package_id)
            schema, activities = await asyncio.gather(
                _optional(_read_schema, client, wp), read_activities()
            )

        relations: list[dict[str, Any]] | None = None
        relations_note = ""
        relations_result = wp.get("_embedded", {}).get("relations")
        if relations_result is not None:
            relations_note = format_incomplete(relations_result)
            relations = sorted(
                relations_result.get("_embedded", {}).get("elements", []),
                key=lambda relation: relation["id"],
                reverse=True,
            )

        comments: list[dict[str, Any]] = []
        if isinstance(activities, dict):
            activities = activities.get("_embedded", {}).get("elements", [])
            comments = [a for a in activities if comment_text(a)]
        user_names = await resolve_user_names(client, comments, known_from=wp)

        return format_work_package_detail(
            wp,
            schema,
            relations,
            activities,
            user_names,
            relations_note,
            all_comments,
        )

    except Exception as e:
        return format_error(f"Failed to get work package #{work_package_id}: {e!s}")


# ============================================================================
# ADVANCED FILTERS - New high-priority tools for better task discovery
# ============================================================================


_DUE_FIRST = json.dumps([["dueDate", "asc"], ["id", "asc"]])
_NEWEST_FIRST = json.dumps([["createdAt", "desc"], ["id", "asc"]])
_MOST_DONE_FIRST = json.dumps([["percentageDone", "desc"], ["id", "asc"]])


def _due_before_today(current_day: date) -> dict[str, Any]:
    yesterday = current_day - timedelta(days=1)
    return {"dueDate": {"operator": "<>d", "values": ["", yesterday.isoformat()]}}


def _priorities_above_default(priorities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    default = next((p for p in priorities if p.get("isDefault")), None)
    if default is None:
        return []
    return [
        p
        for p in priorities
        if p.get("isActive") and p["position"] > default["position"]
    ]


@tracked_tool(
    tags={"read", "work-packages", "work-packages-read", "list_overdue_work_packages"}
)
async def list_overdue_work_packages(
    project_id: int | None = None,
    assignee_id: int | None = None,
    priority_ids: IdList = None,
    type_ids: IdList = None,
    page_size: int = 50,
) -> str:
    """List all open work packages that were due before today.

    Args:
        project_id: Optional project ID to filter by
        assignee_id: Optional user ID to filter by assignee
        priority_ids: Priority IDs: [1, 2] or "1,2"
        type_ids: Type IDs: [1, 2] or "1,2"
        page_size: Number of results to return (default: 50, max: 100)

    Returns:
        Formatted list of overdue work packages sorted by most overdue first

    Example:
        Find all high-priority overdue tasks assigned to user #5:
        {
            "assignee_id": 5,
            "priority_ids": [3]
        }
    """
    try:
        client = get_client()
        current_day = dates.today()

        # Build filters list
        filters_list: list[dict[str, Any]] = [
            # Status must be open (not closed)
            {"status": {"operator": "o", "values": []}},
            _due_before_today(current_day),
        ]

        # Add optional filters
        if assignee_id:
            filters_list.append(
                {"assignee": {"operator": "=", "values": [str(assignee_id)]}}
            )

        filters_list.extend(id_filter("priority", "priority_ids", priority_ids))

        filters_list.extend(id_filter("type", "type_ids", type_ids))

        filters = json.dumps(filters_list)

        # Validate page_size
        if page_size < 1 or page_size > 100:
            return format_error("page_size must be between 1 and 100")

        result = await client.get_work_packages(
            project_id=project_id,
            filters=filters,
            page_size=page_size,
            list_fields_only=True,
            sort_by=_DUE_FIRST,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", 0)

        if not work_packages:
            return "✅ No overdue work packages found!"

        # Calculate days overdue for each task
        for wp in work_packages:
            due_date_str = due_date_of(wp)
            if due_date_str:
                try:
                    due_date = datetime.strptime(due_date_str, "%Y-%m-%d").date()
                    days_overdue = (current_day - due_date).days
                    wp["_days_overdue"] = days_overdue
                except Exception:
                    wp["_days_overdue"] = 0
            else:
                wp["_days_overdue"] = 0

        # Format response
        text = f"⚠️ **Overdue Work Packages**: {total} task(s) past due date\n\n"
        text += format_work_package_list(
            work_packages, frozenset(), show_days_overdue=True
        )
        text += format_incomplete(result)

        return text

    except Exception as e:
        return format_error(f"Failed to list overdue work packages: {e!s}")


@tracked_tool(
    tags={"read", "work-packages", "work-packages-read", "list_work_packages_due_soon"}
)
async def list_work_packages_due_soon(
    days: int = 7,
    project_id: int | None = None,
    assignee_id: int | None = None,
    priority_ids: IdList = None,
    page_size: int = 50,
) -> str:
    """List open work packages due from today through the next N days.

    Args:
        days: Number of days to look ahead (default: 7, range: 1-365)
        project_id: Optional project ID to filter by
        assignee_id: Optional user ID to filter by assignee
        priority_ids: Priority IDs: [1, 2] or "1,2"
        page_size: Number of results to return (default: 50, max: 100)

    Returns:
        Formatted list of work packages due soon, sorted by soonest first

    Example:
        Show my tasks due in the next 3 days:
        {
            "days": 3,
            "assignee_id": 5
        }
    """
    try:
        client = get_client()

        # Validate days parameter
        if days < 1:
            return format_error("days must be at least 1")
        if days > 365:
            return format_error("days cannot exceed 365")

        # Calculate date range
        current_day = dates.today()
        target_date = current_day + timedelta(days=days)

        # Build filters
        filters_list: list[dict[str, Any]] = [
            # Status must be open
            {"status": {"operator": "o", "values": []}},
            # Due date between today and target_date
            {
                "dueDate": {
                    "operator": "<>d",
                    "values": [current_day.isoformat(), target_date.isoformat()],
                }
            },
        ]

        # Add optional filters
        if assignee_id:
            filters_list.append(
                {"assignee": {"operator": "=", "values": [str(assignee_id)]}}
            )

        filters_list.extend(id_filter("priority", "priority_ids", priority_ids))

        filters = json.dumps(filters_list)

        # Validate page_size
        if page_size < 1 or page_size > 100:
            return format_error("page_size must be between 1 and 100")

        result = await client.get_work_packages(
            project_id=project_id,
            filters=filters,
            page_size=page_size,
            list_fields_only=True,
            sort_by=_DUE_FIRST,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", 0)

        if not work_packages:
            return f"✅ No work packages due in the next {days} day(s)!"

        # Calculate days until due
        for wp in work_packages:
            due_date_str = due_date_of(wp)
            if due_date_str:
                try:
                    due_date = datetime.strptime(due_date_str, "%Y-%m-%d").date()
                    days_until = (due_date - current_day).days
                    wp["_days_until"] = days_until
                except Exception:
                    wp["_days_until"] = 999
            else:
                wp["_days_until"] = 999

        # Format response
        text = f"⏰ **Work Packages Due Soon**: {total} task(s) due in next {days} day(s)\n\n"
        text += format_work_package_list(
            work_packages, frozenset(), show_days_until=True
        )
        text += format_incomplete(result)

        return text

    except Exception as e:
        return format_error(f"Failed to list work packages due soon: {e!s}")


@tracked_tool(
    tags={
        "read",
        "work-packages",
        "work-packages-read",
        "list_unassigned_work_packages",
    }
)
async def list_unassigned_work_packages(
    project_id: int | None = None,
    priority_ids: IdList = None,
    type_ids: IdList = None,
    active_only: bool = True,
    page_size: int = 50,
) -> str:
    """List work packages that have no assignee.

    Args:
        project_id: Optional project ID to filter by
        priority_ids: Priority IDs: [1, 2] or "1,2"
        type_ids: Type IDs: [1, 2] or "1,2"
        active_only: If True, only show open work packages (default: True)
        page_size: Number of results to return (default: 50, max: 100)

    Returns:
        Formatted list of unassigned work packages

    Example:
        Find all unassigned high-priority bugs in project #5:
        {
            "project_id": 5,
            "priority_ids": [3],
            "type_ids": [1]
        }
    """
    try:
        client = get_client()

        # Build filters list
        filters_list: list[dict[str, Any]] = [
            # Assignee must be empty (unassigned)
            {"assignee": {"operator": "!*", "values": []}}
        ]

        # Add status filter
        if active_only:
            filters_list.append({"status": {"operator": "o", "values": []}})
        else:
            filters_list.append({"status": {"operator": "*", "values": []}})

        # Add optional filters
        filters_list.extend(id_filter("priority", "priority_ids", priority_ids))

        filters_list.extend(id_filter("type", "type_ids", type_ids))

        filters = json.dumps(filters_list)

        # Validate page_size
        if page_size < 1 or page_size > 100:
            return format_error("page_size must be between 1 and 100")

        result, closed = await with_closed_statuses(
            client,
            client.get_work_packages(
                project_id=project_id,
                filters=filters,
                page_size=page_size,
                list_fields_only=True,
            ),
            open_only=active_only,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", 0)

        if not work_packages:
            return "✅ No unassigned work packages found!"

        # Format response
        text = f"👤 **Unassigned Work Packages**: {total} task(s) without assignee\n\n"
        text += format_work_package_list(work_packages, closed)

        if total > page_size:
            text += (
                f"\n📄 Showing first {page_size} of {total} total unassigned tasks\n"
            )

        return text

    except Exception as e:
        return format_error(f"Failed to list unassigned work packages: {e!s}")


@tracked_tool(
    tags={
        "read",
        "work-packages",
        "work-packages-read",
        "list_work_packages_created_recently",
    }
)
async def list_work_packages_created_recently(
    days: int = 7,
    project_id: int | None = None,
    assignee_id: int | None = None,
    type_ids: IdList = None,
    active_only: bool = True,
    page_size: int = 50,
) -> str:
    """List work packages created in the last N 24-hour periods.

    Args:
        days: Number of 24-hour periods to look back (default: 7, range: 1-365)
        project_id: Optional project ID to filter by
        assignee_id: Optional user ID to filter by assignee
        type_ids: Type IDs: [1, 2] or "1,2"
        active_only: If True, only show open work packages (default: True)
        page_size: Number of results to return (default: 50, max: 100)

    Returns:
        Formatted list of recently created work packages, sorted by newest first

    Example:
        Show all bugs created in the last 3 days:
        {
            "days": 3,
            "type_ids": [1]
        }
    """
    try:
        client = get_client()

        # Validate days parameter
        if days < 1:
            return format_error("days must be at least 1")
        if days > 365:
            return format_error("days cannot exceed 365")

        since = (dates.now() - timedelta(days=days)).astimezone(UTC)
        filters_list: list[dict[str, Any]] = [
            {
                "createdAt": {
                    "operator": "<>d",
                    "values": [since.strftime("%Y-%m-%dT%H:%M:%SZ"), ""],
                }
            }
        ]

        # Add status filter
        if active_only:
            filters_list.append({"status": {"operator": "o", "values": []}})
        else:
            filters_list.append({"status": {"operator": "*", "values": []}})

        # Add optional filters
        if assignee_id:
            filters_list.append(
                {"assignee": {"operator": "=", "values": [str(assignee_id)]}}
            )

        filters_list.extend(id_filter("type", "type_ids", type_ids))

        filters = json.dumps(filters_list)

        # Validate page_size
        if page_size < 1 or page_size > 100:
            return format_error("page_size must be between 1 and 100")

        result, closed = await with_closed_statuses(
            client,
            client.get_work_packages(
                project_id=project_id,
                filters=filters,
                page_size=page_size,
                list_fields_only=True,
                sort_by=_NEWEST_FIRST,
            ),
            open_only=active_only,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", 0)

        if not work_packages:
            return f"✅ No work packages created in the last {days} day(s)!"

        # Format response
        text = f"🆕 **Recently Created Work Packages**: {total} task(s) created in last {days} day(s)\n\n"
        text += format_work_package_list(work_packages, closed)

        if total > page_size:
            text += f"\n📄 Showing first {page_size} of {total} total\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list recently created work packages: {e!s}")


@tracked_tool(
    tags={
        "read",
        "work-packages",
        "work-packages-read",
        "list_high_priority_work_packages",
    }
)
async def list_high_priority_work_packages(
    project_id: int | None = None,
    assignee_id: int | None = None,
    type_ids: IdList = None,
    active_only: bool = True,
    page_size: int = 50,
) -> str:
    """List work packages with a priority above the default one.

    Args:
        project_id: Optional project ID to filter by
        assignee_id: Optional user ID to filter by assignee
        type_ids: Type IDs: [1, 2] or "1,2"
        active_only: If True, only show open work packages (default: True)
        page_size: Number of results to return (default: 50, max: 100)

    Returns:
        Formatted list of high priority work packages

    Example:
        Show all high-priority bugs in project #5:
        {
            "project_id": 5,
            "type_ids": [1]
        }
    """
    try:
        client = get_client()

        filters_list = id_filter("type", "type_ids", type_ids)

        # Add status filter
        if active_only:
            filters_list.append({"status": {"operator": "o", "values": []}})
        else:
            filters_list.append({"status": {"operator": "*", "values": []}})

        # Add optional filters
        if assignee_id:
            filters_list.append(
                {"assignee": {"operator": "=", "values": [str(assignee_id)]}}
            )

        # Validate page_size
        if page_size < 1 or page_size > 100:
            return format_error("page_size must be between 1 and 100")

        priorities = await client.get_priorities()
        high = _priorities_above_default(priorities["_embedded"]["elements"])
        if not high:
            return format_error(
                "No active priority ranks above the default one. Use "
                "list_work_packages with priority_ids (see list_priorities)."
            )
        high_ids = [p["id"] for p in high]
        filters_list.extend(id_filter("priority", "priority_ids", high_ids))

        filters = json.dumps(filters_list)

        result, closed = await with_closed_statuses(
            client,
            client.get_work_packages(
                project_id=project_id,
                filters=filters,
                page_size=page_size,
                list_fields_only=True,
            ),
            open_only=active_only,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", 0)

        if not work_packages:
            return "✅ No high priority work packages found!"

        # Format response
        text = f"🔴 **High Priority Work Packages**: {total} task(s)\n\n"
        names = ", ".join(f"{p['name']} (ID {p['id']})" for p in high)
        text += f"**Priorities**: {names}\n\n"
        text += format_work_package_list(work_packages, closed)

        if total > page_size:
            text += f"\n📄 Showing first {page_size} of {total} total\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list high priority work packages: {e!s}")


@tracked_tool(
    tags={
        "read",
        "work-packages",
        "work-packages-read",
        "list_work_packages_nearly_complete",
    }
)
async def list_work_packages_nearly_complete(
    project_id: int | None = None,
    assignee_id: int | None = None,
    min_percentage: int = 80,
    active_only: bool = True,
    page_size: int = 50,
) -> str:
    """List work packages that are nearly complete (high percentage done).

    This helps identify tasks that are almost finished and may need a final push.
    Useful for sprint reviews and workload tracking.

    Args:
        project_id: Optional project ID to filter by
        assignee_id: Optional user ID to filter by assignee
        min_percentage: Minimum completion percentage (default: 80, range: 1-99)
        active_only: If True, only show open work packages (default: True)
        page_size: Number of results to return (default: 50, max: 100)

    Returns:
        Formatted list of nearly complete work packages

    Example:
        Show tasks >90% complete in project #5:
        {
            "project_id": 5,
            "min_percentage": 90
        }
    """
    try:
        client = get_client()

        # Validate min_percentage
        if min_percentage < 1 or min_percentage > 99:
            return format_error("min_percentage must be between 1 and 99")

        # Build filters
        filters_list: list[dict[str, Any]] = [
            # Percentage done >= min_percentage
            {"percentageDone": {"operator": ">=", "values": [str(min_percentage)]}}
        ]

        # Add status filter
        if active_only:
            filters_list.append({"status": {"operator": "o", "values": []}})
        else:
            filters_list.append({"status": {"operator": "*", "values": []}})

        # Add optional filters
        if assignee_id:
            filters_list.append(
                {"assignee": {"operator": "=", "values": [str(assignee_id)]}}
            )

        filters = json.dumps(filters_list)

        # Validate page_size
        if page_size < 1 or page_size > 100:
            return format_error("page_size must be between 1 and 100")

        result, closed = await with_closed_statuses(
            client,
            client.get_work_packages(
                project_id=project_id,
                filters=filters,
                page_size=page_size,
                sort_by=_MOST_DONE_FIRST,
            ),
            open_only=active_only,
        )

        work_packages = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", 0)

        if not work_packages:
            return f"✅ No work packages with ≥{min_percentage}% completion found!"

        # Format response
        text = f"📊 **Nearly Complete Work Packages**: {total} task(s) ≥{min_percentage}% done\n\n"
        text += format_work_package_list(work_packages, closed)

        # Add completion percentages in summary
        if work_packages:
            text += "\n**Completion Summary**:\n"
            for wp in work_packages[:10]:  # Show first 10
                percentage = wp.get("percentageDone", 0)
                subject = wp.get("subject", "Unknown")[:50]
                text += f"  - #{wp.get('id')}: {percentage}% - {subject}\n"
            if len(work_packages) > 10:
                text += f"  ... and {len(work_packages) - 10} more\n"

        if total > page_size:
            text += f"\n📄 Showing first {page_size} of {total} total\n"

        return text

    except Exception as e:
        return format_error(f"Failed to list nearly complete work packages: {e!s}")
