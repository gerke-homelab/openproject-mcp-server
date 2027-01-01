"""Integration tests: bounded pages of the list tools."""

import re

import pytest

from src.tools.documents import list_documents
from src.tools.groups import list_groups
from src.tools.memberships import list_memberships
from src.tools.placeholder_users import list_placeholder_users
from src.tools.projects import list_projects
from src.tools.users import list_principals, list_users
from src.tools.views import list_views
from src.tools.watchers import list_available_watchers

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "tool",
    [
        list_users,
        list_projects,
        list_principals,
        list_memberships,
        list_groups,
        list_placeholder_users,
        list_documents,
        list_views,
        list_available_watchers,
    ],
)
async def test_pages_follow_each_other_and_end(tool, fresh_wp: int) -> None:
    args = {"work_package_id": fresh_wp} if tool is list_available_watchers else {}
    first = await tool(**args, page_size=1)
    assert "Error" not in first
    shown = re.search(r"Showing 1-1 of (\d+) total", first)
    if not shown:
        pytest.skip("Fewer than two items on this instance")
    total = int(shown[1])
    second = await tool(**args, offset=1, page_size=1)
    assert f"Showing 2-2 of {total} total" in second
    assert first.split("📄")[0] != second.split("📄")[0]
    beyond = await tool(**args, offset=total, page_size=1)
    assert f"offset={total} is past the end, {total} total" in beyond
