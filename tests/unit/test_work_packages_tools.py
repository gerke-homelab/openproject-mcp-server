"""Unit tests for work packages tools."""

import os
import sys
from unittest.mock import AsyncMock, patch

import pytest
from fastmcp import Client
from pydantic import ValidationError

os.environ.setdefault("OPENPROJECT_URL", "http://test.example.com")


os.environ.setdefault("OPENPROJECT_API_KEY", "test-key")


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


from live_shapes import (
    FORMATTABLE_EMPTY,
    activity,
    collection,
    link,
    relation,
    work_package,
)

from src.server import mcp
from src.tools.work_packages import (
    CreateWorkPackageInput,
    UpdateWorkPackageInput,
    create_work_package,
    delete_work_package,
    get_work_package,
    list_priorities,
    list_statuses,
    list_types,
    list_work_package_activities,
    list_work_packages,
    search_work_packages,
    update_work_package,
)
from src.utils.formatting import format_work_package_detail


async def test_list_work_packages_empty():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_packages = AsyncMock(
            return_value={"_embedded": {"elements": []}, "total": 0}
        )
        mock_get_client.return_value = mock_client
        result = await list_work_packages()
        assert "No work packages found" in result, (
            f"Expected empty message, got: {result}"
        )
        print("✅ test_list_work_packages_empty passed")


async def test_list_work_packages_results():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_packages = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [
                        work_package(
                            10, "Fix bug", type_="Bug", status="New", priority="Normal"
                        ),
                        work_package(
                            11,
                            "Add feature",
                            type_="Feature",
                            status="In Progress",
                            priority="High",
                        ),
                    ]
                },
                "total": 2,
            }
        )
        mock_get_client.return_value = mock_client
        result = await list_work_packages()
        assert "Fix bug" in result, f"Expected 'Fix bug' in result, got: {result}"
        assert "Add feature" in result, (
            f"Expected 'Add feature' in result, got: {result}"
        )
        print("✅ test_list_work_packages_results passed")


async def test_search_work_packages():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_packages = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [
                        work_package(
                            22,
                            "login issue",
                            type_="Bug",
                            status="New",
                            priority="High",
                        )
                    ]
                },
                "total": 1,
            }
        )
        mock_get_client.return_value = mock_client
        result = await search_work_packages(query="login issue")
        assert "login issue" in result, f"Expected subject in result, got: {result}"
        print("✅ test_search_work_packages passed")


async def test_search_work_packages_empty():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_packages = AsyncMock(
            return_value={"_embedded": {"elements": []}, "total": 0}
        )
        mock_get_client.return_value = mock_client
        result = await search_work_packages(query="nonexistent")
        assert "No work packages found" in result or "nonexistent" in result, (
            f"Expected empty-search message, got: {result}"
        )
        print("✅ test_search_work_packages_empty passed")


async def test_create_work_package():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.create_work_package = AsyncMock(
            return_value={
                "id": 55,
                "subject": "New task",
                "_embedded": {
                    "type": {"name": "Task"},
                    "status": {"name": "New"},
                    "priority": {"name": "Normal"},
                },
            }
        )
        mock_get_client.return_value = mock_client
        result = await create_work_package(
            CreateWorkPackageInput(project_id=4, subject="New task", type_id=1)
        )
        assert "55" in result, f"Expected WP ID in result, got: {result}"
        assert "✅" in result, f"Expected success emoji, got: {result}"
        print("✅ test_create_work_package passed")


async def test_delete_work_package():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.delete_work_package = AsyncMock(return_value=True)
        mock_get_client.return_value = mock_client
        result = await delete_work_package(55)
        assert "✅" in result, f"Expected success emoji, got: {result}"
        assert "deleted" in result.lower(), (
            f"Expected 'deleted' in result, got: {result}"
        )
        print("✅ test_delete_work_package passed")


async def test_list_types():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_types = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [{"id": 1, "name": "Bug"}, {"id": 2, "name": "Feature"}]
                }
            }
        )
        mock_get_client.return_value = mock_client
        result = await list_types()
        assert "Bug" in result, f"Expected 'Bug' in result, got: {result}"
        assert "Feature" in result, f"Expected 'Feature' in result, got: {result}"
        print("✅ test_list_types passed")


async def test_list_statuses():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_statuses = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [
                        {"id": 1, "name": "New", "position": 1},
                        {"id": 2, "name": "In Progress", "position": 2},
                    ]
                }
            }
        )
        mock_get_client.return_value = mock_client
        result = await list_statuses()
        assert "New" in result, f"Expected 'New' in result, got: {result}"
        assert "In Progress" in result, (
            f"Expected 'In Progress' in result, got: {result}"
        )
        print("✅ test_list_statuses passed")


async def test_list_priorities():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_priorities = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [
                        {"id": 1, "name": "Low", "position": 1},
                        {"id": 2, "name": "Normal", "position": 2},
                    ]
                }
            }
        )
        mock_get_client.return_value = mock_client
        result = await list_priorities()
        assert "Low" in result, f"Expected 'Low' in result, got: {result}"
        assert "Normal" in result, f"Expected 'Normal' in result, got: {result}"
        print("✅ test_list_priorities passed")


def _make_wp(*, custom_fields=None, description="A description.", parent=True):
    wp = {
        "id": 929,
        "subject": "Phase J — tool catalog",
        "lockVersion": 3,
        "startDate": "2026-06-01",
        "dueDate": "2026-06-30",
        "percentageDone": 10,
        "createdAt": "2026-06-01T10:00:00Z",
        "updatedAt": "2026-06-20T12:00:00Z",
        "_embedded": {
            "status": {"name": "New", "isClosed": False},
            "type": {"name": "Feature"},
            "priority": {"name": "High"},
        },
        "_links": {
            "assignee": link("users", 5, "Tom Gerke"),
            "author": link("users", 5, "Tom Gerke"),
            "project": {
                "title": "openproject-mcp-server",
                "href": "/api/v3/projects/50",
            },
        },
    }
    if parent:
        wp["_links"]["parent"] = {
            "title": "OpenProject MCP server — tool build-out",
            "href": "/api/v3/work_packages/916",
        }
    if description is None:
        pass  # no description key
    else:
        wp["description"] = {"raw": description}
    if custom_fields:
        wp.update(custom_fields)
    return wp


def _make_form(labels=None):
    schema = {}
    if labels:
        for key, label in labels.items():
            schema[key] = {"name": label}
    return {"_embedded": {"schema": schema}}


def _make_relation(rel_type, reverse_type, to_id, to_subject):
    return relation(
        77, rel_type, reverse_type, (929, "Phase J — tool catalog"), (to_id, to_subject)
    )


def test_format_full_response():
    wp = _make_wp(custom_fields={"customField3": "5"})
    form = _make_form({"customField3": "Story Points"})
    relations = [_make_relation("blocks", "blocked", 930, "get_work_package tool")]
    activities = [activity(1, 5, "Scoped out the approach.")]
    result = format_work_package_detail(wp, form, relations, activities)

    assert "## WP #929:" in result
    assert "Phase J" in result
    assert "**Status**: New" in result
    assert "**Type**: Feature" in result
    assert "**Priority**:" in result
    assert "High" in result
    assert "Tom Gerke" in result
    assert "#916" in result
    assert "### Description" in result
    assert "A description." in result
    assert "### Custom Fields" in result
    assert "Story Points" in result
    assert "customField3" in result
    assert "### Relations" in result
    assert "blocks" in result
    assert "#930" in result
    assert "### Activity" in result
    assert "Scoped out the approach." in result


def test_format_empty_sections():
    wp = _make_wp(description=None, parent=False)
    wp.pop("description", None)
    form = _make_form()
    result = format_work_package_detail(wp, form, [], [])

    assert "### Description" in result
    assert "_No description._" in result
    assert "### Custom Fields" in result
    assert "_None._" in result
    assert "### Relations" in result
    assert "_None._" in result
    assert "### Activity" in result
    assert "_No comments._" in result


def test_format_form_fetch_failed():
    wp = _make_wp(custom_fields={"customField3": "5"})
    result = format_work_package_detail(wp, None, [], [])
    assert "### Custom Fields" in result
    assert "_Unavailable (fetch error)._" in result


def test_format_relations_fetch_failed():
    wp = _make_wp()
    form = _make_form()
    result = format_work_package_detail(wp, form, None, [])
    assert "### Relations" in result
    assert "_Unavailable (fetch error)._" in result


def test_format_activities_fetch_failed():
    wp = _make_wp()
    form = _make_form()
    result = format_work_package_detail(wp, form, [], None)
    assert "### Activity" in result
    assert "_Unavailable (fetch error)._" in result


def _wp_payload():
    return {
        "id": 929,
        "subject": "Phase J — tool catalog",
        "lockVersion": 3,
        "description": {"raw": "A description."},
        "startDate": None,
        "dueDate": None,
        "percentageDone": 0,
        "customField3": "5",
        "_embedded": {
            "status": {"name": "New", "isClosed": False},
            "type": {"name": "Feature"},
            "priority": {"name": "High"},
        },
        "_links": {
            "assignee": link("users", 5, "Tom Gerke"),
            "author": link("users", 5, "Tom Gerke"),
            "project": {
                "title": "openproject-mcp-server",
                "href": "/api/v3/projects/50",
            },
            "parent": {"title": "Epic #916", "href": "/api/v3/work_packages/916"},
        },
    }


def _form_payload():
    return {"_embedded": {"schema": {"customField3": {"name": "Story Points"}}}}


def _relations_payload():
    return collection(
        relation(
            77, "blocks", "blocked", (929, "Phase J"), (930, "get_work_package tool")
        ),
        relation(78, "blocks", "blocked", (12, "Schema"), (929, "Phase J")),
    )


def _activities_payload():
    return collection(
        activity(1, 5, "Scoped out the approach."),
        activity(2, 8, "Reviewed."),
        activity(3, 8, "Approved."),
    )


async def test_get_work_package_full():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(return_value=_wp_payload())
        mock_client._request = AsyncMock(return_value=_form_payload())
        mock_client.list_work_package_relations = AsyncMock(
            return_value=_relations_payload()
        )
        mock_client.get_work_package_activities = AsyncMock(
            return_value=_activities_payload()
        )
        mock_get_client.return_value = mock_client

        result = await get_work_package(929)

        assert "## WP #929:" in result
        assert "Phase J" in result
        assert "Story Points" in result
        assert "customField3" in result
        assert "- blocks #930: get_work_package tool" in result
        assert "- blocked by #12: Schema" in result
        assert "Scoped out the approach." in result


async def test_get_work_package_names_comment_authors():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(return_value=_wp_payload())
        mock_client._request = AsyncMock(return_value=_form_payload())
        mock_client.list_work_package_relations = AsyncMock(
            return_value=_relations_payload()
        )
        mock_client.get_work_package_activities = AsyncMock(
            return_value=_activities_payload()
        )
        mock_client.get_principals_by_id = AsyncMock(
            return_value=collection({"id": 8, "name": "Grace"})
        )
        mock_get_client.return_value = mock_client

        result = await get_work_package(929)

        assert "**Tom Gerke** (2026-06-20)" in result
        assert result.count("**Grace** (2026-06-20)") == 2
        mock_client.get_principals_by_id.assert_awaited_once_with(["8"])
        mock_client.get_user.assert_not_awaited()


async def test_get_work_package_says_when_relations_are_incomplete():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(return_value=_wp_payload())
        mock_client._request = AsyncMock(return_value=_form_payload())
        mock_client.list_work_package_relations = AsyncMock(
            return_value={**_relations_payload(), "total": 9}
        )
        mock_client.get_work_package_activities = AsyncMock(return_value=collection())
        mock_get_client.return_value = mock_client

        result = await get_work_package(929)

        relations = result.split("### Relations", 1)[1].split("### Activity", 1)[0]
        assert "showing 2 of 9" in relations


async def test_activity_list_names_authors_and_survives_a_failed_lookup():
    async def get_user(user_id):
        if user_id == 8:
            raise Exception("404")
        return {"id": user_id, "name": "Tom Gerke"}

    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package_activities = AsyncMock(
            return_value=_activities_payload()
        )
        mock_client.get_principals_by_id = AsyncMock(side_effect=Exception("400"))
        mock_client.get_user = AsyncMock(side_effect=get_user)
        mock_get_client.return_value = mock_client

        result = await list_work_package_activities(929)

        assert "By: Tom Gerke" in result
        assert result.count("By: User #8") == 2


async def test_list_shows_an_empty_assignee_link_as_unassigned():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_packages = AsyncMock(
            return_value=collection(
                work_package(1, "Free"),
                work_package(2, "Taken", assignee=link("users", 8, "Grace")),
            )
        )
        mock_get_client.return_value = mock_client
        result = await list_work_packages()
        assert "Assignee: Unassigned" in result
        assert "Assignee: Grace" in result
        assert "Unknown" not in result


def test_empty_formattable_custom_field_shows_a_dash():
    wp = _make_wp(custom_fields={"customField3": FORMATTABLE_EMPTY})
    form = _make_form({"customField3": "Notes"})
    result = format_work_package_detail(wp, form, [], [])
    assert "| Notes | customField3 | — |" in result


async def test_get_work_package_form_fails():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(return_value=_wp_payload())
        mock_client._request = AsyncMock(side_effect=Exception("form fetch failed"))
        mock_client.list_work_package_relations = AsyncMock(
            return_value=_relations_payload()
        )
        mock_client.get_work_package_activities = AsyncMock(
            return_value=_activities_payload()
        )
        mock_get_client.return_value = mock_client

        result = await get_work_package(929)

        assert "## WP #929:" in result
        assert "_Unavailable (fetch error)._" in result
        assert "blocks" in result  # relations still present


async def test_get_work_package_relations_fail():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(return_value=_wp_payload())
        mock_client._request = AsyncMock(return_value=_form_payload())
        mock_client.list_work_package_relations = AsyncMock(
            side_effect=Exception("relations failed")
        )
        mock_client.get_work_package_activities = AsyncMock(
            return_value=_activities_payload()
        )
        mock_get_client.return_value = mock_client

        result = await get_work_package(929)

        assert "## WP #929:" in result
        assert "### Relations\n_Unavailable (fetch error)._" in result


async def test_get_work_package_activities_fail():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(return_value=_wp_payload())
        mock_client._request = AsyncMock(return_value=_form_payload())
        mock_client.list_work_package_relations = AsyncMock(
            return_value=_relations_payload()
        )
        mock_client.get_work_package_activities = AsyncMock(
            side_effect=Exception("activities failed")
        )
        mock_get_client.return_value = mock_client

        result = await get_work_package(929)

        assert "## WP #929:" in result
        assert "### Activity\n_Unavailable (fetch error)._" in result


async def test_get_work_package_not_found():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package = AsyncMock(side_effect=Exception("404 Not Found"))
        mock_get_client.return_value = mock_client

        result = await get_work_package(9999)

        assert "❌" in result
        assert "9999" in result or "Not Found" in result


def _wp(idx: int) -> dict:
    return work_package(idx, f"WP {idx}", type_="Task", status="New", priority="Normal")


async def test_list_work_packages_two_page_traversal():
    # 23 items, page_size 20: page 1 → items 1-20, page 2 → items 21-23.
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()

        async def fake_get(*, offset, page_size, **_):
            all_items = [_wp(i) for i in range(1, 24)]
            page = all_items[offset : offset + page_size]
            return {"_embedded": {"elements": page}, "total": 23}

        mock_client.get_work_packages = AsyncMock(side_effect=fake_get)
        mock_get_client.return_value = mock_client

        page1 = await list_work_packages(offset=0, page_size=20)
        assert "Showing 1-20 of 23 total" in page1
        assert "offset=20" in page1  # advertises next page

        page2 = await list_work_packages(offset=20, page_size=20)
        assert "Showing 21-23 of 23 total" in page2
        # Last page: no start>end, and no bogus next-page suggestion.
        assert "Showing 21-20" not in page2
        assert "offset=40" not in page2


async def test_list_work_packages_rejects_non_multiple_offset():
    # offset=1 is not a page boundary: reject before any API call.
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_get_client.return_value = mock_client
        result = await list_work_packages(offset=1, page_size=20)
        assert "multiple of page_size" in result
        mock_client.get_work_packages.assert_not_called()


async def test_search_work_packages_rejects_non_multiple_offset():
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_get_client.return_value = mock_client
        result = await search_work_packages("anything", offset=1, page_size=20)
        assert "multiple of page_size" in result
        mock_client.get_work_packages.assert_not_called()


async def test_list_work_packages_footer_never_inverts_when_page_empty():
    # An offset past the end returns no rows: the footer must not claim "21-20".
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_packages = AsyncMock(
            return_value={"_embedded": {"elements": []}, "total": 23}
        )
        mock_get_client.return_value = mock_client

        result = await list_work_packages(offset=40, page_size=20)
        assert "Showing 41-40" not in result
        assert "No work packages found" in result


async def _update(fields: dict, response: dict | None = None):
    with patch("src.tools.work_packages.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.update_work_package = AsyncMock(
            return_value=response or {"id": 1, "subject": "s"}
        )
        mock_get_client.return_value = mock_client
        text = await update_work_package(
            UpdateWorkPackageInput(work_package_id=1, **fields)
        )
        return text, mock_client.update_work_package


@pytest.mark.parametrize(
    ("field", "client_key"),
    [
        ("description", "description"),
        ("assignee_id", "assignee_id"),
        ("version_id", "version_id"),
        ("start_date", "startDate"),
        ("due_date", "dueDate"),
        ("percentage_done", "percentage_done"),
    ],
)
async def test_update_sends_explicit_null_and_only_that_field(field, client_key):
    text, update = await _update({field: None})
    assert "updated successfully" in text
    update.assert_awaited_once_with(1, {client_key: None})


@pytest.mark.parametrize(
    "field", ["subject", "type_id", "status_id", "priority_id", "custom_fields"]
)
def test_update_refuses_null_for_field_that_cannot_be_cleared(field):
    with pytest.raises(ValidationError) as exc:
        UpdateWorkPackageInput(work_package_id=1, **{field: None})
    assert f"{field} cannot be null. Omit a field to keep its value" in str(exc.value)


@pytest.mark.parametrize(
    "fields", [{}, {"custom_fields": {}}, {"validate_status_transition": False}]
)
async def test_update_without_changes_reports_no_fields(fields):
    text, update = await _update(fields)
    assert "No fields provided to update" in text
    update.assert_not_awaited()


async def test_update_passes_values_under_client_keys():
    _, update = await _update(
        {
            "subject": "new",
            "status_id": 7,
            "start_date": "2026-03-02",
            "percentage_done": 0,
            "custom_fields": {"customField12": None},
            "validate_status_transition": False,
        }
    )
    update.assert_awaited_once_with(
        1,
        {
            "subject": "new",
            "status_id": 7,
            "startDate": "2026-03-02",
            "percentage_done": 0,
            "custom_fields": {"customField12": None},
            "validate_status_transition": False,
        },
    )


@pytest.mark.parametrize(
    ("percentage", "progress_lines"),
    [(None, []), (0, ["**Progress**: 0%"]), (40, ["**Progress**: 40%"])],
)
async def test_update_reports_progress_only_when_set(percentage, progress_lines):
    text, _ = await _update(
        {"subject": "s"}, {"id": 1, "subject": "s", "percentageDone": percentage}
    )
    assert "updated successfully" in text
    assert [x for x in text.splitlines() if "Progress" in x] == progress_lines


async def test_update_schema_does_not_advertise_null_as_default():
    async with Client(mcp) as mcp_client:
        tools = {tool.name: tool for tool in await mcp_client.list_tools()}
    schema = tools["update_work_package"].input_schema
    properties = schema["properties"]["input"]["properties"]
    assert [n for n, p in properties.items() if p.get("default", ...) is None] == []
    assert properties["validate_status_transition"]["default"] is True
