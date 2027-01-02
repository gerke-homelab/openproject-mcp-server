"""The list tools ask OpenProject only for the fields that they print."""

import asyncio
import itertools
import json
import re
from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import Any
from urllib.parse import parse_qs

import pytest
from aiohttp import web
from tool_failure import failure

from src import server
from src.client import OpenProjectAPIError, OpenProjectClient, OpenProjectError
from src.tools.hierarchy import list_work_package_children
from src.tools.work_packages import (
    list_high_priority_work_packages,
    list_overdue_work_packages,
    list_unassigned_work_packages,
    list_work_packages,
    list_work_packages_created_recently,
    list_work_packages_due_soon,
    list_work_packages_nearly_complete,
    search_work_packages,
)
from src.utils import list_fields
from src.utils.formatting import format_work_package_detail
from tests.unit.test_client_retry import _FakeResponse, _FakeSession

PAGE = 20
PRIORITIES: list[dict[str, Any]] = [
    {"id": 7, "name": "Low", "position": 1, "isActive": True},
    {"id": 8, "name": "Normal", "position": 2, "isActive": True, "isDefault": True},
    {"id": 9, "name": "High", "position": 3, "isActive": True},
    {"id": 10, "name": "Immediate", "position": 4, "isActive": True},
]
STATUSES: list[dict[str, Any]] = [
    {"id": 1, "name": "New", "isClosed": False},
    {"id": 7, "name": "In progress", "isClosed": False},
    {"id": 14, "name": "Rejected", "isClosed": True},
    {"id": 12, "name": "Closed", "isClosed": True},
    {"id": 15, "name": "Blocked", "isClosed": False},
    {"id": 16, "name": "Not done", "isClosed": False},
]
COLLECTION_FIELDS = {"total", "count", "pageSize", "offset"}
LINKS = {"status", "type", "assignee", "project", "author", "responsible"}
PROPERTIES = {"id", "subject", "startDate", "dueDate", "date"}


def _status_link(status: dict[str, Any]) -> dict[str, str]:
    return {"href": f"/api/v3/statuses/{status['id']}", "title": status["name"]}


def _priority_link(priority: dict[str, Any]) -> dict[str, str]:
    return {
        "href": f"/api/v3/priorities/{priority['id']}",
        "title": priority["name"],
    }


def _work_package(number: int) -> dict[str, Any]:
    dates = {"startDate": None, "dueDate": f"2026-01-{number % 28 + 1:02}"}
    if number % 7 == 0:
        dates = {"date": "2026-02-01"}
    return {
        "id": number,
        "subject": f"Subject {number} é & <b>",
        "description": {"raw": "long text"},
        "percentageDone": number % 100,
        "createdAt": f"2026-03-01T10:00:{(number * 37) % 60:02}.000Z",
        **dates,
        "_links": {
            "status": _status_link(STATUSES[number % len(STATUSES)]),
            "type": {"title": "Milestone" if number % 7 == 0 else "Task"},
            "assignee": {"title": "Ann"} if number % 3 else {"href": None},
            "priority": _priority_link(PRIORITIES[number % len(PRIORITIES)]),
        },
    }


def _sort_key(field: str) -> Callable[[dict[str, Any]], Any]:
    if field == "dueDate":
        return lambda row: row.get("dueDate") or row["date"]
    return lambda row: row[field]


class FakeOpenProject:
    """Answers work package queries with and without ``select``."""

    def __init__(self, count: int = 2 * PAGE + 5):
        self.rows = [_work_package(number) for number in range(1, count + 1)]
        self.priorities = PRIORITIES
        self.statuses = STATUSES
        self.max_page_size = 1000
        self.ignores_select = False
        self.errors: list[tuple[str, int, str]] = []
        self.side_queries = itertools.count(1)
        self.on_side_query = lambda number: None
        self.hold: Callable[[str], Awaitable[None]] | None = None
        self.requests: list[str] = []
        self.running = self.most_running = 0
        self.client = OpenProjectClient("https://op.test", "secret-key")
        self.client._request = self._request  # type: ignore[method-assign]

    def refuse(self, part: str, status: int, text: str) -> None:
        self.errors.append((part, status, text))

    @property
    def lists(self) -> list[str]:
        return [r for r in self.requests if "work_packages" in r]

    @property
    def full_lists(self) -> list[str]:
        return [r for r in self.lists if "select=" not in r and "groupBy" not in r]

    def set_priority(self, number: int, priority: int) -> None:
        self.rows[number - 1]["_links"]["priority"] = _priority_link(
            self.priorities[priority]
        )

    async def _request(
        self, method: str, endpoint: str, data: dict | None = None
    ) -> dict:
        self.requests.append(endpoint)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        await asyncio.sleep(0.001)
        if self.hold:
            await self.hold(endpoint)
        self.running -= 1
        for part, status, text in self.errors:
            if part in endpoint:
                if status == 429:
                    raise OpenProjectError(f"API Error 429: {text}")
                raise OpenProjectAPIError(f"API Error {status}: {text}", text, status)
        if endpoint == "/priorities":
            return {"_embedded": {"elements": deepcopy(self.priorities)}}
        if endpoint == "/statuses":
            return {"_embedded": {"elements": deepcopy(self.statuses)}}
        return self._work_packages(parse_qs(endpoint.partition("?")[2]))

    def _rank(self, row: dict[str, Any]) -> int:
        href = row["_links"]["priority"]["href"]
        return next(
            -p["position"]
            for p in self.priorities
            if href == f"/api/v3/priorities/{p['id']}"
        )

    def _groups(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        links = [row["_links"]["priority"] for row in sorted(rows, key=self._rank)]
        unique = {link["href"]: link for link in links}
        return [
            {
                "value": link["title"],
                "count": links.count(link),
                "_links": {"valueLink": [{"href": link["href"]}]},
            }
            for link in unique.values()
        ]

    def _work_packages(self, query: dict[str, list[str]]) -> dict:
        size = min(int(query["pageSize"][0]), self.max_page_size)
        if "groupBy" in query:
            self.on_side_query(next(self.side_queries))
        rows = self.rows
        for condition in json.loads(query.get("filters", ["[]"])[0]):
            if "id" in condition:
                ids = condition["id"]["values"]
                rows = [row for row in rows if str(row["id"]) in ids]
            if "priority" in condition:
                hrefs = {
                    f"/api/v3/priorities/{value}"
                    for value in condition["priority"]["values"]
                }
                rows = [r for r in rows if r["_links"]["priority"]["href"] in hrefs]
        for field, direction in reversed(json.loads(query.get("sortBy", ["[]"])[0])):
            rows = sorted(rows, key=_sort_key(field), reverse=direction == "desc")
        if "groupBy" in query:
            rows = sorted(rows, key=self._rank)
        page = int(query["offset"][0])
        shown = deepcopy(rows[(page - 1) * size : page * size])
        answer: dict[str, Any] = {
            "total": len(rows),
            "count": len(shown),
            "pageSize": size,
            "offset": page,
        }
        if "select" in query and not self.ignores_select:
            fields = query["select"][0].split(",")
            assert {f for f in fields if "/" not in f} <= COLLECTION_FIELDS
            names = {f.partition("/")[2] for f in fields if "/" in f}
            assert names <= LINKS | PROPERTIES
            shown = [self._limited(row, names) for row in shown]
        elif "groupBy" in query:
            answer["groups"] = self._groups(rows)
        return {**answer, "_embedded": {"elements": shown}}

    @staticmethod
    def _limited(row: dict[str, Any], names: set[str]) -> dict[str, Any]:
        limited = {name: row[name] for name in names & PROPERTIES if name in row}
        if links := names & LINKS:
            limited["_links"] = {k: v for k, v in row["_links"].items() if k in links}
        return limited


@pytest.fixture
def api(monkeypatch):
    fake = FakeOpenProject()
    monkeypatch.setattr(server, "_client", fake.client)
    return fake


LIST_TOOLS = [
    pytest.param(list_work_packages, {"project_id": 3}, id="list"),
    pytest.param(
        list_work_packages, {"active_only": False, "offset": PAGE}, id="page-2"
    ),
    pytest.param(search_work_packages, {"query": "x"}, id="search"),
    pytest.param(list_overdue_work_packages, {}, id="overdue"),
    pytest.param(list_work_packages_due_soon, {}, id="due-soon"),
    pytest.param(list_unassigned_work_packages, {}, id="unassigned"),
    pytest.param(list_work_packages_created_recently, {}, id="created"),
    pytest.param(list_high_priority_work_packages, {}, id="high"),
    pytest.param(list_work_packages, {"priority_ids": [7, 10]}, id="two-priorities"),
    pytest.param(list_work_packages, {"priority_ids": [9]}, id="one-priority"),
    pytest.param(list_work_package_children, {"work_package_id": 1}, id="children"),
]


async def _text_from_full_rows(tool, arguments) -> str:
    fake = FakeOpenProject()
    fake.ignores_select = True
    current = server._client
    server._client = fake.client
    try:
        return await tool(**arguments)
    finally:
        server._client = current


@pytest.mark.parametrize(("tool", "arguments"), LIST_TOOLS)
async def test_limited_rows_give_the_text_of_full_rows(api, tool, arguments):
    arguments = {**arguments, "page_size": PAGE}

    text = await tool(**arguments)

    assert text == await _text_from_full_rows(tool, arguments)
    assert "###" in text
    assert "Priority:" in text
    assert api.full_lists == []


@pytest.mark.parametrize(("tool", "arguments"), LIST_TOOLS)
async def test_a_long_result_gives_the_same_text(api, monkeypatch, tool, arguments):
    monkeypatch.setattr(list_fields, "_MAX_ROWS", PAGE)
    arguments = {**arguments, "page_size": PAGE}

    assert await tool(**arguments) == await _text_from_full_rows(tool, arguments)
    assert api.full_lists == []


@pytest.mark.parametrize("maximum", [7, PAGE])
async def test_a_low_server_maximum_gives_the_same_text(api, maximum):
    api.max_page_size = maximum

    text = await list_work_packages(page_size=PAGE)

    assert text == await _text_from_full_rows(list_work_packages, {"page_size": PAGE})


@pytest.mark.parametrize("status", [400, 403])
@pytest.mark.parametrize(("tool", "arguments"), LIST_TOOLS)
async def test_a_refused_select_gives_the_list_from_full_rows(
    api, tool, arguments, status
):
    api.refuse("select=total,count", status, "<html>Bad Request</html>")
    arguments = {**arguments, "page_size": PAGE}

    assert await tool(**arguments) == await _text_from_full_rows(tool, arguments)
    assert len(api.full_lists) == 1


@pytest.mark.parametrize("kind", ["InvalidSignal", "InvalidQuery"])
async def test_an_http_400_for_the_fields_is_followed_by_a_full_request(
    monkeypatch, kind
):
    refusal = {"errorIdentifier": f"urn:openproject-org:api:v3:errors:{kind}"}
    full = {"total": 1, "pageSize": 1000, "_embedded": {"elements": [{"id": 1}]}}
    session = _FakeSession([_FakeResponse(400, refusal), _FakeResponse(200, full)])
    monkeypatch.setattr("aiohttp.ClientSession", lambda *a, **k: session)
    client = OpenProjectClient("https://op.test", "secret-key")

    result = await client.get_selected("/work_packages", ("id",), "[]")

    assert result["_embedded"]["elements"] == [{"id": 1}]
    assert ["select=" in call["url"] for call in session.calls] == [True, False]


@pytest.mark.parametrize("failing", ["desc", "pageSize=0", "groupBy"])
@pytest.mark.parametrize("status", [400, 404, 429])
async def test_a_failed_side_query_gives_the_list_from_full_rows(api, failing, status):
    api.refuse(failing, status, "no")

    text = await list_work_packages(page_size=PAGE)

    assert text == await _text_from_full_rows(list_work_packages, {"page_size": PAGE})
    assert len(api.full_lists) == 1


async def test_a_refused_filter_gives_the_error_of_the_full_request(api):
    text = "urn:openproject-org:api:v3:errors:InvalidQuery: Type filter has invalid values."
    api.refuse("filters=", 400, text)

    result = await failure(list_work_packages(type_ids=[999], page_size=PAGE))

    assert "API Error 400" in result
    assert "Type filter has invalid values." in result
    assert "Filters sent:" in result


@pytest.mark.parametrize("status", [401, 404, 429])
async def test_other_errors_are_reported_without_a_second_list_request(api, status):
    api.refuse("work_packages", status, "no")

    result = await failure(list_work_packages(page_size=PAGE))

    assert f"API Error {status}: no" in result
    assert api.full_lists == []


async def test_a_busy_server_gets_one_attempt_for_each_side_query(monkeypatch):
    session = _FakeSession([_FakeResponse(429, {}) for _ in range(20)])
    monkeypatch.setattr("aiohttp.ClientSession", lambda *a, **k: session)
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0)
    client = OpenProjectClient("https://op.test", "secret-key")

    with pytest.raises(Exception, match="API Error 429"):
        await client.get_work_packages(page_size=PAGE, list_fields_only=True)

    assert len(session.calls) <= OpenProjectClient._MAX_RETRIES + 3


REPEATED_FOR_THE_PAGE = "%22id%22%3A%20%7B"


@pytest.mark.parametrize("max_rows, hanging", [(1000, ""), (30, REPEATED_FOR_THE_PAGE)])
async def test_hanging_side_queries_give_the_list_from_full_rows(
    api, monkeypatch, max_rows, hanging
):
    expected = await _text_from_full_rows(list_work_packages, {"project_id": 3})
    monkeypatch.setattr(list_fields, "_MAX_ROWS", max_rows)
    monkeypatch.setattr(list_fields, "_SIDE_DATA_SECONDS", 0.1)
    cancelled = []

    async def hold(endpoint: str) -> None:
        if "groupBy" in endpoint and hanging in endpoint:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(endpoint)

    api.hold = hold
    text = await asyncio.wait_for(list_work_packages(project_id=3), 10)

    assert text == expected
    assert len(api.full_lists) == 1
    assert len(cancelled) == 3


async def test_both_reads_of_the_side_data_share_one_time_limit(api, monkeypatch):
    monkeypatch.setattr(list_fields, "_MAX_ROWS", 30)
    monkeypatch.setattr(list_fields, "_SIDE_DATA_SECONDS", 0.5)

    async def hold(endpoint: str) -> None:
        if "groupBy" in endpoint:
            await asyncio.sleep(0.3)

    api.hold = hold
    await list_work_packages(project_id=3)

    assert len([r for r in api.lists if REPEATED_FOR_THE_PAGE in r]) == 3
    assert len(api.full_lists) == 1


async def test_a_slow_page_leaves_the_side_data_its_whole_time(api, monkeypatch):
    monkeypatch.setattr(list_fields, "_SIDE_DATA_SECONDS", 0.5)
    page_arrived = asyncio.Event()

    async def hold(endpoint: str) -> None:
        if "groupBy" in endpoint:
            await page_arrived.wait()
            await asyncio.sleep(0.01)
        else:
            await asyncio.sleep(0.7)
            page_arrived.set()

    api.hold = hold
    await list_work_packages(project_id=3)

    assert api.full_lists == []


async def test_a_cancelled_call_does_not_read_the_full_rows(api):
    holding = asyncio.Event()

    async def hold(endpoint: str) -> None:
        if "groupBy" in endpoint:
            holding.set()
            await asyncio.Event().wait()

    api.hold = hold
    call = asyncio.create_task(
        list_fields.read_list_page(api.client, "/work_packages", None, 1, PAGE, False)
    )
    await holding.wait()
    await asyncio.sleep(0.05)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert api.full_lists == []


async def test_the_connections_of_hanging_side_queries_are_closed(monkeypatch):
    fake = FakeOpenProject()
    hanging, cancelled = [], []

    async def answer(request: web.Request) -> web.Response:
        if "groupBy" in request.query:
            hanging.append(request.transport)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(request.query_string)
        return web.json_response(fake._work_packages(parse_qs(request.query_string)))

    app = web.Application()
    app.router.add_get("/{path:.*}", answer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        monkeypatch.setattr(server, "_client", OpenProjectClient(url, "secret-key"))
        monkeypatch.setattr(list_fields, "_SIDE_DATA_SECONDS", 0.5)

        text = await asyncio.wait_for(list_work_packages(project_id=3), 10)

        assert "Subject 1 " in text
        async with asyncio.timeout(10):
            while len(cancelled) < 3 or not all(c.is_closing() for c in hanging):
                await asyncio.sleep(0.01)
        assert len(hanging) == 3
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("changed_before", [2, 3])
@pytest.mark.parametrize("priority", range(4))
@pytest.mark.parametrize("number", range(1, 6))
async def test_no_priority_is_wrong_if_one_changes_between_the_queries(
    api, number, priority, changed_before
):
    before = {row["id"]: row["_links"]["priority"]["title"] for row in api.rows}

    def change(query):
        if query == changed_before:
            api.set_priority(number, priority)

    api.on_side_query = change
    text = await list_work_packages(page_size=PAGE)

    for entry in re.split(r"^### ", text, flags=re.M)[1:]:
        row = int(entry.split("#")[1].split(":")[0])
        after = api.rows[row - 1]["_links"]["priority"]["title"]
        assert any(name in entry for name in {before[row], after}), entry


async def test_a_neighbour_keeps_its_priority_if_the_group_sizes_shift(api):
    api.rows = api.rows[:5]
    for number, priority in enumerate([3, 2, 1, 1, 1], start=1):
        api.set_priority(number, priority)
    api.on_side_query = lambda query: query == 3 and api.set_priority(1, 1)

    text = await list_work_packages(page_size=PAGE)

    assert "Priority: 🟠 High" in text.split("#2: ")[1].split("###")[0]
    assert len(api.full_lists) == 1


async def test_two_priorities_at_the_same_position_are_not_mixed(api, monkeypatch):
    tied = deepcopy(PRIORITIES)
    tied[2]["position"] = tied[1]["position"]
    monkeypatch.setattr(api, "priorities", tied)

    text = await list_work_packages(page_size=PAGE)

    assert text == await _text_from_full_rows(list_work_packages, {"page_size": PAGE})
    assert len(api.full_lists) == 1


async def test_rows_without_a_priority_are_read_in_full():
    group = {"value": None, "count": 1, "_links": {"valueLink": [{"href": None}]}}

    with pytest.raises(ValueError):
        list_fields._priority_links([1], [1], [group])


async def test_a_work_package_deleted_between_the_queries_is_not_listed(api):
    def delete(query):
        api.rows = [row for row in api.rows if row["id"] != 2]

    api.on_side_query = delete

    assert "#2:" not in await list_work_packages(page_size=PAGE)


@pytest.mark.parametrize(
    "tool", [list_work_packages, list_work_packages_created_recently]
)
async def test_a_server_that_ignores_select_needs_no_second_list(api, tool):
    api.ignores_select = True

    await tool(page_size=PAGE)

    assert len([r for r in api.lists if "select=total,count" in r]) == 1
    assert api.full_lists == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (list_work_packages, {"active_only": False}),
        (list_work_packages, {"status_ids": [1, 12, 14]}),
        (list_work_packages, {"status_ids": [12], "overdue_only": True}),
        (search_work_packages, {"query": "x", "active_only": False}),
        (list_unassigned_work_packages, {"active_only": False}),
        (list_work_packages_created_recently, {"active_only": False}),
        (list_high_priority_work_packages, {"active_only": False}),
        (list_work_packages_nearly_complete, {"active_only": False}),
        (list_work_package_children, {"work_package_id": 1}),
    ],
)
async def test_the_statuses_say_what_is_closed(api, tool, arguments):
    text = await tool(**arguments, page_size=PAGE)

    shown = set(re.findall(r"^\*\*Status\*\*: (.+)$", text, re.M))
    assert {"Rejected (CLOSED)", "Closed (CLOSED)", "Not done", "New"} <= shown
    assert "Rejected" not in shown
    assert api.requests.count("/statuses") == 1


@pytest.mark.parametrize(
    "tool",
    [
        list_work_packages,
        list_unassigned_work_packages,
        list_work_packages_created_recently,
        list_high_priority_work_packages,
        list_work_packages_nearly_complete,
        list_overdue_work_packages,
        list_work_packages_due_soon,
    ],
)
async def test_a_list_of_open_work_does_not_read_the_statuses(api, tool):
    text = await tool(page_size=PAGE)

    assert "/statuses" not in api.requests
    assert "(CLOSED)" not in text


async def test_a_status_that_the_user_cannot_read_is_not_shown_as_open(api):
    api.statuses = [status for status in STATUSES if status["name"] != "Rejected"]

    text = await list_work_packages(active_only=False, page_size=PAGE)

    shown = set(re.findall(r"^\*\*Status\*\*: (.+)$", text, re.M))
    assert "Rejected (open or closed: unknown)" in shown
    assert {"Closed (CLOSED)", "New"} <= shown


async def test_a_list_fails_if_the_statuses_cannot_be_read(api):
    api.refuse("/statuses", 403, "no access")

    text = await failure(list_work_packages(active_only=False, page_size=PAGE))

    assert text.startswith("Failed to list work packages: API Error 403")


def _due(row: dict[str, Any]) -> str:
    return row.get("dueDate") or row["date"]


@pytest.mark.parametrize("limited_rows", [True, False])
@pytest.mark.parametrize(
    ("tool", "rank", "last_first"),
    [
        (list_overdue_work_packages, _due, False),
        (list_work_packages_due_soon, _due, False),
        (list_work_packages_created_recently, lambda row: row["createdAt"], True),
        (list_work_packages_nearly_complete, lambda row: row["percentageDone"], True),
    ],
)
async def test_the_first_page_holds_the_first_of_all_matches(
    api, tool, rank, last_first, limited_rows
):
    if not limited_rows:
        api.refuse("select=total,count", 400, "no select")
    api.rows[-1]["createdAt"] = "2026-03-02T10:00:00.000Z"

    text = await tool(page_size=PAGE)

    shown = [int(number) for number in re.findall(r"^### \S+ #(\d+):", text, re.M)]
    in_order = sorted(api.rows, key=rank, reverse=last_first)
    assert shown == [row["id"] for row in in_order[:PAGE]]


@pytest.mark.parametrize("limited_rows", [True, False])
async def test_a_milestone_is_due_on_its_date(api, limited_rows):
    if not limited_rows:
        api.refuse("select=total,count", 400, "no select")
    api.rows = [api.rows[6]]
    assert "dueDate" not in api.rows[0]

    assert re.search(
        r"Due: 2026-02-01 ⚠️ \*\*\d+ days overdue", await list_overdue_work_packages()
    )
    assert "  Due: 2026-02-01\n" in await list_work_packages()
    assert "**Due**: 2026-02-01 " in format_work_package_detail(api.rows[0], {}, [], [])


async def test_an_empty_list_has_no_second_list_request(api):
    api.rows = []

    assert await list_work_packages(page_size=PAGE) == "No work packages found."
    assert api.full_lists == []


@pytest.mark.parametrize("page_size", [1, 20, 100])
async def test_a_list_takes_four_requests(api, page_size):
    await list_work_packages(page_size=page_size)

    assert len(api.requests) == 4
    assert api.most_running == 4


async def test_a_past_time_is_read_from_full_rows(api):
    await api.client.get_work_packages(
        page_size=PAGE, at_time="2026-01-01T00:00:00Z", list_fields_only=True
    )
    assert api.requests == api.full_lists
    assert "timestamps=2026-01-01T00%3A00%3A00Z" in api.requests[0]


async def test_nearly_complete_reads_the_percentage_from_full_rows(api):
    text = await list_work_packages_nearly_complete(page_size=PAGE)

    last = len(api.rows)
    assert f"#{last}: {last}%" in text
    assert len(api.requests) == 1
    assert len(api.full_lists) == 1
