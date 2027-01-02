"""Requests that a tool sends at the same time, and the connections they share."""

import asyncio
import re
import ssl
from collections import defaultdict
from collections.abc import Callable
from contextlib import asynccontextmanager, nullcontext
from inspect import CORO_CREATED, getcoroutinestate
from unittest.mock import patch

import pytest
from aiohttp import web
from tool_failure import failure

from src.client import OpenProjectClient
from src.time_limit import current_time_limit, time_limit
from src.tools.projects import get_subprojects
from src.tools.watchers import get_activity
from src.tools.work_packages import get_work_package
from src.utils.concurrency import started
from src.utils.sessions import session_of, shared_sessions
from tests.unit.live_shapes import activity, collection, relation, work_package

WP = "/api/v3/work_packages/929"
SCHEMA = "/api/v3/work_packages/schemas/12-1"
ACTIVITIES = f"{WP}/activities"
PROJECT = "/api/v3/projects/1"
PROJECTS = "/api/v3/projects"
FORM = f"{WP}/form"
UPLOAD = f"{WP}/attachments"


class _Server:
    """An OpenProject that answers from ``answers`` and records what it gets.

    ``answers_after`` holds back the answer for one path until another arrives.
    A path in ``recovering`` gives its error only once.
    """

    def __init__(self):
        self.url = ""
        self.requests: list[str] = []
        self.connections: set = set()
        self.cookies: list[str] = []
        self.hosts: list[str] = []
        self.cancelled: list[str] = []
        self.arrived: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self.answers_after: dict[str, str] = {}
        self.errors: dict[str, int] = {}
        self.recovering: set[str] = set()
        wp = work_package(929, "Phase J", customField3="5")
        wp["_links"]["schema"] = {"href": SCHEMA}
        ends = ((929, "Phase J"), (930, "Next"))
        wp["_embedded"] = {
            "relations": collection(
                relation(77, "blocks", "blocked", *ends),
                relation(78, "relates", "relates", *ends),
            )
        }
        self.answers = {
            WP: wp,
            SCHEMA: {"_type": "Schema", "customField3": {"name": "Story Points"}},
            ACTIVITIES: collection(activity(1, 5, "First comment.")),
            "/api/v3/activities/1": activity(1, 5, "First comment."),
            "/api/v3/principals": collection({"id": 5, "name": "Ada Author"}),
            PROJECT: {"id": 1, "name": "Parent"},
            PROJECTS: collection({"id": 2, "name": "Child", "active": True}),
            FORM: {"_type": "Form"},
            UPLOAD: {"id": 3, "fileSize": 1},
        }

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append(f"{request.method} {request.path}")
        self.connections.add(request.transport)
        self.cookies.append(request.headers.get("Cookie", ""))
        self.hosts.append(request.host)
        self.arrived[request.path].set()
        try:
            if request.path in self.answers_after:
                await self.arrived[self.answers_after[request.path]].wait()
        except asyncio.CancelledError:
            self.cancelled.append(request.path)
            raise
        status = self.errors.get(request.path, 200)
        if request.path in self.recovering:
            self.errors.pop(request.path, None)
        body = (
            self.answers[request.path]
            if status == 200
            else {"message": f"error of {request.path}"}
        )
        return web.json_response(
            body, status=status, headers={"Set-Cookie": "session=abc; Path=/"}
        )


class _SecondSet(asyncio.Event):
    """An event that happens when it is set for the second time."""

    sets = 0

    def set(self):
        self.sets += 1
        if self.sets == 2:
            super().set()


@asynccontextmanager
async def _serving():
    server = _Server()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", server.handle)
    runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=0.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    try:
        yield server
    finally:
        await runner.cleanup()


@asynccontextmanager
async def _closing_after_one_answer(*statuses: int):
    """A server whose close of a connection crosses the second request on it.

    The request counts as sent for the client, and the server does not see it.
    """
    requests: list[str] = []
    crossed: list[bytes] = []
    answers = iter(statuses)

    async def serve(reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            requests.append(head.split()[0])
            length = re.search(r"Content-Length: (\d+)", head)
            await reader.readexactly(int(length[1]) if length else 0)
            writer.write(
                f"HTTP/1.1 {next(answers)} Answer\r\nRetry-After: 0\r\n"
                'Content-Length: 8\r\n\r\n{"id":1}'.encode()
            )
            await writer.drain()
            if start := await reader.read(1):
                crossed.append(start)
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        yield OpenProjectClient(base_url=url, api_key="k"), requests, crossed
    finally:
        server.close()


async def _until(condition: Callable[[], bool]) -> None:
    while not condition():
        await asyncio.sleep(0.005)


async def _get_work_package(server):
    client = OpenProjectClient(base_url=server.url, api_key="k")
    with patch("src.tools.work_packages.get_client", return_value=client):
        return await get_work_package(929)


async def _get_subprojects(server):
    client = OpenProjectClient(base_url=server.url, api_key="k")
    with patch("src.tools.projects.get_client", return_value=client):
        return await get_subprojects(1)


async def test_work_package_detail_needs_only_reads_of_three_resources():
    async with _serving() as server:
        text = await _get_work_package(server)

    assert sorted(server.requests) == [
        f"GET {WP}",
        f"GET {ACTIVITIES}",
        f"GET {SCHEMA}",
    ]
    assert "| Story Points | customField3 | 5 |" in text
    assert "First comment." in text


async def test_work_package_detail_lists_the_newest_relation_first():
    async with _serving() as server:
        text = await _get_work_package(server)

    assert text.index("relates to #930") < text.index("blocks #930")


async def test_slow_activities_do_not_delay_the_other_requests():
    async with _serving() as server:
        server.answers_after = {WP: ACTIVITIES, ACTIVITIES: SCHEMA}
        text = await asyncio.wait_for(_get_work_package(server), 10)

    assert "First comment." in text


async def test_refused_work_package_gives_its_own_error_and_cancels_the_rest():
    async with _serving() as server:
        server.errors = {WP: 404, ACTIVITIES: 403}
        early = await failure(_get_work_package(server))
        server.errors = {WP: 404}
        server.arrived.clear()
        server.answers_after = {WP: ACTIVITIES, ACTIVITIES: "never"}
        late = await failure(asyncio.wait_for(_get_work_package(server), 10))
        await asyncio.wait_for(_until(lambda: server.cancelled == [ACTIVITIES]), 10)

    assert early == late
    assert f"error of {WP}" in late


async def test_subprojects_and_their_parent_are_read_at_the_same_time():
    async with _serving() as server:
        server.answers_after = {PROJECT: PROJECTS, PROJECTS: PROJECT}
        text = await asyncio.wait_for(_get_subprojects(server), 10)

    assert "Subprojects of: Parent" in text
    assert "**Child**" in text


async def test_error_of_the_parent_project_wins_over_an_earlier_error():
    async with _serving() as server:
        server.errors = {PROJECT: 404, PROJECTS: 403}
        server.answers_after = {PROJECT: PROJECTS}
        text = await failure(asyncio.wait_for(_get_subprojects(server), 10))

    assert "Parent project #1 not found" in text
    assert f"error of {PROJECT}" in text


async def test_started_request_is_cancelled_when_the_caller_is_cancelled():
    running = asyncio.Event()
    stopped = asyncio.Event()

    async def slow():
        running.set()
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()

    async def call():
        async with started(slow()):
            await asyncio.sleep(60)

    caller = asyncio.ensure_future(call())
    await running.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert stopped.is_set()


async def test_started_request_has_cleaned_up_before_the_block_ends():
    running = asyncio.Event()
    cleaned_up = False

    async def slow():
        nonlocal cleaned_up
        running.set()
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.01)
            cleaned_up = True

    async with started(slow()):
        await running.wait()

    assert cleaned_up


async def test_session_that_cannot_open_gives_an_error_and_leaves_no_request():
    client = OpenProjectClient(base_url="http://op.test", api_key="k")
    read_activities = client.get_work_package_activities
    requests = []

    def record(work_package_id):
        requests.append(read_activities(work_package_id))
        return requests[-1]

    with (
        patch.object(client, "_new_session", side_effect=OSError("no free socket")),
        patch.object(client, "get_work_package_activities", record),
        patch("src.tools.work_packages.get_client", return_value=client),
    ):
        text = await failure(get_work_package(929))

    assert (
        "Tried to get work package #929, and stopped at an unexpected OSError" in text
    )
    assert [r for r in requests if getcoroutinestate(r) == CORO_CREATED] == []


@pytest.mark.parametrize("error", [None, ValueError("tool failed")])
async def test_shared_session_is_closed_at_the_end_of_the_block(error):
    client = OpenProjectClient(base_url="http://op.test", api_key="k")
    with pytest.raises(ValueError) if error else nullcontext():
        async with shared_sessions():
            async with session_of(client, client._new_session) as session:
                assert not session.closed
            assert not session.closed
            if error:
                raise error

    assert session.closed


async def test_request_without_an_answer_ends_with_a_timeout(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with _serving() as server:
        server.answers_after = {PROJECT: "never"}
        client = OpenProjectClient(base_url=server.url, api_key="k")
        with time_limit(1), pytest.raises(Exception, match=r"^Timeout accessing"):
            await asyncio.wait_for(client._request("GET", "/projects/1"), 10)


async def test_upload_has_a_longer_time_limit_than_other_requests():
    async with _serving() as server:
        server.answers_after = {PROJECT: "never", UPLOAD: "released"}
        client = OpenProjectClient(base_url=server.url, api_key="k")
        with time_limit(1):
            limit = current_time_limit()
            upload = asyncio.ensure_future(
                client.upload_attachment("work_packages", 929, b"x", "a.txt")
            )
            await asyncio.wait_for(server.arrived[UPLOAD].wait(), 10)
            with pytest.raises(Exception, match=r"^Timeout accessing"):
                await asyncio.wait_for(client._request("GET", "/projects/1"), 10)
            assert current_time_limit() is limit
            await asyncio.sleep(max(0, limit.remaining()))
            assert limit.remaining() <= 0
            server.arrived["released"].set()
            assert await asyncio.wait_for(upload, 10) == {"id": 3, "fileSize": 1}


@pytest.mark.parametrize("method", ["GET", "PATCH"])
async def test_failed_login_opens_no_connection(method):
    async def refuse():
        raise ValueError("log in again")

    client = OpenProjectClient(base_url="http://op.test", bearer_token=refuse)
    with patch.object(client, "_new_session") as new_session:
        async with shared_sessions():
            with pytest.raises(ValueError, match="log in again"):
                await client._request(method, "/projects/1")

    new_session.assert_not_called()


async def test_requests_go_through_the_proxy():
    async with _serving() as server:
        client = OpenProjectClient(
            base_url="http://op.invalid", api_key="k", proxy=server.url
        )
        result = await client._request("GET", "/projects/1")

    assert result == {"id": 1, "name": "Parent"}
    assert server.hosts == ["op.invalid"]


async def test_server_certificate_is_checked_with_the_trust_of_the_client(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with _serving() as server:
        url = server.url.replace("http:", "https:")
        client = OpenProjectClient(base_url=url, api_key="k")
        refusal = ssl.SSLError(1, "refused by the trust of the client")
        with (
            patch.object(client.ssl_context, "wrap_bio", side_effect=refusal),
            pytest.raises(Exception, match="refused by the trust of the client"),
        ):
            await client._request("GET", "/projects/1")


async def test_session_outside_a_shared_block_is_closed_after_its_request():
    client = OpenProjectClient(base_url="http://op.test", api_key="k")
    async with session_of(client, client._new_session) as session:
        assert not session.closed

    assert session.closed


async def test_requests_of_one_tool_call_share_a_connection_and_close_it():
    async with _serving() as server:
        client = OpenProjectClient(base_url=server.url, api_key="k")
        with patch("src.tools.watchers.get_client", return_value=client):
            text = await get_activity(1)
            assert "Ada Author" in text
            assert len(server.requests) == 2
            assert len(server.connections) == 1
            await asyncio.wait_for(
                _until(lambda: all(c.is_closing() for c in server.connections)), 10
            )

            await get_activity(1)
            assert len(server.connections) == 2


@pytest.mark.parametrize("method", ["PATCH", "POST", "DELETE"])
async def test_write_does_not_meet_the_closed_connection_of_a_read(method, monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with _closing_after_one_answer(200, 200) as (client, requests, crossed):
        async with shared_sessions():
            await client._request("GET", "/work_packages/929")
            await client._request(method, "/work_packages/929", {"subject": "New"})

    assert requests == ["GET", method]
    assert crossed == []


async def test_read_that_meets_a_closed_connection_is_sent_again_at_once(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with _closing_after_one_answer(200, 200) as (client, requests, crossed):
        async with shared_sessions():
            await client._request("GET", "/work_packages/929")
            await client._request("GET", "/work_packages/929")

    assert requests == ["GET", "GET"]
    assert crossed == [b"G"]


async def test_repeated_write_does_not_meet_the_closed_connection_of_the_first(
    monkeypatch,
):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 2)
    async with _closing_after_one_answer(429, 200) as (client, requests, crossed):
        await client._request("PATCH", "/work_packages/929", {"subject": "New"})

    assert requests == ["PATCH", "PATCH"]
    assert crossed == []


async def test_reads_and_forms_share_a_connection_and_each_write_has_its_own():
    async with _serving() as server:
        client = OpenProjectClient(base_url=server.url, api_key="k")
        async with shared_sessions():
            await client._request("GET", "/work_packages/929")
            await client._request("POST", "/work_packages/929/form", {})
            assert len(server.connections) == 1
            await client._request("PATCH", "/work_packages/929", {})
            assert len(server.connections) == 2
            await client._request("PATCH", "/work_packages/929", {})
            assert len(server.connections) == 3
            await client._request("GET", "/work_packages/929")
            assert len(server.connections) == 3


@pytest.mark.parametrize(
    ("call", "needed", "beside"),
    [(_get_work_package, WP, ACTIVITIES), (_get_subprojects, PROJECT, PROJECTS)],
)
async def test_request_beside_a_refused_one_is_not_repeated(
    call, needed, beside, monkeypatch
):
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0.01)
    async with _serving() as server:
        server.errors = {needed: 503, beside: 503}
        server.answers_after = {needed: beside}
        text = await failure(asyncio.wait_for(call(server), 10))

    assert f"error of {needed}" in text
    assert server.requests.count(f"GET {needed}") == OpenProjectClient._MAX_RETRIES
    assert server.requests.count(f"GET {beside}") == 1


async def test_refused_activities_are_repeated_when_the_work_package_is_there(
    monkeypatch,
):
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0.01)
    async with _serving() as server:
        server.errors = {ACTIVITIES: 503}
        server.recovering = {ACTIVITIES}
        text = await asyncio.wait_for(_get_work_package(server), 10)
        assert "First comment." in text
        assert server.requests.count(f"GET {ACTIVITIES}") == 2

        server.errors = {ACTIVITIES: 503}
        server.recovering = set()
        server.requests.clear()
        text = await asyncio.wait_for(_get_work_package(server), 10)
        assert "Phase J" in text
        assert "First comment." not in text
        assert (
            server.requests.count(f"GET {ACTIVITIES}") == OpenProjectClient._MAX_RETRIES
        )


async def test_slow_schema_does_not_delay_the_repeat_of_the_activities(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0.01)
    async with _serving() as server:
        server.errors = {ACTIVITIES: 503}
        server.recovering = {ACTIVITIES}
        server.arrived[ACTIVITIES] = second_read = _SecondSet()
        server.answers_after = {SCHEMA: ACTIVITIES}
        text = await asyncio.wait_for(_get_work_package(server), 10)

    assert second_read.is_set()
    assert "| Story Points | customField3 | 5 |" in text
    assert "First comment." in text


async def test_shared_connection_keeps_no_cookies():
    async with _serving() as server:
        url = server.url.replace("127.0.0.1", "localhost")
        client = OpenProjectClient(base_url=url, api_key="k")
        async with shared_sessions():
            await client._request("GET", "/projects/1")
            await client._request("GET", "/projects/1")

    assert server.cookies == ["", ""]


async def test_clients_do_not_share_a_connection():
    async with _serving() as server:
        async with shared_sessions():
            for key in ("one", "two"):
                client = OpenProjectClient(base_url=server.url, api_key=key)
                await client._request("GET", "/projects/1")

    assert len(server.connections) == 2


async def test_concurrent_tool_calls_do_not_close_each_others_connection():
    async with _serving() as server:
        server.answers_after = {ACTIVITIES: PROJECT}
        client = OpenProjectClient(base_url=server.url, api_key="k")
        with patch("src.tools.work_packages.get_client", return_value=client):
            slow = asyncio.ensure_future(get_work_package(929))
            await server.arrived[ACTIVITIES].wait()
            async with shared_sessions():
                await client._request("GET", "/projects/1")
            text = await slow

    assert "First comment." in text
