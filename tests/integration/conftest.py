"""Shared fixtures for live integration tests.

Run with:
    uv run pytest tests/integration -m integration -v

Configuration is loaded from tests/integration/.env (written by
scripts/setup_test_project.py), with env var overrides taking precedence.
The .env file is gitignored. See docs/integration-test-setup.md for details.
"""

import json
import os
import pathlib
import re
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import pytest_asyncio

from src.client import OpenProjectClient

# ---------------------------------------------------------------------------
# Load tests/integration/.env if present (env vars take precedence)
# ---------------------------------------------------------------------------

INSTANCE_WRITES = "OPENPROJECT_TEST_INSTANCE_WRITES"

_ENV_FILE = pathlib.Path(__file__).parent / ".env"


def _load_env_file() -> None:
    if not _ENV_FILE.exists():
        return
    for line in _ENV_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:  # env var overrides file
            os.environ[key] = value


_load_env_file()
os.environ["OPENPROJECT_MCP_ENABLE_WRITE"] = "true"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: live tests that require OPENPROJECT_URL and OPENPROJECT_API_KEY",
    )
    config.addinivalue_line(
        "markers",
        "instance_writes(what): changes data outside the test project; runs only "
        f"with {INSTANCE_WRITES}=1",
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if os.environ.get(INSTANCE_WRITES) == "1":
        return
    for item in items:
        if marker := item.get_closest_marker("instance_writes"):
            reason = f"{marker.args[0]}. Set {INSTANCE_WRITES}=1 to run it"
            item.add_marker(pytest.mark.skip(reason=reason))


# ---------------------------------------------------------------------------
# Session-level: one client for the whole run
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def live_env() -> tuple[str, str]:
    """Return (base_url, api_key) or skip the session if vars are absent."""
    url = os.environ.get("OPENPROJECT_URL", "").rstrip("/")
    key = os.environ.get("OPENPROJECT_API_KEY", "")
    if not url or not key:
        pytest.skip(
            "OPENPROJECT_URL and OPENPROJECT_API_KEY must be set to run integration tests"
        )
    return url, key


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def client(live_env: tuple[str, str]) -> OpenProjectClient:
    url, key = live_env
    return OpenProjectClient(base_url=url, api_key=key)


# ---------------------------------------------------------------------------
# Session-level: discover IDs dynamically — never hardcode
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def project_id(client: OpenProjectClient) -> int:
    """Return the ID of the test project (OPENPROJECT_PROJECT env var, default 'mcp-test').

    Without that project no test runs, also none that does not use its ID.
    """
    slug = os.environ.get("OPENPROJECT_PROJECT", "mcp-test")
    result = await client.get_projects()
    projects = result.get("_embedded", {}).get("elements", [])
    for p in projects:
        if p.get("identifier") == slug:
            return int(p["id"])
    pytest.exit(
        f"Project '{slug}' not found among the {len(projects)} projects of this "
        "instance. Set OPENPROJECT_PROJECT, or run scripts/setup_test_project.py.",
        returncode=pytest.ExitCode.USAGE_ERROR,
    )


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def wp_type_id(client: OpenProjectClient, project_id: int) -> int:
    """Return the first available work package type ID for the project."""
    result = await client.get_types(project_id)
    types = result.get("_embedded", {}).get("elements", [])
    assert types, "No WP types found for project"
    return int(types[0]["id"])


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def current_user_id(client: OpenProjectClient) -> int:
    """Return the ID of the authenticated user."""
    result = await client.check_permissions()
    user_id = result.get("id")
    assert user_id, f"check_permissions returned no id: {result}"
    return int(user_id)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def api_paths(client: OpenProjectClient) -> set[str]:
    """Fetch the live OpenProject API spec and return the set of available paths.

    Used by tests to skip gracefully when an endpoint isn't present on this
    instance rather than catching 404s at runtime.

    Example usage in a test:
        async def test_something(client, api_paths):
            if "/api/v3/cost_types" not in api_paths:
                pytest.skip("GET /cost_types not available on this instance")
    """
    try:
        spec = await client._request("GET", "/spec.json")
        return set(spec.get("paths", {}).keys())
    except Exception:
        return set()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def bot_client(live_env: tuple[str, str]) -> OpenProjectClient | None:
    """Client authenticated as the mcp-test-bot user.

    Requires OPENPROJECT_BOT_API_KEY in the environment (or tests/integration/.env).
    Generate it by logging in as mcp-test-bot and creating an API token at
    User menu → Account settings → Access tokens → + API Token.

    Returns None (causing dependent tests to skip) if the key is absent.
    """
    url, _ = live_env
    bot_key = os.environ.get("OPENPROJECT_BOT_API_KEY", "")
    if not bot_key:
        return None
    return OpenProjectClient(base_url=url, api_key=bot_key)


@pytest.fixture(scope="session")
def seed_wp_id() -> int | None:
    """Return the ID of the persistent seed WP, or None if not configured.

    Set OPENPROJECT_SEED_WP_ID to the ID created by scripts/setup_test_project.py.
    Tests that require a persistent WP (e.g. custom fields) will skip if not set.
    """
    val = os.environ.get("OPENPROJECT_SEED_WP_ID", "")
    return int(val) if val.isdigit() else None


# ---------------------------------------------------------------------------
# Function-level: fresh WP per test, torn down unconditionally
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def fresh_wp(client: OpenProjectClient, project_id: int, wp_type_id: int) -> int:  # type: ignore[misc]
    """Create a WP, yield its ID, delete it unconditionally in teardown."""
    result = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-scratch",
            "type": wp_type_id,
        }
    )
    wp_id = result.get("id")
    assert wp_id, f"Failed to create scratch WP: {result}"
    try:
        yield int(wp_id)
    finally:
        try:
            await client.delete_work_package(wp_id)
        except Exception:
            pass  # best-effort; don't mask test failures


@pytest.fixture
def call_tool(
    client: OpenProjectClient, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Awaitable[str]]:
    """Return a function that calls a tool through an in-process MCP client."""
    from fastmcp import Client

    from src import server

    monkeypatch.setattr(server, "_client", client)

    async def call(tool: str, **arguments: Any) -> str:
        async with Client(server.mcp) as mcp_client:
            return str((await mcp_client.call_tool(tool, arguments)).content[0].text)

    return call


@pytest.fixture
def call_refused_tool(
    call_tool: Callable[..., Awaitable[str]],
) -> Callable[..., Awaitable[str]]:
    """Return a function that calls a tool that must fail, and gives the message."""
    from fastmcp.exceptions import ToolError

    async def call(tool: str, **arguments: Any) -> str:
        with pytest.raises(ToolError) as caught:
            await call_tool(tool, **arguments)
        return str(caught.value)

    return call


# ---------------------------------------------------------------------------
# Helpers available to all test modules
# ---------------------------------------------------------------------------


def extract_elements(result: dict) -> list:
    return result.get("_embedded", {}).get("elements", [])


def project_filter(project_id: int) -> str:
    return json.dumps([{"project": {"operator": "=", "values": [str(project_id)]}}])


async def find_page(
    tool: Callable[..., Awaitable[str]], needle: str, **args: Any
) -> str:
    """Follow the next-page hints of a list tool to the page that holds ``needle``."""
    following: dict[str, int] = {"page_size": 100}
    while True:
        page = await tool(**args, **following)
        if needle in page:
            return page
        hint = re.search(r"Use `(.+)` to see next page", page)
        assert hint, f"{needle!r} is on no page; the last page is: {page[-300:]}"
        pairs = (pair.split("=") for pair in hint[1].split(", "))
        following = {name: int(value) for name, value in pairs}
