"""File storage and file link tools.

File storages (OneDrive, Nextcloud) must be configured in Administration →
File storages before file links can be used. These tools surface what's
configured and allow linking/unlinking files on work packages.
"""

from pydantic import Field

from src.server import get_client
from src.tool_registry import tracked_tool
from src.tools.tool_input import ToolInput
from src.utils.formatting import (
    format_error,
    format_failure,
    format_incomplete,
    format_notes,
    format_success,
)


class FileToLink(ToolInput):
    originId: str = Field(..., description="ID of the file in the storage")
    name: str = Field(..., description="Name of the file in the storage")
    mimeType: str | None = Field(
        None,
        description="MIME type; for a folder 'application/x-op-directory'",
    )
    createdAt: str | None = Field(
        None, description="ISO 8601 time, for example 2027-02-01T09:00:00Z"
    )
    lastModifiedAt: str | None = Field(
        None, description="ISO 8601 time, for example 2027-02-01T09:00:00Z"
    )


class CreateFileLinksInput(ToolInput):
    work_package_id: int = Field(
        ..., description="Work package ID to attach files to", gt=0
    )
    storage_id: int = Field(..., description="Storage ID (from list_storages)", gt=0)
    files: list[FileToLink] = Field(
        ...,
        description="Files of the storage to link",
        min_length=1,
        max_length=20,
    )


@tracked_tool(tags={"read", "storages", "storages-read", "list_storages"})
async def list_storages() -> str:
    """List configured file storages (OneDrive, Nextcloud, etc.).

    Use this to discover storage IDs before creating file links or browsing files.
    Storages are configured by admins in Administration → File storages.

    Returns:
        List of storages with their IDs, names, and types
    """
    try:
        client = get_client()
        result = await client.get_storages()
        storages = result.get("_embedded", {}).get("elements", [])

        if not storages:
            return (
                "No file storages configured. An admin must set one up at "
                "Administration → File storages before file links can be used."
            )

        text = f"✅ **File Storages ({len(storages)}):**\n\n"
        for s in storages:
            stype = s.get("_links", {}).get("type", {}).get("title", "Unknown")
            text += f"- **{s.get('name', 'Unnamed')}** (ID: {s.get('id', 'N/A')}, type: {stype})\n"
        return text

    except Exception as e:
        return format_error(f"Failed to list storages: {e!s}")


@tracked_tool(tags={"read", "storages", "storages-read", "get_storage"})
async def get_storage(storage_id: int) -> str:
    """Get details of a specific file storage.

    Args:
        storage_id: The storage ID (from list_storages)

    Returns:
        Storage name, type, and configuration details
    """
    try:
        client = get_client()
        s = await client.get_storage(storage_id)

        text = f"✅ **Storage #{s.get('id', storage_id)}:**\n\n"
        text += f"**Name**: {s.get('name', 'N/A')}\n"
        stype = s.get("_links", {}).get("type", {}).get("title", "Unknown")
        text += f"**Type**: {stype}\n"
        if s.get("createdAt"):
            text += f"**Created**: {s['createdAt']}\n"
        return text

    except Exception as e:
        return format_error(f"Failed to get storage #{storage_id}: {e!s}")


@tracked_tool(tags={"read", "storages", "storages-read", "list_project_storages"})
async def list_project_storages(project_id: int | None = None) -> str:
    """List project-storage links — which file storages are enabled on which projects.

    Args:
        project_id: Optional project ID to filter to a specific project

    Returns:
        List of project-storage links
    """
    try:
        client = get_client()
        result = await client.get_project_storages(project_id)
        links = result.get("_embedded", {}).get("elements", [])

        if not links:
            return "No project-storage links found."

        text = f"✅ **Project-Storage Links ({len(links)}):**\n\n"
        for lnk in links:
            lnklinks = lnk.get("_links", {})
            project = lnklinks.get("project", {}).get("title", "Unknown")
            storage = lnklinks.get("storage", {}).get("title", "Unknown")
            text += f"- {project} ↔ {storage} (ID: {lnk.get('id', 'N/A')})\n"
        return text

    except Exception as e:
        return format_error(f"Failed to list project storages: {e!s}")


@tracked_tool(
    tags={
        "read",
        "file-links",
        "file-links-read",
        "list_work_package_file_links",
    }
)
async def list_work_package_file_links(work_package_id: int) -> str:
    """List file links attached to a work package.

    Args:
        work_package_id: The work package ID

    Returns:
        List of file links with names, types, and storage info
    """
    try:
        client = get_client()
        result = await client.get_work_package_file_links(work_package_id)
        links = result.get("_embedded", {}).get("elements", [])

        if not links:
            return f"No file links on work package #{work_package_id}."

        text = f"✅ **File Links on WP #{work_package_id} ({len(links)}):**\n\n"
        for lnk in links:
            od = lnk.get("originData", {})
            text += f"- **{od.get('name', 'Unnamed')}** (ID: {lnk.get('id', 'N/A')})\n"
            if od.get("mimeType"):
                text += f"  Type: {od['mimeType']}\n"
            storage = lnk.get("_links", {}).get("storage", {}).get("title")
            if storage:
                text += f"  Storage: {storage}\n"
        text += format_incomplete(result)

        return text

    except Exception as e:
        return format_error(
            f"Failed to list file links for WP #{work_package_id}: {e!s}"
        )


@tracked_tool(tags={"read", "file-links", "file-links-read", "get_file_link"})
async def get_file_link(file_link_id: int) -> str:
    """Get details of a specific file link.

    Args:
        file_link_id: The file link ID

    Returns:
        File link details including name, type, and storage
    """
    try:
        client = get_client()
        lnk = await client.get_file_link(file_link_id)

        text = f"✅ **File Link #{lnk.get('id', file_link_id)}:**\n\n"
        od = lnk.get("originData", {})
        text += f"**Name**: {od.get('name', 'N/A')}\n"
        if od.get("mimeType"):
            text += f"**Type**: {od['mimeType']}\n"
        if od.get("fileSize"):
            text += f"**Size**: {od['fileSize']} bytes\n"
        storage = lnk.get("_links", {}).get("storage", {}).get("title")
        if storage:
            text += f"**Storage**: {storage}\n"
        return text

    except Exception as e:
        return format_error(f"Failed to get file link #{file_link_id}: {e!s}")


@tracked_tool(tags={"write", "file-links", "file-links-write", "create_file_links"})
async def create_file_links(input: CreateFileLinksInput) -> str:
    """Attach file links from a storage to a work package.

    Requires a configured file storage. Use list_storages to find the storage_id,
    then supply file metadata from that storage's file browser. A file that is
    linked already keeps its link, and OpenProject updates the data of that link
    from the storage.

    Args:
        input: Work package ID, storage ID, and list of file objects to link

    Returns:
        Success message with the number of linked files
    """
    try:
        client = get_client()
        files = [
            {
                "id": file.originId,
                **file.model_dump(exclude={"originId"}, exclude_none=True),
            }
            for file in input.files
        ]
        result = await client.create_file_links(
            input.work_package_id, input.storage_id, files
        )
        linked = result.get("_embedded", {}).get("elements", [])
        return format_success(
            f"Work package #{input.work_package_id} has links to {len(linked)} "
            f"file(s) of this call."
        ) + format_notes(result)

    except Exception as e:
        if str(e).startswith("API Error 404"):
            return format_error(
                "Storage or work package not found. Verify the storage is linked "
                "to the project (see list_project_storages)."
            )
        return format_failure("create file links", e)


@tracked_tool(tags={"write", "file-links", "file-links-write", "delete_file_link"})
async def delete_file_link(file_link_id: int) -> str:
    """Delete a file link from a work package.

    This removes the link between the work package and the file. The file
    itself is not deleted from the storage.

    Args:
        file_link_id: The file link ID to delete

    Returns:
        Success or error message
    """
    try:
        client = get_client()
        await client.delete_file_link(file_link_id)
        return format_success(f"File link #{file_link_id} deleted.")

    except Exception as e:
        return format_failure(f"delete file link #{file_link_id}", e)
