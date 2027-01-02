"""Project management tools."""

import json
from typing import Any, ClassVar, Literal

from pydantic import Field

from src.server import get_client
from src.tool_registry import tracked_tool
from src.tools.tool_input import ClearableInput, ToolInput
from src.utils.background_delete import report_background_delete
from src.utils.concurrency import started
from src.utils.formatting import (
    format_error,
    format_failure,
    format_incomplete,
    format_notes,
    format_page_footer,
    format_project_list,
    format_project_status,
    format_success,
    validate_pagination,
)

ProjectStatus = Literal[
    "on_track", "at_risk", "off_track", "not_started", "finished", "discontinued"
]

_IDENTIFIER_PATTERN = r"^[A-Za-z0-9_-]+$"


@tracked_tool(tags={"read", "projects", "projects-read", "list_projects"})
async def list_projects(
    active_only: bool = True,
    show_hierarchy: bool = False,
    offset: int = 0,
    page_size: int = 20,
) -> str:
    """List all OpenProject projects.

    Args:
        active_only: If True, only show active projects (default: True)
        show_hierarchy: If True, display projects in hierarchical structure (default: False)
        offset: Start row, a multiple of page_size
        page_size: Rows, max 100

    Returns:
        Formatted list of projects with their status and basic information
    """
    try:
        if err := validate_pagination(offset, page_size):
            return err

        client = get_client()

        # Build filters
        filters = None
        if active_only:
            filters = json.dumps([{"active": {"operator": "=", "values": ["t"]}}])

        result = await client.get_projects(filters, offset=offset, page_size=page_size)
        projects = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", len(projects))
        footer = format_page_footer(offset, page_size, len(projects), total)

        if not show_hierarchy:
            return format_project_list(projects) + footer

        # Format with hierarchy
        return _format_project_hierarchy(projects) + footer

    except Exception as e:
        return format_error(f"Failed to list projects: {e!s}")


def _format_project_hierarchy(projects: list) -> str:
    """Format projects in hierarchical structure.

    Args:
        projects: List of project dictionaries

    Returns:
        Formatted hierarchical string
    """
    if not projects:
        return "No projects found."

    # Build parent-child mapping
    parent_map: dict[int, list[Any]] = {}
    root_projects = []
    orphaned = []
    listed_ids = {project.get("id") for project in projects}

    for project in projects:
        parent_link = project.get("_links", {}).get("parent", {})
        if parent_link and parent_link.get("href"):
            # Extract parent ID from href (/api/v3/projects/{id})
            parent_id = int(parent_link["href"].split("/")[-1])
            if parent_id not in listed_ids:
                orphaned.append(project)
                continue
            if parent_id not in parent_map:
                parent_map[parent_id] = []
            parent_map[parent_id].append(project)
        else:
            root_projects.append(project)

    # Recursive function to format project tree
    def format_tree(project, indent=0):
        prefix = "  " * indent
        text = f"{prefix}- **{project.get('name', 'Unnamed')}** (ID: {project.get('id')})\n"
        text += f"{prefix}  Active: {'Yes' if project.get('active') else 'No'}\n"
        text += f"{prefix}  Status: {format_project_status(project)}\n"

        # Add children
        children = parent_map.get(project.get("id"), [])
        for child in children:
            text += format_tree(child, indent + 1)

        return text

    # Format output
    text = f"✅ Found {len(projects)} project(s) in hierarchical view:\n\n"
    for root in root_projects:
        text += format_tree(root)

    if orphaned:
        text += "\n**Subprojects (parent not shown)**:\n"
        for project in orphaned:
            text += format_tree(project)

    return text


@tracked_tool(tags={"read", "projects", "projects-read", "get_project"})
async def get_project(project_id: int) -> str:
    """Get detailed information about a specific project.

    Args:
        project_id: The project ID

    Returns:
        Detailed project information including description and settings
    """
    try:
        client = get_client()
        project = await client.get_project(project_id)

        text = f"✅ Project #{project.get('id')}\n\n"
        text += f"**Name**: {project.get('name', 'Unknown')}\n"
        text += f"**Identifier**: {project.get('identifier', 'N/A')}\n"
        text += f"**Active**: {'Yes' if project.get('active') else 'No'}\n"
        text += f"**Status**: {format_project_status(project)}\n"
        explanation = (project.get("statusExplanation") or {}).get("raw")
        if explanation:
            text += f"**Status explanation**: {explanation}\n"
        text += f"**Public**: {'Yes' if project.get('public') else 'No'}\n"

        if project.get("description"):
            desc = project["description"]
            if isinstance(desc, dict):
                desc_text = desc.get("raw", "")
            else:
                desc_text = str(desc)
            if desc_text:
                text += f"\n**Description**:\n{desc_text}\n"

        if project.get("createdAt"):
            text += f"\n**Created**: {project['createdAt']}\n"
        if project.get("updatedAt"):
            text += f"**Updated**: {project['updatedAt']}\n"

        return text

    except Exception as e:
        return format_error(f"Failed to get project: {e!s}")


class CreateProjectInput(ToolInput):
    """Input model for creating projects."""

    name: str = Field(..., description="Project name", min_length=1, max_length=255)
    identifier: str = Field(
        ...,
        description="Project identifier (lowercase, no spaces)",
        min_length=1,
        max_length=100,
        pattern=_IDENTIFIER_PATTERN,
    )
    description: str | None = Field(None, description="Project description")
    public: bool | None = Field(None, description="Whether project is public")
    status: ProjectStatus | None = Field(None, description="Project status")
    status_explanation: str | None = Field(None, description="Reason for the status")
    parent_id: int | None = Field(
        None, description="Parent project ID for sub-projects", gt=0
    )


class AddSubprojectInput(ToolInput):
    """Input model for adding subprojects."""

    parent_id: int = Field(..., description="Parent project ID", gt=0)
    name: str = Field(..., description="Subproject name", min_length=1, max_length=255)
    identifier: str = Field(
        ...,
        description="Subproject identifier (lowercase, no spaces)",
        min_length=1,
        max_length=100,
        pattern=_IDENTIFIER_PATTERN,
    )
    description: str | None = Field(None, description="Subproject description")
    public: bool | None = Field(None, description="Whether subproject is public")


class UpdateProjectInput(ClearableInput):
    """Input model for updating projects."""

    _NOT_CLEARABLE: ClassVar[tuple[str, ...]] = ("name", "identifier", "public")

    project_id: int = Field(..., description="Project ID to update", gt=0)
    name: str | None = Field(
        None, description="New project name", min_length=1, max_length=255
    )
    identifier: str | None = Field(
        None,
        description="New project identifier",
        min_length=1,
        max_length=100,
        pattern=_IDENTIFIER_PATTERN,
    )
    description: str | None = Field(
        None, description="New project description; null clears it"
    )
    public: bool | None = Field(None, description="Whether project is public")
    status: ProjectStatus | None = Field(
        None, description="New project status; null clears it"
    )
    status_explanation: str | None = Field(
        None, description="Reason for the status; null clears it"
    )
    parent_id: int | None = Field(
        None, description="New parent project ID; null makes it top-level", gt=0
    )


@tracked_tool(tags={"write", "projects", "projects-write", "admin", "create_project"})
async def create_project(input: CreateProjectInput) -> str:
    """Create a new project.

    Args:
        input: Project data including name, identifier, and optional fields

    Returns:
        Success message with created project details

    Example:
        {
            "name": "New Project",
            "identifier": "new-project",
            "description": "This is a new project",
            "public": false
        }
    """
    try:
        client = get_client()

        data: dict[str, Any] = {
            "name": input.name,
            "identifier": input.identifier,
        }

        if input.description is not None:
            data["description"] = input.description
        if input.public is not None:
            data["public"] = input.public
        if input.status is not None:
            data["status"] = input.status
        if input.status_explanation is not None:
            data["status_explanation"] = input.status_explanation
        if input.parent_id is not None:
            data["parent_id"] = input.parent_id

        result = await client.create_project(data)

        text = format_success("Project created successfully!\n\n")
        text += f"**Name**: {result.get('name', 'N/A')}\n"
        text += f"**ID**: #{result.get('id', 'N/A')}\n"
        text += f"**Identifier**: {result.get('identifier', 'N/A')}\n"
        text += f"**Public**: {'Yes' if result.get('public') else 'No'}\n"
        text += f"**Status**: {format_project_status(result)}\n"

        return text + format_notes(result)

    except Exception as e:
        return format_failure("create project", e)


@tracked_tool(tags={"write", "projects", "projects-write", "admin", "add_subproject"})
async def add_subproject(input: AddSubprojectInput) -> str:
    """Add a subproject to an existing project.

    This is a convenient wrapper around create_project that makes it easier to create
    subprojects with proper parent-child relationships.

    Args:
        input: Subproject data including parent_id, name, identifier, and optional fields

    Returns:
        Success message with created subproject and parent project details

    Example:
        {
            "parent_id": 1,
            "name": "Frontend Development",
            "identifier": "frontend-dev",
            "description": "Frontend subproject",
            "public": false
        }
    """
    try:
        client = get_client()

        # Validate parent project exists and is active
        try:
            parent_project = await client.get_project(input.parent_id)
            if not parent_project.get("active", False):
                return format_error(f"Parent project #{input.parent_id} is not active")
        except Exception as e:
            return format_error(
                f"Parent project #{input.parent_id} not found or inaccessible: {e!s}"
            )

        # Create subproject with parent_id
        data = {
            "name": input.name,
            "identifier": input.identifier,
            "parent_id": input.parent_id,
        }

        if input.description is not None:
            data["description"] = input.description
        if input.public is not None:
            data["public"] = input.public

        result = await client.create_project(data)

        # Format output with both subproject and parent info
        text = format_success("Subproject created successfully!\n\n")
        text += f"**Subproject Name**: {result.get('name', 'N/A')}\n"
        text += f"**Subproject ID**: #{result.get('id', 'N/A')}\n"
        text += f"**Identifier**: {result.get('identifier', 'N/A')}\n"
        text += f"**Public**: {'Yes' if result.get('public') else 'No'}\n"
        text += f"\n**Parent Project**: {parent_project.get('name', 'N/A')} (ID: #{input.parent_id})\n"

        return text + format_notes(result)

    except Exception as e:
        return format_failure("create subproject", e)


@tracked_tool(tags={"read", "projects", "projects-read", "get_subprojects"})
async def get_subprojects(parent_id: int) -> str:
    """Get direct subprojects of a parent project.

    Args:
        parent_id: The parent project ID

    Returns:
        Formatted list of direct child projects (subprojects)

    Example:
        parent_id: 1
    """
    try:
        client = get_client()

        async with started(client.get_subprojects(parent_id)) as read_children:
            try:
                parent_project = await client.get_project(parent_id)
            except Exception as e:
                return format_error(f"Parent project #{parent_id} not found: {e!s}")
            result = await read_children()
        subprojects = result.get("_embedded", {}).get("elements", [])

        if not subprojects:
            text = format_success(
                f"No subprojects found for project: {parent_project.get('name', 'Unknown')} (ID: #{parent_id})"
            )
            return text

        text = format_success(
            f"Subprojects of: {parent_project.get('name', 'Unknown')} (ID: #{parent_id})\n\n"
        )
        text += f"Found {len(subprojects)} subproject(s):\n\n"

        for idx, proj in enumerate(subprojects, 1):
            text += f"{idx}. **{proj.get('name', 'Unknown')}**\n"
            text += f"   - ID: #{proj.get('id', 'N/A')}\n"
            text += f"   - Identifier: {proj.get('identifier', 'N/A')}\n"
            text += f"   - Active: {'Yes' if proj.get('active') else 'No'}\n"
            text += f"   - Status: {format_project_status(proj)}\n"
            text += f"   - Public: {'Yes' if proj.get('public') else 'No'}\n"
            text += "\n"
        text += format_incomplete(result)

        return text

    except Exception as e:
        return format_error(f"Failed to get subprojects: {e!s}")


@tracked_tool(tags={"write", "projects", "projects-write", "update_project"})
async def update_project(input: UpdateProjectInput) -> str:
    """Update an existing project.

    Args:
        input: Project update data including project_id and fields to update

    Returns:
        Success message with updated project details
    """
    try:
        client = get_client()

        update_data = input.model_dump(exclude_unset=True, exclude={"project_id"})

        if not update_data:
            return format_error("No fields provided to update")

        result = await client.update_project(input.project_id, update_data)

        text = format_success(f"Project #{input.project_id} updated successfully!\n\n")
        text += f"**Name**: {result.get('name', 'N/A')}\n"
        text += f"**Identifier**: {result.get('identifier', 'N/A')}\n"
        text += f"**Public**: {'Yes' if result.get('public') else 'No'}\n"
        text += f"**Status**: {format_project_status(result)}\n"

        return text + format_notes(result)

    except Exception as e:
        return format_failure("update project", e)


@tracked_tool(tags={"write", "projects", "projects-write", "admin", "delete_project"})
async def delete_project(project_id: int) -> str:
    """Delete a project. OpenProject does this in the background.

    Args:
        project_id: ID of the project to delete

    Returns:
        If the project is deleted, or how to check it later
    """
    try:
        client = get_client()
        await client.delete_project(project_id)
        return await report_background_delete(
            f"Project #{project_id}",
            lambda: client.get_project(project_id),
            check=f"get_project(project_id={project_id})",
            repeat=f"delete_project(project_id={project_id})",
        )

    except Exception as e:
        return format_failure("delete project", e)
