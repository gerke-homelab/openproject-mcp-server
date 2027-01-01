"""Unit tests for the dates that the tools accept and the ranges that they send."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from src import server
from src.utils import dates

EMPTY = {"_embedded": {"elements": []}, "total": 0}
NEW_YORK_EVENING = datetime(
    2026, 1, 15, 22, 30, tzinfo=timezone(timedelta(hours=-5), "EST")
)

DATE_PARAMS = [
    ("list_work_packages", None, "due_before"),
    ("list_work_packages", None, "due_after"),
    ("list_work_packages", None, "created_after"),
    ("list_work_packages", None, "updated_after"),
    ("list_time_entries", None, "from_date"),
    ("list_time_entries", None, "to_date"),
    (
        "create_work_package",
        {"project_id": 1, "subject": "s", "type_id": 1},
        "start_date",
    ),
    (
        "create_work_package",
        {"project_id": 1, "subject": "s", "type_id": 1},
        "due_date",
    ),
    ("update_work_package", {"work_package_id": 1}, "start_date"),
    ("update_work_package", {"work_package_id": 1}, "due_date"),
    ("create_version", {"project_id": 1, "name": "v"}, "start_date"),
    ("create_version", {"project_id": 1, "name": "v"}, "due_date"),
    ("update_version", {"version_id": 1}, "start_date"),
    ("update_version", {"version_id": 1}, "due_date"),
    (
        "create_time_entry",
        {"work_package_id": 1, "hours": 1, "activity_id": 1},
        "spent_on",
    ),
    ("update_time_entry", {"time_entry_id": 1}, "spent_on"),
    ("generate_weekly_report", {"project_id": 1, "to_date": "2026-01-31"}, "from_date"),
    ("generate_weekly_report", {"project_id": 1, "from_date": "2026-01-01"}, "to_date"),
    ("get_report_data", {"project_id": 1, "to_date": "2026-01-31"}, "from_date"),
    ("get_report_data", {"project_id": 1, "from_date": "2026-01-01"}, "to_date"),
]


@pytest.fixture
def op_client(monkeypatch):
    mock = AsyncMock()
    mock.get_work_packages.return_value = EMPTY
    mock.get_time_entries.return_value = EMPTY
    monkeypatch.setattr(server, "_client", mock)
    return mock


@pytest.fixture
def new_york_evening(monkeypatch):
    monkeypatch.setattr(dates, "now", lambda: NEW_YORK_EVENING)


async def _call(tool: str, arguments: dict) -> str:
    async with Client(server.mcp) as mcp_client:
        return (await mcp_client.call_tool(tool, arguments)).content[0].text


async def _sent(op_client, tool: str, **arguments) -> list[dict]:
    assert "❌" not in await _call(tool, arguments)
    return json.loads(op_client.get_work_packages.await_args.kwargs["filters"])


def test_today_is_the_date_of_the_shared_clock(new_york_evening):
    assert dates.today().isoformat() == "2026-01-15"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("list_overdue_work_packages", {}),
        ("list_work_packages", {"overdue_only": True}),
    ],
)
async def test_overdue_ends_yesterday(op_client, new_york_evening, tool, arguments):
    filters = await _sent(op_client, tool, **arguments)

    assert {"dueDate": {"operator": "<>d", "values": ["", "2026-01-14"]}} in filters


async def test_due_soon_starts_today(op_client, new_york_evening):
    filters = await _sent(op_client, "list_work_packages_due_soon", days=1)

    expected = {"operator": "<>d", "values": ["2026-01-15", "2026-01-16"]}
    assert {"dueDate": expected} in filters


async def test_created_recently_starts_n_times_24_hours_ago(
    op_client, new_york_evening
):
    filters = await _sent(op_client, "list_work_packages_created_recently", days=1)

    expected = {"operator": "<>d", "values": ["2026-01-15T03:30:00Z", ""]}
    assert {"createdAt": expected} in filters


async def test_weekly_report_uses_the_week_of_the_shared_clock(op_client, monkeypatch):
    sunday_evening = datetime(2026, 1, 18, 22, 30, tzinfo=timezone(timedelta(hours=-5)))
    monkeypatch.setattr(dates, "now", lambda: sunday_evening)
    op_client.get_memberships.return_value = EMPTY
    op_client.get_project.return_value = {"id": 1, "name": "P"}

    await _call("generate_this_week_report", {"project_id": 1})

    filters = json.loads(op_client.get_time_entries.await_args.kwargs["filters"])
    expected = {"operator": "<>d", "values": ["2026-01-12", "2026-01-18"]}
    assert {"spentOn": expected} in filters


async def test_due_range_runs_from_due_after_to_due_before(op_client):
    filters = await _sent(
        op_client, "list_work_packages", due_after="2026-01-10", due_before="2026-01-20"
    )

    expected = {"operator": "<>d", "values": ["2026-01-10", "2026-01-20"]}
    assert {"dueDate": expected} in filters


@pytest.mark.parametrize(
    ("arguments", "values"),
    [
        (
            {"from_date": "2026-01-01", "to_date": "2026-01-31"},
            ["2026-01-01", "2026-01-31"],
        ),
        ({"from_date": "2026-01-01"}, ["2026-01-01", ""]),
        ({"to_date": "2026-01-31"}, ["", "2026-01-31"]),
    ],
)
async def test_time_entry_dates_use_one_range_filter(op_client, arguments, values):
    await _call("list_time_entries", arguments)

    filters = json.loads(op_client.get_time_entries.await_args.args[0])
    assert filters == [{"spent_on": {"operator": "<>d", "values": values}}]


@pytest.mark.parametrize(("tool", "model", "param"), DATE_PARAMS)
@pytest.mark.parametrize(
    "value", ["02/01/2027", "2027-1-2", "20270102", "2026-02-30", "tomorrow", ""]
)
async def test_date_parameter_refuses_other_formats_before_any_request(
    op_client, tool, model, param, value
):
    arguments = {param: value}
    if model is not None:
        arguments = {"input": {**model, **arguments}}

    with pytest.raises(ToolError) as exc:
        await _call(tool, arguments)

    assert param in str(exc.value)
    assert f'must be a date as YYYY-MM-DD. Got: "{value}"' in str(exc.value)
    assert op_client.mock_calls == []


async def test_every_date_parameter_is_covered():
    async with Client(server.mcp) as mcp_client:
        tools = await mcp_client.list_tools()

    def parameters(schema: dict) -> dict:
        properties = schema["properties"]
        return (
            properties["input"]["properties"] if "input" in properties else properties
        )

    found = {
        (tool.name, param)
        for tool in tools
        for param, schema in parameters(tool.inputSchema).items()
        if "YYYY-MM-DD" in schema.get("description", "")
    }
    assert found == {(tool, param) for tool, _, param in DATE_PARAMS}
