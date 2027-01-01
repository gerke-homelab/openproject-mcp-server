"""Group management tools for OpenProject (read-only)."""

from src.server import get_client
from src.tool_registry import tracked_tool
from src.utils.formatting import format_error, format_page_footer, validate_pagination


@tracked_tool(tags={"read", "groups", "groups-read", "list_groups"})
async def list_groups(offset: int = 0, page_size: int = 20) -> str:
    """List all groups in the OpenProject instance.

    Args:
        offset: Start row, a multiple of page_size
        page_size: Rows, max 100

    Returns:
        List of groups with IDs and names
    """
    try:
        if err := validate_pagination(offset, page_size):
            return err

        client = get_client()
        result = await client.get_groups(offset=offset, page_size=page_size)
        groups = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", len(groups))
        footer = format_page_footer(offset, page_size, len(groups), total)

        if not groups:
            return "No groups found." + footer

        text = f"✅ **Found {total} group(s):**\n\n"
        for group in groups:
            text += (
                f"- **{group.get('name', 'Unnamed')}** (ID: {group.get('id', 'N/A')})\n"
            )
        text += footer

        return text
    except Exception as e:
        return format_error(f"Failed to list groups: {e!s}")


@tracked_tool(tags={"read", "groups", "groups-read", "get_group"})
async def get_group(group_id: int) -> str:
    """Get detailed information about a specific group.

    Args:
        group_id: The group ID

    Returns:
        Group details including name and metadata
    """
    try:
        client = get_client()
        group = await client.get_group(group_id)

        text = f"✅ **Group #{group.get('id')}**\n\n"
        text += f"**Name**: {group.get('name', 'Unknown')}\n"
        if group.get("updatedAt"):
            text += f"**Updated**: {group['updatedAt'][:10]}\n"

        members = group.get("_embedded", {}).get("members", [])
        if members:
            text += f"\n**Members** ({len(members)}):\n"
            for m in members:
                text += f"- {m.get('name', 'Unknown')} (ID: {m.get('id', 'N/A')})\n"

        return text
    except Exception as e:
        return format_error(f"Failed to get group: {e!s}")
