"""Unit tests for the size of list output: bounded pages and complete lists."""

import json
import re
from unittest.mock import AsyncMock, patch

import pytest
from live_shapes import collection, link, paged_server, work_package
from tool_failure import failure

from src.tools.documents import list_documents
from src.tools.groups import list_groups
from src.tools.hierarchy import list_work_package_children
from src.tools.memberships import list_memberships
from src.tools.notifications import list_notifications
from src.tools.placeholder_users import list_placeholder_users
from src.tools.projects import get_subprojects, list_projects
from src.tools.relations import list_work_package_relations
from src.tools.storages import list_work_package_file_links
from src.tools.time_entries import list_time_entries
from src.tools.users import (
    list_principals,
    list_project_members,
    list_user_projects,
    list_users,
)
from src.tools.views import list_views
from src.tools.watchers import list_available_watchers
from src.tools.weekly_reports import GetReportDataInput, get_report_data
from src.tools.work_packages import list_work_packages, search_work_packages
from src.utils.formatting import format_page_footer

ONE_PAGE = [
    (list_users, "users", {}),
    (list_projects, "projects", {}),
    (list_projects, "projects", {"show_hierarchy": True}),
    (list_principals, "users", {}),
    (list_memberships, "memberships", {}),
    (list_groups, "groups", {}),
    (list_placeholder_users, "placeholder_users", {}),
    (list_documents, "documents", {}),
    (list_views, "views", {}),
    (list_available_watchers, "watchers", {"work_package_id": 1}),
]


@pytest.mark.parametrize(("tool", "module", "args"), ONE_PAGE)
async def test_a_bounded_list_reads_and_shows_one_page(tool, module, args):
    client, requests = paged_server(total=250)
    with patch(f"src.tools.{module}.get_client", return_value=client):
        text = await tool(**args, offset=20)
    assert text.count("- **") == 20
    assert "Showing 21-40 of 250 total" in text
    assert "`offset=40, page_size=20`" in text
    assert len(requests) == 1
    assert "pageSize=20&offset=2" in requests[0]


@pytest.mark.parametrize(("tool", "module", "args"), ONE_PAGE)
async def test_an_offset_past_the_end_says_so(tool, module, args):
    client, _ = paged_server(total=3)
    with patch(f"src.tools.{module}.get_client", return_value=client):
        text = await tool(**args, offset=20)
    assert "offset=20 is past the end, 3 total" in text


@pytest.mark.parametrize(
    ("tool", "module", "args"),
    [
        *ONE_PAGE,
        (list_time_entries, "time_entries", {}),
        (list_notifications, "notifications", {}),
    ],
)
async def test_a_page_size_above_the_maximum_is_refused(tool, module, args):
    client, requests = paged_server(total=3)
    with patch(f"src.tools.{module}.get_client", return_value=client):
        text = await failure(tool(**args, page_size=101))
    assert "page_size must be between 1 and 100" in text
    assert requests == []


@pytest.mark.parametrize(
    ("tool", "module"),
    [
        (list_work_package_relations, "relations"),
        (list_user_projects, "users"),
        (list_project_members, "users"),
        (list_work_package_file_links, "storages"),
    ],
)
async def test_a_list_that_must_be_complete_shows_every_item(tool, module):
    client, _ = paged_server(total=250)
    with patch(f"src.tools.{module}.get_client", return_value=client):
        text = await tool(1)
    assert sum(line.startswith("- ") for line in text.splitlines()) == 250
    assert "showing" not in text.lower()


async def test_subprojects_are_complete():
    client, _ = paged_server(total=250)
    client.get_project = AsyncMock(return_value={"id": 1, "name": "Parent"})
    with patch("src.tools.projects.get_client", return_value=client):
        text = await get_subprojects(1)
    assert text.count("- ID: #") == 250


async def test_time_entries_show_one_page_and_total_all():
    client, _ = paged_server(total=250)
    with patch("src.tools.time_entries.get_client", return_value=client):
        text = await list_time_entries(offset=240, page_size=20)
    assert text.count("**Time Entry #") == 10
    assert "(all 250 matching entries)" in text
    assert "Showing 241-250 of 250 total" in text
    assert "next page" not in text


async def test_time_entries_after_the_read_limit_are_reachable():
    client, _ = paged_server(total=250)
    with (
        patch("src.client._COLLECTION_LIMIT", 100),
        patch("src.tools.time_entries.get_client", return_value=client),
    ):
        text = await list_time_entries(offset=200)
    assert "**Time Entry #200**" in text
    assert text.count("**Time Entry #") == 20
    assert "Showing 201-220 of 250 total" in text
    assert "(only the first 100 of 250 matching entries)" in text


async def test_time_entries_on_one_page_take_one_request():
    client, requests = paged_server(total=20)
    with patch("src.tools.time_entries.get_client", return_value=client):
        text = await list_time_entries()
    assert "(all 20 matching entries)" in text
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("tool", "module", "args"),
    [
        *ONE_PAGE,
        (list_time_entries, "time_entries", {}),
        (list_work_packages, "work_packages", {}),
        (search_work_packages, "work_packages", {"query": "x"}),
        (list_work_package_children, "hierarchy", {"work_package_id": 1}),
    ],
)
async def test_the_hint_is_a_valid_call_for_the_next_page(tool, module, args):
    client, _ = paged_server(total=250)
    with patch(f"src.tools.{module}.get_client", return_value=client):
        first = await tool(**args, page_size=30)
        hint = re.search(r"Use `(.+)` to see next page", first)[1]
        following = {
            name: int(value)
            for name, value in (pair.split("=") for pair in hint.split(", "))
        }
        second = await tool(**args, **following)
    assert "Showing 31-60 of 250 total" in second


async def test_time_entries_say_when_the_total_is_partial():
    client, _ = paged_server(total=250)
    with (
        patch("src.client._COLLECTION_LIMIT", 100),
        patch("src.tools.time_entries.get_client", return_value=client),
    ):
        text = await list_time_entries()
    assert "(only the first 100 of 250 matching entries)" in text


async def test_report_data_lists_few_raw_items_and_counts_all():
    client, _ = paged_server(total=45)
    client.get_project = AsyncMock(return_value={"id": 1, "name": "P"})
    client.get_statuses = AsyncMock(return_value=collection())
    client.get_work_packages = AsyncMock(return_value=collection())
    with patch("src.tools.weekly_reports.get_client", return_value=client):
        report = json.loads(
            await get_report_data(
                GetReportDataInput(
                    project_id=1, from_date="2026-06-01", to_date="2026-06-07"
                )
            )
        )
    assert len(report["data"]["time_entries"]) == 20
    assert len(report["data"]["members"]) == 20
    assert report["metadata"]["time_entries_count"] == 45
    assert report["metadata"]["incomplete"] == {
        "members": "current members, because OpenProject keeps no past ones; "
        "showing the newest 20 of 45 raw items "
        "(list_project_members lists all)",
        "time_entries": "showing the newest 20 of 45 raw items "
        "(list_time_entries pages through those of all projects)",
    }


async def test_a_project_whose_parent_is_on_another_page_is_still_listed():
    child = {
        "id": 9,
        "name": "Child",
        "_links": {"parent": {"href": "/api/v3/projects/2", "title": "Elsewhere"}},
    }
    client = AsyncMock()
    client.get_projects.return_value = collection(child)
    with patch("src.tools.projects.get_client", return_value=client):
        text = await list_projects(show_hierarchy=True)
    assert "**Child** (ID: 9)" in text


def test_a_list_that_fits_one_page_has_no_footer():
    assert format_page_footer(0, 20, 20, 20) == ""


@pytest.mark.parametrize("server_maximum", [10, 12, 100])
@pytest.mark.parametrize(
    ("tool", "module", "args"),
    [
        *ONE_PAGE,
        (list_work_packages, "work_packages", {}),
        (search_work_packages, "work_packages", {"query": "x"}),
        (list_work_package_children, "hierarchy", {"work_package_id": 1}),
        (list_time_entries, "time_entries", {}),
    ],
)
async def test_the_next_page_hints_reach_every_row_once(
    tool, module, args, server_maximum
):
    names = [f"row-{i:02}-" for i in range(45)]
    client, _ = paged_server(
        total=45,
        max_page_size=server_maximum,
        element=lambda i: {
            **work_package(i + 1, names[i]),
            "name": names[i],
            "title": names[i],
            "comment": {"raw": names[i]},
            "_links": {"principal": link("users", i + 1, names[i])},
        },
    )
    seen, offset = [], 0
    with patch(f"src.tools.{module}.get_client", return_value=client):
        while offset is not None:
            text = await tool(**args, offset=offset, page_size=20)
            rows = re.findall(r"row-\d\d-", text)
            seen += sorted(set(rows))
            last = offset + len(set(rows))
            assert f"Showing {offset + 1}-{last} of 45 total" in text
            hint = re.search(r"Use `offset=(\d+), page_size=20`", text)
            offset = int(hint[1]) if hint else None
    assert seen == names
