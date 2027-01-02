"""Integration tests: what the work-package filter parameters select."""

import datetime
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
import pytest_asyncio

from src.client import OpenProjectClient
from src.utils import dates
from tests.integration.conftest import extract_elements

pytestmark = pytest.mark.integration

CallTool = Callable[..., Awaitable[str]]


def _day(offset: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset)).isoformat()


@pytest_asyncio.fixture
async def due_wps(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> AsyncIterator[dict[int, int]]:
    """Work packages due yesterday, today and tomorrow, keyed by day offset."""
    created: dict[int, int] = {}
    try:
        for offset in (-1, 0, 1):
            wp = await client._request(
                "POST",
                f"/projects/{project_id}/work_packages",
                {
                    "subject": "filter-test-due",
                    "startDate": _day(offset),
                    "dueDate": _day(offset),
                    "ignoreNonWorkingDays": True,
                    "_links": {"type": {"href": f"/api/v3/types/{wp_type_id}"}},
                },
            )
            created[offset] = wp["id"]
        yield created
    finally:
        for wp_id in created.values():
            await client.delete_work_package(wp_id)


@pytest.mark.parametrize(
    "shape",
    [
        lambda wp_type: [wp_type],
        lambda wp_type: wp_type,
        lambda wp_type: str(wp_type),
        lambda wp_type: f"[{wp_type}]",
    ],
    ids=["list", "integer", "string", "json-string"],
)
async def test_type_ids_select_only_that_type(
    client: OpenProjectClient,
    call_tool: CallTool,
    project_id: int,
    wp_type_id: int,
    fresh_wp: int,
    shape: Callable[[int], object],
) -> None:
    types = extract_elements(await client.get_types(project_id))
    other_type = next(t["id"] for t in types if t["id"] != wp_type_id)

    async def ids_of(wp_type: int) -> str:
        return await call_tool(
            "list_work_packages",
            project_id=project_id,
            type_ids=shape(wp_type),
            page_size=100,
        )

    assert f"#{fresh_wp}:" in await ids_of(wp_type_id)
    other = await ids_of(other_type)
    assert "❌" not in other
    assert f"#{fresh_wp}:" not in other


async def test_two_type_ids_select_both_types(
    client: OpenProjectClient,
    call_tool: CallTool,
    project_id: int,
    wp_type_id: int,
    fresh_wp: int,
) -> None:
    types = extract_elements(await client.get_types(project_id))
    other_type = next(t["id"] for t in types if t["id"] != wp_type_id)
    for value in ([other_type, wp_type_id], f"{other_type},{wp_type_id}"):
        result = await call_tool(
            "list_work_packages", project_id=project_id, type_ids=value, page_size=100
        )
        assert f"#{fresh_wp}:" in result


async def test_unusable_type_ids_are_refused(
    call_tool: CallTool, project_id: int
) -> None:
    result = await call_tool(
        "list_work_packages", project_id=project_id, type_ids="foo"
    )
    assert "type_ids must be a list of integers" in result
    assert 'Got: "foo".' in result


async def test_unknown_type_id_error_shows_the_filters_and_the_shape(
    call_tool: CallTool, project_id: int
) -> None:
    result = await call_tool(
        "list_work_packages", project_id=project_id, type_ids=[999999999]
    )
    assert "Type filter has invalid values." in result
    assert '{"type": {"operator": "=", "values": ["999999999"]}}' in result
    assert "Parameters that end in _ids take a list of integers" in result


async def test_two_refused_filters_show_the_filters_and_the_shape(
    call_tool: CallTool, project_id: int
) -> None:
    result = await call_tool(
        "list_work_packages",
        project_id=project_id,
        type_ids=[999999999],
        version_ids=[999999999],
    )
    assert "Type filter has invalid values." in result
    assert "Version filter has invalid values." in result
    assert "Filters sent:" in result


@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (datetime.timedelta(hours=23, minutes=59), True),
        (datetime.timedelta(hours=24, minutes=1), False),
    ],
)
async def test_created_recently_counts_days_of_24_hours(
    client: OpenProjectClient,
    call_tool: CallTool,
    monkeypatch: pytest.MonkeyPatch,
    project_id: int,
    fresh_wp: int,
    age: datetime.timedelta,
    expected: bool,
) -> None:
    wp = await client.get_work_package(fresh_wp)
    created = datetime.datetime.fromisoformat(wp["createdAt"].replace("Z", "+00:00"))
    monkeypatch.setattr(dates, "now", lambda: created + age)

    result = await call_tool(
        "list_work_packages_created_recently",
        days=1,
        project_id=project_id,
        page_size=100,
    )

    assert "❌" not in result
    assert (f"#{fresh_wp}:" in result) is expected


async def test_high_priority_selects_only_priorities_above_the_default(
    client: OpenProjectClient, call_tool: CallTool, project_id: int, wp_type_id: int
) -> None:
    priorities = extract_elements(await client.get_priorities())
    default = next(p for p in priorities if p["isDefault"])
    above = [
        p for p in priorities if p["isActive"] and p["position"] > default["position"]
    ]
    if not above:
        pytest.skip("No active priority above the default one on this instance")

    created: dict[int, int] = {}
    try:
        for priority in (default, above[0]):
            wp = await client.create_work_package(
                {
                    "project": project_id,
                    "subject": "filter-test-priority",
                    "type": wp_type_id,
                    "priority_id": priority["id"],
                }
            )
            created[priority["id"]] = wp["id"]

        result = await call_tool(
            "list_high_priority_work_packages", project_id=project_id, page_size=100
        )

        assert f"#{created[above[0]['id']]}:" in result
        assert f"#{created[default['id']]}:" not in result
    finally:
        for wp_id in created.values():
            await client.delete_work_package(wp_id)


@pytest.mark.parametrize("param", ["created_after", "updated_after"])
async def test_after_date_is_inclusive_and_excludes_earlier_work(
    client: OpenProjectClient,
    call_tool: CallTool,
    project_id: int,
    fresh_wp: int,
    param: str,
) -> None:
    wp = await client.get_work_package(fresh_wp)
    stamp = wp["createdAt" if param == "created_after" else "updatedAt"]
    day = datetime.date.fromisoformat(stamp[:10])
    next_day = (day + datetime.timedelta(days=1)).isoformat()

    async def after(date: str) -> str:
        return await call_tool(
            "list_work_packages",
            project_id=project_id,
            page_size=100,
            **{param: date},
        )

    assert f"#{fresh_wp}:" in await after(day.isoformat())
    later = await after(next_day)
    assert "❌" not in later
    assert f"#{fresh_wp}:" not in later


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("list_overdue_work_packages", {}, {-1}),
        ("list_work_packages", {"overdue_only": True}, {-1}),
        ("list_work_packages_due_soon", {"days": 1}, {0, 1}),
        ("list_work_packages", {"due_before": _day(0)}, {-1, 0}),
        ("list_work_packages", {"due_after": _day(0)}, {0, 1}),
        ("list_work_packages", {"due_after": _day(0), "due_before": _day(0)}, {0}),
        ("list_work_packages", {"due_after": _day(-1), "due_before": _day(0)}, {-1, 0}),
    ],
)
async def test_due_date_filters_select_the_documented_days(
    call_tool: CallTool,
    project_id: int,
    due_wps: dict[int, int],
    tool: str,
    arguments: dict,
    expected: set[int],
) -> None:
    result = await call_tool(tool, project_id=project_id, page_size=100, **arguments)

    found = {offset for offset, wp_id in due_wps.items() if f"#{wp_id}:" in result}
    assert found == expected, result
