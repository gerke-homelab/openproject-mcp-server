"""`details=true` answers a briefing from one list, and never hides a gap."""

import asyncio
import json
from typing import Any
from urllib.parse import parse_qs

import pytest
from aiohttp import web
from tool_failure import failure

from src import server
from src.client import OpenProjectAPIError, OpenProjectClient
from src.tools.hierarchy import list_work_package_children
from src.tools.work_packages import list_work_packages


def _href(kind: str, number: int, title: str | None = None) -> dict[str, str]:
    link = {"href": f"/api/v3/{kind}/{number}"}
    return link | {"title": title} if title else link


def _row(number: int, **links: Any) -> dict[str, Any]:
    return {
        "id": number,
        "subject": f"Subject {number}",
        "percentageDone": 40,
        "updatedAt": "2026-12-30T10:00:00.000Z",
        "_links": {
            "status": {"title": "New"},
            "type": {"title": "Task"},
            "priority": {"title": "Normal"},
            "assignee": {"href": None},
            "parent": {"href": None, "title": None},
            "version": {"href": None},
            **links,
        },
    }


def _comment(number: int, text: str, day: int = 1, **fields: Any) -> dict[str, Any]:
    created = f"2026-12-{day:02}T10:00:00.000Z"
    return {"id": number, "createdAt": created, "comment": {"raw": text}, **fields}


class FakeOpenProject:
    def __init__(self) -> None:
        self.rows = [_row(1), _row(2)]
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.blocks: list[tuple[int, int]] = []
        self.open = {7}
        self.closed = {8}
        self.failing = ""
        self.requests: list[str] = []
        self.running = self.most_running = 0
        self.client = OpenProjectClient("https://op.test", "secret-key")
        self.client._request = self._request  # type: ignore[method-assign]

    async def _request(
        self, method: str, endpoint: str, data: dict | None = None
    ) -> dict:
        self.requests.append(endpoint)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        await asyncio.sleep(0.001)
        self.running -= 1
        if self.failing and self.failing in endpoint:
            raise OpenProjectAPIError("API Error 500: boom", "boom", 500)
        path, _, query = endpoint.partition("?")
        if path.endswith("/activities"):
            number = int(path.split("/")[2])
            return self._collection(self.comments.get(number, []))
        if path == "/relations":
            return self._collection(
                [
                    {
                        "type": "blocks",
                        "_links": {
                            "from": _href("work_packages", source, f"Blocker {source}"),
                            "to": _href("work_packages", target, f"Subject {target}"),
                        },
                    }
                    for source, target in self.blocks
                ]
            )
        if path == "/statuses":
            return self._collection([{"id": 1, "name": "New", "isClosed": False}])
        sent = json.loads(parse_qs(query)["filters"][0])
        conditions = {name: value for item in sent for name, value in item.items()}
        if "id" in conditions:
            group = (
                self.open if conditions["status"]["operator"] == "o" else self.closed
            )
            wanted = {int(number) for number in conditions["id"]["values"]}
            return self._collection([{"id": n} for n in sorted(group & wanted)])
        return self._collection(self.rows)

    @staticmethod
    def _collection(elements: list[dict[str, Any]]) -> dict[str, Any]:
        size = len(elements)
        return {"total": size, "count": size, "_embedded": {"elements": elements}}


@pytest.fixture
def api(monkeypatch):
    fake = FakeOpenProject()
    monkeypatch.setattr(server, "_client", fake.client)
    return fake


def _rows(text: str) -> list[str]:
    return text.split("### ")[1:]


async def test_row_shows_parent_version_progress_and_update(api):
    api.rows = [
        _row(
            1,
            parent=_href("work_packages", 9, "Epic"),
            version=_href("versions", 3, "Phase A"),
        ),
        _row(2),
    ]
    first, second = _rows(await list_work_packages(details=True))
    assert "  Parent: #9: Epic\n  Version: Phase A\n" in first
    assert "  Done: 40%\n  Updated: 2026-12-30\n" in first
    assert "  Parent: none\n  Version: none\n" in second


async def test_undisclosed_parent_is_shown_without_an_id(api):
    parent = {"href": "urn:openproject-org:api:v3:undisclosed", "title": "Undisclosed"}
    api.rows = [_row(1, parent=parent)]
    assert "  Parent: Undisclosed\n" in await list_work_packages(details=True)


async def test_only_open_blockers_are_shown_with_id_and_subject(api):
    api.blocks = [(7, 1), (8, 1), (1, 5), (8, 2)]
    first, second = _rows(await list_work_packages(details=True))
    assert "  Open blockers: #7: Blocker 7\n" in first
    assert "  Open blockers: none visible\n" in second


async def test_blocker_with_unreadable_status_is_not_left_out(api):
    api.blocks = [(6, 1)]
    first, _ = _rows(await list_work_packages(details=True))
    assert "  Open blockers: #6: Blocker 6 (status unknown)\n" in first


@pytest.mark.parametrize("failing", ["/relations", "%22c%22"])
async def test_failed_blocker_query_is_unknown_and_not_none(api, failing):
    api.failing, api.blocks = failing, [(7, 1)]
    rows = _rows(await list_work_packages(details=True))
    assert len(rows) == 2
    for row in rows:
        assert "  Open blockers: unknown, the query failed\n" in row


async def test_newest_comment_is_shown_by_date(api):
    api.comments = {
        1: [
            _comment(12, "newest\n\n| a |", day=9, internal=True),
            _comment(11, "older", day=2),
            {"id": 13, "createdAt": "2026-12-20T10:00:00Z", "comment": {"raw": ""}},
        ]
    }
    first, second = _rows(await list_work_packages(details=True))
    assert (
        "  Newest of 2 comments (activity #12, 2026-12-09, internal):\n"
        "  > newest\n  >\n  > | a |\n"
    ) in first
    assert "older" not in first
    assert "  Comments: none\n" in second


async def test_cut_comment_says_its_length_and_how_to_read_it(api):
    api.comments = {1: [_comment(12, "x" * 2000 + "HIDDEN")]}
    text = await list_work_packages(details=True)
    assert "HIDDEN" not in text
    assert (
        "  Cut at 2,000 of 2,006 characters; all of it: get_activity(activity_id=12)\n"
    ) in text


async def test_comment_at_the_limit_is_complete(api):
    api.comments = {1: [_comment(12, "x" * 2000)]}
    assert "Cut at" not in await list_work_packages(details=True)


@pytest.mark.parametrize("label", ["[DECISION]", "[AI:DECISION]", "[ai:decision]"])
async def test_labelled_decision_is_never_cut_and_never_silent(api, label):
    api.comments = {
        1: [_comment(12, "x" * 3000 + label + " END")],
        2: [
            _comment(21, f"{label} use A", day=1),
            _comment(22, "no decision", day=2),
            _comment(23, f"{label} use B", day=3),
            _comment(24, "state", day=4),
        ],
    }
    first, second = _rows(await list_work_packages(details=True))
    assert f"{label} END" in first
    assert "Older decisions" not in first
    assert "  Older decisions, read with get_activity: #21, #23\n" in second


async def test_failed_comments_of_one_row_leave_the_others(api):
    api.failing = "/work_packages/1/activities"
    api.comments = {2: [_comment(21, "fine")]}
    first, second = _rows(await list_work_packages(details=True))
    assert (
        "  Comments: unknown, the query failed; "
        "try get_work_package(work_package_id=1)\n" in first
    )
    assert "  > fine\n" in second


@pytest.mark.parametrize(
    ("busy", "wait"),
    [("/relations", "99"), ("/activities", "99"), ("/activities", "3")],
)
async def test_busy_server_says_how_long_to_wait(monkeypatch, busy, wait):
    fake = FakeOpenProject()
    fake.rows = [_row(1)]
    refused: list[str] = []

    async def answer(request: web.Request) -> web.Response:
        if busy in request.path:
            refused.append(request.path)
            return web.json_response({}, status=429, headers={"Retry-After": wait})
        endpoint = request.path_qs.removeprefix("/api/v3")
        return web.json_response(await fake._request("GET", endpoint))

    app = web.Application()
    app.router.add_get("/{path:.*}", answer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        monkeypatch.setattr(server, "_client", OpenProjectClient(url, "secret-key"))
        (row,) = _rows(await list_work_packages(details=True))
    finally:
        await runner.cleanup()

    advice = (
        f"the query failed. The server asks to wait {wait} s before the next request."
    )
    assert len(refused) == 1
    if busy == "/relations":
        assert f"  Open blockers: unknown, {advice}\n" in row
    else:
        assert (
            f"  Comments: unknown, {advice} "
            "Then try get_work_package(work_package_id=1)\n" in row
        )


async def test_at_most_five_requests_run_at_the_same_time(api):
    api.rows = [_row(number) for number in range(1, 51)]
    api.blocks = [(7, 1)]
    await list_work_packages(details=True, page_size=50)
    assert api.most_running == 5
    assert len(api.requests) == 1 + 50 + 3


async def test_page_over_the_limit_is_refused_before_any_request(api):
    for call in (
        list_work_packages(details=True, page_size=100),
        list_work_package_children(1, details=True, page_size=51),
    ):
        text = await failure(call)
        assert "With details=true, page_size must be at most 50" in text
    assert api.requests == []


async def test_children_show_the_same_details(api):
    api.comments = {2: [_comment(21, "child state")]}
    text = await list_work_package_children(9, details=True)
    assert "Children of Work Package #9" in text
    assert "  > child state\n" in text


async def test_empty_list_needs_no_more_requests(api):
    api.rows = []
    assert "No work packages found" in await list_work_packages(details=True)
    assert len(api.requests) == 1


async def test_list_without_details_reads_no_comments_or_relations(api):
    text = await list_work_packages()
    assert "Updated" not in text
    assert not [r for r in api.requests if "activities" in r or "relations" in r]
