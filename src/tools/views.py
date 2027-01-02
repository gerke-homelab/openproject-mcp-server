"""View tools (Phase G).

Views are named saved configurations (table, Gantt, calendar, board) that wrap
a query. They are read-only from the v3 API — creation and modification happens
through the Phase C query tools and the web UI.
"""

from src.server import get_client
from src.tool_registry import tracked_tool
from src.utils.formatting import format_page_footer, validate_pagination
from src.utils.tool_errors import tool_errors


@tracked_tool(tags={"read", "views", "views-read", "list_views"})
async def list_views(offset: int = 0, page_size: int = 20) -> str:
    """List all saved views in OpenProject.

    Views are named configurations (table, Gantt, calendar, board) that
    wrap a saved query. Use this to discover view IDs for get_view.

    Args:
        offset: Start row, a multiple of page_size
        page_size: Rows, max 100

    Returns:
        List of views with their IDs, names, and types
    """
    with tool_errors("list views"):
        validate_pagination(offset, page_size)

        client = get_client()
        result = await client.get_views(offset=offset, page_size=page_size)
        views = result.get("_embedded", {}).get("elements", [])
        total = result.get("total", len(views))
        footer = format_page_footer(offset, page_size, len(views), total)

        if not views:
            return "No views found." + footer

        text = f"✅ **Views ({total}):**\n\n"
        for v in views:
            vtype = v.get("_links", {}).get("viewType", {}).get("title", "Unknown")
            starred = " ⭐" if v.get("starred") else ""
            public = " (public)" if v.get("public") else ""
            text += f"- **{v.get('name', 'Unnamed')}**{starred}{public} (ID: {v.get('id', 'N/A')}, type: {vtype})\n"
        text += footer

        return text


@tracked_tool(tags={"read", "views", "views-read", "get_view"})
async def get_view(view_id: int) -> str:
    """Get details of a specific view.

    Args:
        view_id: The view ID (from list_views)

    Returns:
        View name, type, and associated query details
    """
    with tool_errors(f"get view #{view_id}"):
        client = get_client()
        v = await client.get_view(view_id)

        text = f"✅ **View #{v.get('id', view_id)}:**\n\n"
        text += f"**Name**: {v.get('name', 'N/A')}\n"
        vtype = v.get("_links", {}).get("viewType", {}).get("title")
        if vtype:
            text += f"**Type**: {vtype}\n"
        text += f"**Public**: {'Yes' if v.get('public') else 'No'}\n"
        text += f"**Starred**: {'Yes' if v.get('starred') else 'No'}\n"
        query = v.get("_links", {}).get("query", {}).get("title")
        if query:
            text += f"**Query**: {query}\n"
        return text
