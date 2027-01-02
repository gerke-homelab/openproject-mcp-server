"""
OpenProject MCP Server - FastMCP Implementation

Main server file that initializes FastMCP and registers all tools.
"""

import asyncio
import logging
import math
import os
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from dotenv import load_dotenv
from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext

from src.client import OpenProjectClient, without_credentials
from src.config import load_http_settings
from src.limits import MCP_BODY_BYTES, RequestGuard
from src.log_format import FORMAT, LineFormatter
from src.time_limit import DEFAULT_SECONDS, SETTING, time_limit

if TYPE_CHECKING:
    from src.remote import RemoteAccess

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
for _handler in logging.getLogger().handlers:
    _handler.setFormatter(LineFormatter(FORMAT))
logger = logging.getLogger(__name__)

ENABLE_WRITE = "OPENPROJECT_MCP_ENABLE_WRITE"

# Initialize FastMCP server


def _parse_tags(env_var: str) -> set[str] | None:
    """Parse comma-separated tags from an env var. Returns None if unset."""
    val = os.getenv(env_var, "").strip()
    if not val:
        return None
    return {t.strip() for t in val.split(",") if t.strip()}


def _parse_seconds(env_var: str, default: float, minimum: float) -> float:
    """Parse a number of seconds from an env var."""
    val = os.getenv(env_var, "").strip()
    if not val:
        return default
    try:
        seconds = float(val)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds >= minimum):
        raise ValueError(
            f"{env_var} must be a number of seconds, at least {minimum:g}, not {val!r}"
        )
    return seconds


def _parse_switch(env_var: str) -> bool:
    """Parse an on/off setting from an env var. Unset is off."""
    val = os.getenv(env_var, "").strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("", "false", "0", "no", "off"):
        return False
    raise ValueError(f"{env_var} must be true or false, not {val!r}")


class ToolTimeLimit(Middleware):
    """Give each tool call one time limit, which the API client enforces."""

    def __init__(self, seconds: float):
        self.seconds = seconds

    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext):
        with time_limit(self.seconds):
            return await call_next(context)


class OpenProjectMCP(FastMCP):
    """A server that has no HTTP form without a login."""

    def http_app(self, *args: Any, **kwargs: Any) -> Any:
        """Build the HTTP app, or refuse if no login protects it."""
        if self.auth is None or "auth" in kwargs:
            raise RuntimeError(
                "This server does not run over HTTP without a login. Set "
                "OPENPROJECT_MCP_TRANSPORT=http and run openproject-mcp."
            )
        kwargs.setdefault("max_request_body_size", MCP_BODY_BYTES)
        app = super().http_app(*args, **kwargs)
        app.router.redirect_slashes = False
        app.add_middleware(RequestGuard, mcp_path=app.state.path)
        return app


_http = load_http_settings(os.environ)

mcp = OpenProjectMCP(name="openproject-mcp", mask_error_details=True)
mcp.add_middleware(
    ToolTimeLimit(
        _parse_seconds(
            SETTING, DEFAULT_SECONDS, minimum=2 * OpenProjectClient.MIN_WRITE_TIME
        )
    )
)

_include_tags = _parse_tags("OPENPROJECT_MCP_INCLUDE_TAGS")
_exclude_tags = _parse_tags("OPENPROJECT_MCP_EXCLUDE_TAGS")
if _http and _exclude_tags is None:
    _exclude_tags = {"admin"}
writes_enabled = _parse_switch(ENABLE_WRITE)
if _include_tags:
    mcp.enable(tags=_include_tags, only=True)
if _exclude_tags:
    mcp.disable(tags=_exclude_tags)
if not writes_enabled:
    mcp.disable(tags={"write"})


def passes_tag_filter(tags: Collection[str]) -> bool:
    """Tell whether the include and exclude lists keep a tool with these tags."""
    is_included = not _include_tags or not _include_tags.isdisjoint(tags)
    return is_included and (_exclude_tags or set()).isdisjoint(tags)


def allows_tool(tags: Collection[str]) -> bool:
    """Tell whether a tool with these tags is active."""
    return passes_tag_filter(tags) and (writes_enabled or "write" not in tags)


_client: OpenProjectClient | None = None
_remote: "RemoteAccess | None" = None


def _stdio_client() -> OpenProjectClient:
    """Build the one client that stdio mode uses, from the API key."""
    base_url = os.getenv("OPENPROJECT_URL")
    api_key = os.getenv("OPENPROJECT_API_KEY")
    proxy = os.getenv("OPENPROJECT_PROXY")

    if not base_url or not api_key:
        raise ValueError(
            "Missing required environment variables: OPENPROJECT_URL and OPENPROJECT_API_KEY must be set"
        )

    client = OpenProjectClient(base_url=base_url, api_key=api_key, proxy=proxy)

    logger.info("✅ OpenProject MCP Server initialized")
    logger.info(f"   Server: {without_credentials(base_url, base_url)}")
    logger.info(f"   Proxy: {without_credentials(proxy, proxy) if proxy else 'None'}")
    if client.ca_bundle:
        logger.info(f"   CA bundle: {client.ca_bundle}")
    return client


if _http is None:
    try:
        _client = _stdio_client()
    except Exception as e:
        logger.error(f"❌ Failed to initialize OpenProject client: {e}")
        raise


def get_client():
    """Return the client that acts for the caller.

    Stdio has one client, which uses the API key. Over HTTP every call gets a new
    client, which acts as the logged-in user.
    """
    if _http is None and _client is not None:
        return _client
    if _remote is None:
        raise RuntimeError("The HTTP server has not been started")
    return _remote.client()


# Import ALL tool modules (decorators auto-register tools)
logger.info("Loading tool modules...")

# Import all tool modules — decorators auto-register tools with the MCP server.
# Any ImportError propagates immediately; no silent partial loading.
from src.tools import (  # noqa: F401, E402
    attachments,  # 4 tools
    categories,  # 2 tools: list_categories, get_category
    connection,  # 2 tools
    costs,  # 2 tools: list_budgets, get_budget (budget read endpoints only — cost entries not in v3 API)
    custom_actions,  # 3 tools: list_custom_actions, get_custom_action, execute_custom_action
    documents,  # 3 tools: list_documents, get_document, update_document
    groups,  # 2 tools
    hierarchy,  # 3 tools
    memberships,  # 5 tools
    news,  # 5 tools
    notifications,  # 3 tools
    placeholder_users,  # 5 tools: list, get, create, update, delete_placeholder_user
    projects,  # 7 tools (list, get, create[admin], add_subproject, get_subprojects, update, delete[admin])
    queries,  # 8 tools: list_queries, get_query, get_default_query, create_query, update_query, delete_query, star_query, unstar_query
    relations,  # 5 tools
    reminders,  # 2 tools: list_reminders, create_reminder
    server_info,  # 2 tools: list_capabilities, describe_tool
    storages,  # 7 tools: list_storages, get_storage, list_project_storages, list/get/create/delete file links
    time_entries,  # 5 tools
    users,  # 11 tools: list_users, get_user, list_roles, get_role, list_project_members, list_user_projects, list_principals, create_user[admin], update_user[admin], get_my_preferences, update_my_preferences
    versions,  # 4 tools: list_versions, create_version, update_version, delete_version
    views,  # 2 tools: list_views, get_view
    watchers,  # 7 tools: list_watchers, list_available_watchers, add_watcher, remove_watcher, get_activity, update_activity, list_available_assignees
    weekly_reports,  # 4 tools
    wiki,  # 1 tool (API v3 wiki is a stub — only GET by integer ID)
    work_packages,  # 18 tools (list, search, create, update, delete, assign, unassign, comment, activities, types, statuses, priorities, overdue, due_soon, unassigned, recently_created, high_priority, nearly_complete)
)

try:
    _tools = asyncio.run(mcp.list_tools())
    _read = sum(1 for t in _tools if "read" in (t.tags or set()))
    _write = sum(1 for t in _tools if "write" in (t.tags or set()))
    logger.info(
        "✅ All %d tools loaded successfully (%d read, %d write)",
        len(_tools),
        _read,
        _write,
    )
    if not writes_enabled:
        logger.info("Read-only. To offer write tools, set %s=true", ENABLE_WRITE)
except RuntimeError as e:
    logger.warning("⚠️ Could not count loaded tools: %s", e)
    logger.info("✅ Tools loaded (count unavailable)")


def main() -> None:
    """Entrypoint for the `openproject-mcp` CLI script: stdio, or HTTP if configured.

    The FastMCP banner asks PyPI for a newer FastMCP, and blocks the start.
    """
    global _remote
    if _http is None:
        mcp.run(transport="stdio", show_banner=False)
        return

    from src.remote import RemoteAccess, serve

    if any("admin" in (t.tags or set()) for t in asyncio.run(mcp.list_tools())):
        logger.warning("Admin tools are active in HTTP mode")
    _remote = RemoteAccess(
        _http, os.environ["OPENPROJECT_URL"], os.getenv("OPENPROJECT_PROXY") or None
    )
    serve(mcp, _remote, _http)


if __name__ == "__main__":
    main()
