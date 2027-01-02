"""Integration tests: time entries.

GET /time_entries/activities returns 404 on OpenProject 17.5.x — the endpoint
was not exposed in this API version. Time entries themselves work fine;
activity is an optional field. Tests run without the module marker since
the /time_entries collection endpoint is available regardless of the module.
"""

import datetime
import json
from collections.abc import Awaitable, Callable

import pytest

from src.client import OpenProjectClient
from tests.integration.conftest import find_page

pytestmark = pytest.mark.integration


async def test_time_entry_lifecycle(
    client: OpenProjectClient,
    fresh_wp: int,
    project_id: int,
) -> None:
    today = datetime.date.today().isoformat()

    # activity_id is optional — the /time_entries/activities endpoint does not
    # exist in OpenProject 17.5.x so we omit it rather than hard-fail.
    created = await client.create_time_entry(
        {
            "work_package_id": fresh_wp,
            "hours": 1.5,
            "spent_on": today,
        }
    )
    e_id = created.get("id")
    assert e_id, f"No id in created time entry: {created}"

    try:
        filters = json.dumps(
            [{"project": {"operator": "=", "values": [str(project_id)]}}]
        )
        result = await client.get_time_entries(filters=filters)
        ids = [e["id"] for e in result.get("_embedded", {}).get("elements", [])]
        assert e_id in ids, f"Created time entry {e_id} not in list: {ids}"

        updated = await client.update_time_entry(e_id, {"hours": 2.0})
        assert updated.get("id") == e_id
    finally:
        ok = await client.delete_time_entry(e_id)
        assert ok


async def test_list_time_entry_activities(client: OpenProjectClient) -> None:
    """GET /time_entries/activities — skips gracefully on OpenProject < 14.x."""
    try:
        result = await client.get_time_entry_activities()
    except Exception as e:
        if "404" in str(e):
            pytest.skip(
                "GET /time_entries/activities not available on this OpenProject version "
                "(added in a later API version; not present in 17.5.x)"
            )
        raise
    activities = result.get("_embedded", {}).get("elements", [])
    if not activities:
        pytest.skip(
            "No time entry activities configured — create one in "
            "Administration → Time and costs → Activities"
        )
    assert all("id" in a and "name" in a for a in activities)


async def test_time_entry_tools_show_targets_and_hours(
    client: OpenProjectClient, fresh_wp: int, project_id: int, current_user_id: int
) -> None:
    from src.tools.time_entries import (
        UpdateTimeEntryInput,
        list_time_entries,
        update_time_entry,
    )
    from src.tools.weekly_reports import GetReportDataInput, get_report_data

    today = datetime.date.today().isoformat()
    name = (await client.get_user(current_user_id))["name"]
    created = await client.create_time_entry(
        {"work_package_id": fresh_wp, "hours": 1.5, "spent_on": today}
    )
    try:
        heading = f"**Time Entry #{created['id']}**"
        page = await find_page(list_time_entries, heading, user_id=current_user_id)
        listed = page.split(heading, 1)[1].split("**Time Entry #", 1)[0]
        assert "Hours: 1.5" in listed
        assert f"Work Package: #{fresh_wp}: integration-test-scratch" in listed
        assert f"User: {name}" in listed

        updated = await update_time_entry(
            UpdateTimeEntryInput(time_entry_id=created["id"], hours=2.25)
        )
        assert "**Hours**: 2.25" in updated

        report = json.loads(
            await get_report_data(
                GetReportDataInput(
                    project_id=project_id, from_date=today, to_date=today
                )
            )
        )
        assert report["data"]["metrics"]["total_hours"] >= 2.25
    finally:
        assert await client.delete_time_entry(created["id"])


@pytest.mark.parametrize(
    ("from_offset", "to_offset", "expected"),
    [
        (0, None, True),
        (1, None, False),
        (None, 0, True),
        (None, -1, False),
        (0, 0, True),
        (-2, -1, False),
    ],
)
async def test_list_time_entries_by_date(
    client: OpenProjectClient,
    call_tool: Callable[..., Awaitable[str]],
    fresh_wp: int,
    from_offset: int | None,
    to_offset: int | None,
    expected: bool,
) -> None:
    today = datetime.date.today()
    entry = await client.create_time_entry(
        {"work_package_id": fresh_wp, "hours": 1.5, "spent_on": today.isoformat()}
    )
    try:
        dates = {
            name: (today + datetime.timedelta(days=offset)).isoformat()
            for name, offset in (("from_date", from_offset), ("to_date", to_offset))
            if offset is not None
        }
        result = await call_tool("list_time_entries", page_size=100, **dates)
        assert "❌" not in result
        assert (f"#{entry['id']}**" in result) is expected
    finally:
        await client.delete_time_entry(entry["id"])


async def test_refused_time_entry_query_shows_the_filters(
    call_tool: Callable[..., Awaitable[str]],
) -> None:
    result = await call_tool("list_time_entries", user_id=999999999)

    assert "User filter has invalid values." in result
    assert '{"user": {"operator": "=", "values": ["999999999"]}}' in result


async def test_list_time_entries_of_one_work_package(
    client: OpenProjectClient,
    call_tool: Callable[..., Awaitable[str]],
    project_id: int,
    wp_type_id: int,
    fresh_wp: int,
) -> None:
    other = await client.create_work_package(
        {"project": project_id, "subject": "time-entry-other", "type": wp_type_id}
    )
    try:
        entry = await client.create_time_entry(
            {
                "work_package_id": fresh_wp,
                "hours": 1.5,
                "spent_on": datetime.date.today().isoformat(),
            }
        )
        try:
            own = await call_tool("list_time_entries", work_package_id=fresh_wp)
            assert f"#{entry['id']}**" in own
            assert "**Total Hours**: 1.5 (all 1 matching entries)" in own

            second = await client.create_time_entry(
                {
                    "work_package_id": fresh_wp,
                    "hours": 2,
                    "spent_on": datetime.date.today().isoformat(),
                }
            )
            try:
                paged = await call_tool(
                    "list_time_entries", work_package_id=fresh_wp, page_size=1
                )
                assert "Showing 1-1 of 2 total" in paged
                assert "**Total Hours**: 3.5 (all 2 matching entries)" in paged
            finally:
                await client.delete_time_entry(second["id"])

            unrelated = await call_tool(
                "list_time_entries", work_package_id=other["id"]
            )
            assert unrelated == "No time entries found."
        finally:
            await client.delete_time_entry(entry["id"])
    finally:
        await client.delete_work_package(other["id"])
