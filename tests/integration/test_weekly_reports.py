"""Integration tests: weekly report generation.

These tools are client-side computation over get_work_packages — no dedicated
endpoint. The integration test verifies the full pipeline runs against a real
instance without raising.
"""

import datetime
import time
from collections.abc import Awaitable, Callable, Iterator

import pytest

from src.client import OpenProjectClient
from src.tools.weekly_reports import (
    GenerateWeeklyReportInput,
    GetReportDataInput,
    generate_weekly_report,
    get_report_data,
)

pytestmark = pytest.mark.integration


async def test_get_report_data(project_id: int) -> None:
    today = datetime.date.today()
    week_start = (today - datetime.timedelta(days=today.weekday())).isoformat()
    week_end = today.isoformat()

    result = await get_report_data(
        GetReportDataInput(
            project_id=project_id,
            from_date=week_start,
            to_date=week_end,
        )
    )
    assert isinstance(result, str)
    assert len(result) > 0


async def test_generate_weekly_report(project_id: int) -> None:
    today = datetime.date.today()
    week_start = (today - datetime.timedelta(days=today.weekday())).isoformat()
    week_end = today.isoformat()

    result = await generate_weekly_report(
        GenerateWeeklyReportInput(
            project_id=project_id,
            from_date=week_start,
            to_date=week_end,
        )
    )
    assert isinstance(result, str)
    assert len(result) > 0


@pytest.fixture
def set_host_midnight(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[[datetime.datetime], None]]:
    """Return a function that gives the host a timezone with midnight at a moment."""

    def set_midnight(moment: datetime.datetime) -> None:
        utc = moment.astimezone(datetime.timezone.utc)
        monkeypatch.setenv("TZ", f"TST+{utc:%H:%M:%S}")
        time.tzset()

    yield set_midnight
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("seconds_after_midnight", "on_the_new_day"), [(2, True), (-2, False)]
)
async def test_report_borders_agree_with_the_server(
    client: OpenProjectClient,
    fresh_wp: int,
    project_id: int,
    call_tool: Callable[..., Awaitable[str]],
    set_host_midnight: Callable[[datetime.datetime], None],
    seconds_after_midnight: int,
    on_the_new_day: bool,
) -> None:
    wp = await client.get_work_package(fresh_wp)
    created = datetime.datetime.fromisoformat(wp["createdAt"].replace("Z", "+00:00"))
    midnight = created - datetime.timedelta(seconds=seconds_after_midnight)
    set_host_midnight(midnight)
    new_day = midnight.astimezone().date()
    old_day = new_day - datetime.timedelta(days=1)

    async def covers(first: datetime.date, last: datetime.date) -> bool:
        report = await call_tool(
            "generate_weekly_report",
            input={
                "project_id": project_id,
                "from_date": first.isoformat(),
                "to_date": last.isoformat(),
            },
        )
        assert "❌" not in report
        return f"#{fresh_wp}]" in report

    week = datetime.timedelta(days=6)
    assert await covers(new_day, new_day + week) is on_the_new_day
    assert await covers(old_day - week, old_day) is not on_the_new_day


async def test_report_shows_the_relations_of_its_work(
    client: OpenProjectClient,
    fresh_wp: int,
    project_id: int,
    wp_type_id: int,
    call_tool: Callable[..., Awaitable[str]],
) -> None:
    other = await client.create_work_package(
        {"project": project_id, "subject": "report-blocker", "type": wp_type_id}
    )
    try:
        await client.create_work_package_relation(
            {"from_id": other["id"], "to_id": fresh_wp, "type": "blocks"}
        )
        today = datetime.date.today().isoformat()
        report = await call_tool(
            "generate_weekly_report",
            input={"project_id": project_id, "from_date": today, "to_date": today},
        )
        assert f"**#{other['id']}: report-blocker**" in report
        assert f"- blocks #{fresh_wp}: " in report
    finally:
        await client.delete_work_package(other["id"])
