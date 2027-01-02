"""Connection and permission checking tools."""

from fastmcp.exceptions import ToolError

from src.server import get_client
from src.tool_registry import tracked_tool
from src.utils.tool_errors import tool_errors


@tracked_tool(tags={"read", "system", "system-read", "test_connection"})
async def test_connection() -> str:
    """Test the connection to the OpenProject API.

    Returns the user who is signed in, the instance name and its version.
    This is useful for validating your API credentials and server connectivity.
    """
    with tool_errors("connect to OpenProject"):
        client = get_client()
        result = await client.test_connection()

        user = result.get("_links", {}).get("user") or {}
        user_id = (user.get("href") or "").rsplit("/", 1)[-1]
        facts = {
            "User": f"{user['title']} (ID {user_id})" if user.get("title") else None,
            "Instance": result.get("instanceName"),
            "Core Version": result.get("coreVersion"),
        }
        lines = [f"**{name}**: {value}\n" for name, value in facts.items() if value]

        return "✅ API connection successful!\n\n" + "".join(lines)


@tracked_tool(tags={"read", "system", "system-read", "check_permissions"})
async def check_permissions() -> str:
    """Check current user permissions and capabilities.

    Returns information about the authenticated user including their permissions.
    Useful for debugging permission-related issues.
    """
    with tool_errors("check permissions"):
        client = get_client()
        result = await client.check_permissions()

        if not result:
            raise ToolError("OpenProject returned no data about the user")

        text = "✅ User Permissions Retrieved\n\n"
        text += f"**Name**: {result.get('name', 'Unknown')}\n"
        text += f"**Email**: {result.get('email', 'N/A')}\n"
        text += f"**Login**: {result.get('login', 'N/A')}\n"
        text += f"**Status**: {result.get('status', 'Unknown')}\n"
        text += f"**Admin**: {'Yes' if result.get('admin') else 'No'}\n"

        return text
