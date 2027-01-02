"""One tool call ends inside its time limit, whatever its requests do.

A local HTTP server plays OpenProject and the real aiohttp client talks to it.
"""

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from aiohttp.resolver import ThreadedResolver
from fastmcp import Client, FastMCP

from src.client import OpenProjectClient, UnconfirmedWriteError
from src.server import ToolTimeLimit, mcp
from src.time_limit import (
    DEFAULT_SECONDS,
    TimeLimit,
    current_time_limit,
    time_limit,
)
from src.tools.work_packages import list_work_packages
from src.utils import list_fields
from src.utils.sessions import shared_sessions

HANG = "hang"
HANG_LIMIT = 2
LONG_LIMIT = 300
SAFETY = 25


@asynccontextmanager
async def openproject(answer):
    """Serve ``answer(method, path)``: a body, a (status, headers) pair,
    HANG, or the seconds until a normal answer."""
    requests = []
    writers = []

    async def serve(reader, writer):
        writers.append(writer)
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                method, target, _ = head.split(" ", 2)
                for line in head.lower().split("\r\n"):
                    if line.startswith("content-length:"):
                        await reader.readexactly(int(line.split(":")[1]))
                path = target.removeprefix("/api/v3")
                requests.append(f"{method} {path.partition('?')[0]}")
                result = answer(method, path)
                if result == HANG:
                    await reader.read()
                    return
                if isinstance(result, float):
                    await asyncio.sleep(result)
                status, headers = result if isinstance(result, tuple) else (200, "")
                body = json.dumps(result if isinstance(result, dict) else {"a": 1})
                writer.write(
                    f"HTTP/1.1 {status} X\r\n{headers}"
                    f"Content-Length: {len(body)}\r\n\r\n{body}".encode()
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    client = OpenProjectClient(
        base_url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", api_key="k"
    )
    try:
        yield client, requests
    finally:
        server.close()
        for writer in writers:
            writer.close()


@asynccontextmanager
async def host_without_tls_answer():
    """Accept connections and never answer the TLS handshake."""
    connections = []

    async def accept_and_hang(reader, writer):
        connections.append(writer)

    server = await asyncio.start_server(accept_and_hang, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield (
            OpenProjectClient(base_url=f"https://127.0.0.1:{port}", api_key="k"),
            connections,
        )
    finally:
        server.close()
        for writer in connections:
            writer.transport.abort()


async def failure_of(client, method, path, seconds):
    """Return the error of a request in a call that has ``seconds`` left."""
    with time_limit(seconds), pytest.raises(Exception) as error:
        await asyncio.wait_for(client._request(method, path), SAFETY)
    assert not isinstance(error.value, TimeoutError)
    return error.value


@pytest.fixture(autouse=True)
def short_backoff(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0.05)


async def test_read_that_hangs_ends_at_the_limit_and_says_what_to_do():
    async with openproject(lambda method, path: HANG) as (client, _requests):
        text = str(await failure_of(client, "GET", "/items", HANG_LIMIT))
    assert "/api/v3/items: no complete answer in" in text
    assert "time limit of 2 s for one tool call is used up" in text
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in text


async def test_read_that_hangs_once_is_sent_again_in_the_same_call():
    answers = [HANG, {"id": 1}]
    async with openproject(lambda method, path: answers.pop(0)) as (client, requests):
        with time_limit(5):
            result = await asyncio.wait_for(client._request("GET", "/items/1"), SAFETY)
    assert result == {"id": 1}
    assert requests == ["GET /items/1"] * 2


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
async def test_write_that_hangs_at_the_limit_is_reported_unconfirmed(
    method, monkeypatch
):
    monkeypatch.setattr(OpenProjectClient, "MIN_WRITE_TIME", 0)
    async with openproject(lambda method, path: HANG) as (client, requests):
        error = await failure_of(client, method, "/items/1", HANG_LIMIT)
    assert isinstance(error, UnconfirmedWriteError)
    assert re.search(r"(?s)before you repeat.*time limit of 2 s", str(error))
    assert requests == [f"{method} /items/1"]


async def test_no_read_is_sent_after_the_limit():
    async with openproject(lambda method, path: {"id": 1}) as (client, requests):
        error = await failure_of(client, "GET", "/items/1", 0)
    assert requests == []
    assert "time limit" in str(error)


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
async def test_write_does_not_start_with_too_little_time_for_its_answer(method):
    answers = [(503, ""), {"id": 1}]
    too_short = OpenProjectClient.MIN_WRITE_TIME - 0.1
    async with openproject(lambda method, path: answers.pop(0)) as (client, requests):
        with time_limit(too_short), pytest.raises(Exception) as error:
            await client._request("POST", "/items/form")
            await client._request(method, "/items/1")
    assert requests == ["POST /items/form"] * 2
    assert not isinstance(error.value, UnconfirmedWriteError)
    text = str(error.value)
    assert f"{method} {client.base_url}/api/v3/items/1 was not sent" in text
    assert "The requests before it took too long" in text
    assert "This request wrote nothing" in text
    assert "API Error 503" not in text
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in text


async def test_write_that_does_not_start_names_an_earlier_unsolved_failure():
    too_short = OpenProjectClient.MIN_WRITE_TIME - 0.1
    answer = (429, "Retry-After: 99\r\n")
    async with openproject(lambda method, path: answer) as (client, requests):
        with time_limit(too_short):
            with pytest.raises(Exception, match="asks to wait 99 s"):
                await client._request("GET", "/items/1")
            with pytest.raises(Exception, match="was not sent") as error:
                await client._request("PATCH", "/items/1")
    assert requests == ["GET /items/1"]
    assert "Earlier in this call: API Error 429" in str(error.value)


async def connection_limits_of_a_write(seconds_left, monkeypatch):
    """Return the time limits of a write and its connection, without sending it."""
    limits = []

    async def record(session, method, url, **kwargs):
        connect_seconds = kwargs["trace_request_ctx"].connect_seconds
        limits.append((kwargs["timeout"].total, connect_seconds))
        raise RuntimeError("recorded")

    monkeypatch.setattr("aiohttp.ClientSession._request", record)
    monkeypatch.setattr(TimeLimit, "remaining", lambda limit: seconds_left)
    client = OpenProjectClient(base_url="http://op.test", api_key="k")
    with pytest.raises(RuntimeError, match="recorded"):
        await client._request("POST", "/x", {})
    [(total, connect_seconds)] = limits
    return total, connect_seconds


@pytest.mark.parametrize(
    ("seconds_left", "expected"), [(LONG_LIMIT, 5), (9, 4), (6.01, 1.01)]
)
async def test_connection_leaves_a_write_the_time_for_its_answer(
    seconds_left, expected, monkeypatch
):
    total, connect_seconds = await connection_limits_of_a_write(
        seconds_left, monkeypatch
    )
    assert connect_seconds == pytest.approx(expected)
    assert total - connect_seconds >= OpenProjectClient.MIN_WRITE_TIME - 0.001


@pytest.mark.parametrize("seconds_left", [5.03, 6])
async def test_write_without_time_to_connect_is_not_blamed_on_the_network(
    seconds_left, monkeypatch
):
    monkeypatch.setattr(TimeLimit, "remaining", lambda limit: seconds_left)
    client = OpenProjectClient(base_url="http://op.test", api_key="k")
    with pytest.raises(Exception, match="was not sent") as error:
        await client._request("POST", "/x", {})
    text = str(error.value)
    assert "This request wrote nothing" in text
    assert "at least 6 s are left" in text
    assert "network" not in text


async def hang():
    await asyncio.Event().wait()


@pytest.mark.parametrize(("method", "seconds"), [("GET", 1), ("PATCH", 7)])
async def test_login_that_hangs_ends_at_the_limit_and_sends_nothing(method, seconds):
    async with openproject(lambda method, path: {"id": 1}) as (server, requests):
        client = OpenProjectClient(server.base_url, bearer_token=hang)
        error = await failure_of(client, method, "/items/1", seconds)
    assert requests == []
    assert not isinstance(error, UnconfirmedWriteError)
    text = str(error)
    assert f"{method} {server.base_url}/api/v3/items/1 was not sent" in text
    assert "Earlier in this call: The login for OpenProject did not finish" in text
    assert f"time limit of {seconds} s" in text
    assert ("This request wrote nothing" in text) == (method == "PATCH")


async def test_login_of_a_later_client_gets_only_the_time_that_is_left():
    async def log_in():
        return "token"

    async with openproject(lambda method, path: {"id": 1}) as (server, requests):
        first = OpenProjectClient(server.base_url, bearer_token=log_in)
        later = OpenProjectClient(server.base_url, bearer_token=hang)
        with time_limit(LONG_LIMIT), pytest.raises(Exception) as error:
            await first._request("GET", "/items/1")
            current_time_limit().end = time.monotonic() + 1
            await asyncio.wait_for(later._request("GET", "/items/2"), SAFETY)
    assert requests == ["GET /items/1"]
    assert "items/2 was not sent" in str(error.value)
    assert "time limit of 300 s for one tool call is used up" in str(error.value)


async def test_cancel_during_the_login_is_not_an_expired_limit():
    client = OpenProjectClient("http://op.test", bearer_token=hang)
    with time_limit(LONG_LIMIT):
        request = asyncio.create_task(client._request("PATCH", "/items/1", {}))
        await asyncio.sleep(0)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request


async def test_timeout_of_the_login_itself_is_not_an_expired_limit():
    async def give_up():
        raise TimeoutError("the login gave up")

    client = OpenProjectClient("http://op.test", bearer_token=give_up)
    with time_limit(LONG_LIMIT), pytest.raises(TimeoutError, match="login gave up"):
        await client._request("PATCH", "/items/1", {})


@pytest.mark.parametrize("method", ["GET", "PATCH"])
async def test_wait_that_does_not_fit_fails_at_once_and_names_the_wait(method):
    answer = (429, "Retry-After: 29\r\n")
    async with openproject(lambda method, path: answer) as (client, requests):
        text = str(await failure_of(client, method, "/items", 28))
    assert requests == [f"{method} /items"]
    assert "API Error 429" in text
    assert "asks to wait 29 s" in text
    assert "time limit of 28 s" in text
    assert ("This request wrote nothing" in text) == (method == "PATCH")


async def test_write_is_not_sent_again_if_the_wait_leaves_too_little_time():
    answer = (429, "Retry-After: 26\r\n")
    async with openproject(lambda method, path: answer) as (client, requests):
        text = str(await failure_of(client, "POST", "/items", 30))
    assert requests == ["POST /items"]
    assert "asks to wait 26 s" in text
    assert "This request wrote nothing" in text


@pytest.mark.parametrize(
    ("send", "expected"),
    [
        (lambda c: c._request("GET", "/x"), 180),
        (lambda c: c._request("POST", "/x", {}), 300),
        (lambda c: c.upload_attachment("wiki_pages", 1, b"data", "a.txt"), 300),
    ],
    ids=["read", "write", "upload"],
)
async def test_one_request_may_use_a_raised_limit(send, expected, monkeypatch):
    timeouts = []

    async def record(session, method, url, **kwargs):
        timeouts.append(kwargs["timeout"].total)
        raise RuntimeError("recorded")

    monkeypatch.setattr("aiohttp.ClientSession._request", record)
    client = OpenProjectClient(base_url="http://op.test", api_key="k")
    with time_limit(LONG_LIMIT), pytest.raises(RuntimeError, match="recorded"):
        await send(client)
    assert timeouts == [pytest.approx(expected, abs=SAFETY)]


async def test_error_names_the_limit_of_one_attempt_if_that_was_hit(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with openproject(lambda method, path: HANG) as (client, _requests):
        text = str(await failure_of(client, "GET", "/items", HANG_LIMIT))
    assert "60% of OPENPROJECT_MCP_TOOL_TIMEOUT" in text
    assert "used up" not in text


async def test_last_attempt_that_uses_up_the_limit_names_the_limit():
    failures = [(503, "")] * (OpenProjectClient._MAX_RETRIES - 2)
    answers = [HANG, *failures, HANG]
    async with openproject(lambda method, path: answers.pop(0)) as (client, _requests):
        text = str(await failure_of(client, "GET", "/items", 4))
    assert answers == []
    assert "time limit of 4 s for one tool call is used up" in text
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in text


async def test_last_attempt_that_leaves_time_does_not_blame_the_limit():
    async with openproject(lambda method, path: (503, "")) as (client, requests):
        text = str(await failure_of(client, "GET", "/items", LONG_LIMIT))
    assert len(requests) == OpenProjectClient._MAX_RETRIES
    assert "API Error 503" in text
    assert "time limit" not in text


async def test_time_in_an_error_is_never_zero_seconds(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with openproject(lambda method, path: HANG) as (client, _requests):
        text = str(await failure_of(client, "GET", "/items", 0.4))
    assert "Timeout accessing" in text
    assert not re.search(r"\b0 s", text)


async def test_retry_that_starts_too_late_names_the_failed_attempt(monkeypatch):
    async def sleep_past_the_limit(seconds):
        current_time_limit().end = 0

    monkeypatch.setattr("src.client.asyncio.sleep", sleep_past_the_limit)
    async with openproject(lambda method, path: (503, "")) as (client, requests):
        with time_limit(LONG_LIMIT), pytest.raises(Exception) as error:
            await client._request("GET", "/items")
    assert requests == ["GET /items"]
    assert "was not sent again" in str(error.value)
    assert "API Error 503" in str(error.value)


async def test_connection_that_hangs_ends_before_the_read_timeout(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_CONNECT_TIMEOUT", 0.1)
    async with host_without_tls_answer() as (client, connections):
        text = str(await failure_of(client, "POST", "/items", LONG_LIMIT))
    assert re.search(
        r"(?s)no connection.*OPENPROJECT_URL.*This request wrote nothing", text
    )
    assert len(connections) == OpenProjectClient._MAX_RETRIES


async def test_redirect_to_a_host_that_does_not_connect_names_the_connection(
    monkeypatch,
):
    monkeypatch.setattr(OpenProjectClient, "_CONNECT_TIMEOUT", 0.1)
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    async with host_without_tls_answer() as (target, _connections):
        answer = (302, f"Location: {target.base_url}/x\r\n")
        async with openproject(lambda method, path: answer) as (client, requests):
            text = str(await failure_of(client, "GET", "/items", LONG_LIMIT))
    assert requests == ["GET /items"]
    assert "no connection" in text
    assert "no complete answer" not in text
    assert "60%" not in text


async def test_connection_that_hangs_until_the_limit_is_named_as_connection():
    shorter_than_the_connection_limit = 1
    async with host_without_tls_answer() as (client, _connections):
        text = str(
            await failure_of(client, "GET", "/items", shorter_than_the_connection_limit)
        )
    assert "no connection" in text
    assert "no complete answer" not in text
    assert "time limit of 1 s" in text


def _server_with_limit():
    server = FastMCP("test")
    server.add_middleware(ToolTimeLimit(LONG_LIMIT))
    return server


async def test_requests_of_one_call_share_the_limit():
    server = _server_with_limit()
    calls = []

    async def limit_in_a_request():
        return current_time_limit()

    @server.tool
    async def call() -> None:
        calls.append(
            [
                await limit_in_a_request(),
                *await asyncio.gather(limit_in_a_request(), limit_in_a_request()),
            ]
        )

    async with Client(server) as caller:
        await caller.call_tool("call")
        await caller.call_tool("call")
    first, second = calls
    assert all(limit is first[0] for limit in first)
    assert all(limit is second[0] for limit in second)
    assert first[0] is not second[0]


async def test_concurrent_calls_keep_their_own_limits():
    server = _server_with_limit()
    started = {"first": asyncio.Event(), "second": asyncio.Event()}
    at_start = {}
    later = {}

    @server.tool
    async def call(name: str, other: str) -> None:
        at_start[name] = current_time_limit()
        started[name].set()
        await started[other].wait()
        later[name] = current_time_limit()

    async def both_calls(caller):
        first = asyncio.create_task(
            caller.call_tool("call", {"name": "first", "other": "second"})
        )
        await started["first"].wait()
        await caller.call_tool("call", {"name": "second", "other": "first"})
        await first

    async with Client(server) as caller:
        await asyncio.wait_for(both_calls(caller), SAFETY)
    assert later["first"] is at_start["first"]
    assert later["second"] is at_start["second"]
    assert at_start["first"] is not at_start["second"]


async def test_tool_that_a_tool_calls_keeps_the_limit_of_the_outer_call():
    server = _server_with_limit()
    limits = []

    @server.tool
    async def inner() -> None:
        limits.append(current_time_limit())

    @server.tool
    async def outer() -> None:
        limits.append(current_time_limit())
        await server.call_tool("inner", {})

    async with Client(server) as caller:
        await caller.call_tool("outer")
    assert len(limits) == 2
    assert limits[0] is limits[1]


def test_inner_limit_that_ends_earlier_applies_only_inside():
    with time_limit(LONG_LIMIT):
        outer = current_time_limit()
        with time_limit(1):
            assert current_time_limit().seconds == 1
        assert current_time_limit() is outer


async def test_work_package_is_returned_when_only_its_activities_hang():
    def answer(method, path):
        if path.endswith("/activities"):
            return HANG
        return {"id": 7, "subject": "kept", "_embedded": {"elements": []}}

    limits = [m for m in mcp.middleware if isinstance(m, ToolTimeLimit)]
    async with openproject(answer) as (client, _requests):
        with (
            patch("src.tools.work_packages.get_client", return_value=client),
            patch.object(limits[0], "seconds", 5),
        ):
            async with Client(mcp) as caller:
                result = await asyncio.wait_for(
                    caller.call_tool("get_work_package", {"work_package_id": 7}), SAFETY
                )
    text = result.content[0].text
    assert "kept" in text
    activity = text.partition("### Activity")[2]
    assert "Cause: Timeout accessing" in activity
    assert "/work_packages/7/activities: no complete answer" in activity
    assert "time limit of 5 s for one tool call is used up" in activity
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in activity


@pytest.mark.parametrize("unread", [[], range(3, 13)])
async def test_detailed_list_that_reaches_the_limit_names_each_row_without_details(
    unread,
):
    rows = [{"id": number, "subject": "S", "_links": {}} for number in range(1, 13)]
    comment = {"id": 5, "comment": {"raw": "state"}}
    hanging = [f"/work_packages/{number}/activities" for number in unread]
    hanging = hanging or ["/relations"]

    def answer(method, path):
        path = path.partition("?")[0]
        if path in hanging:
            return HANG
        elements = {"/work_packages": rows, "/relations": []}.get(path, [comment])
        return {"total": len(elements), "_embedded": {"elements": elements}}

    async with openproject(answer) as (client, _requests):
        with patch("src.tools.work_packages.get_client", return_value=client):
            with time_limit(HANG_LIMIT):
                text = await asyncio.wait_for(list_work_packages(details=True), SAFETY)

    reached = "unknown, the 2 s time limit of this call was reached"
    shown = text.split("### ")[1:]
    assert len(shown) == len(rows)
    for number, row in enumerate(shown, 1):
        assert f"  Open blockers: {'none visible' if unread else reached}\n" in row
        assert ("  > state\n" in row) == (number not in unread)
        assert ("  Comments: unknown, " in row) == (number in unread)
    if unread:
        assert f"  Comments: {reached}; try a smaller page_size\n" in shown[-1]


async def test_wait_for_a_place_in_the_pool_is_no_connection_time(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_CONNECT_TIMEOUT", 1)
    monkeypatch.setattr(OpenProjectClient, "_MAX_RETRIES", 1)
    answer_time = 1.5
    async with openproject(lambda method, path: answer_time) as (client, requests):
        async with shared_sessions():
            count = OpenProjectClient._MAX_CONNECTIONS + 1
            reads = [client._request("GET", f"/items/{n}") for n in range(count)]
            assert await asyncio.gather(*reads) == [{"a": 1}] * count
    assert len(requests) == count


def _limit_of_new_server(value):
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "import src.server as s; print([m.seconds for m in s.mcp.middleware"
            " if isinstance(m, s.ToolTimeLimit)])",
        ],
        env={**os.environ, "OPENPROJECT_MCP_TOOL_TIMEOUT": value},
        capture_output=True,
        text=True,
    )


async def test_retry_uses_the_dns_answer_that_came_after_the_connection_limit(
    monkeypatch,
):
    lookups = []

    async def answer_after_the_connection_limit(resolver, host, port=0, family=0):
        lookups.append(host)
        await asyncio.sleep(1.5)
        address = {"hostname": host, "host": "127.0.0.1", "port": port}
        return [{**address, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    monkeypatch.setattr(
        "aiohttp.resolver.ThreadedResolver.resolve", answer_after_the_connection_limit
    )
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", ThreadedResolver)
    monkeypatch.setattr(OpenProjectClient, "_CONNECT_TIMEOUT", 1)
    async with openproject(lambda method, path: {"id": 1}) as (client, _requests):
        client.base_url = client.base_url.replace("127.0.0.1", "op.test")
        with time_limit(LONG_LIMIT):
            assert await client._request("POST", "/items", {}) == {"id": 1}
    assert lookups == ["op.test"]


@pytest.mark.parametrize("seconds", [DEFAULT_SECONDS, 10])
def test_list_without_side_data_has_time_for_a_whole_read(seconds):
    left = seconds - list_fields._SIDE_DATA_SECONDS
    assert left >= OpenProjectClient._READ_SHARE * seconds


def test_limit_is_configurable():
    assert _limit_of_new_server("120").stdout.strip() == "[120.0]"


def test_default_limit_is_below_the_60_s_of_common_clients():
    limit = json.loads(_limit_of_new_server("").stdout)[0]
    assert 30 < limit < 60


@pytest.mark.parametrize("value", ["0", "-1", "9", "nan", "inf", "soon"])
def test_invalid_limit_stops_the_start_with_the_name_of_the_setting(value):
    result = _limit_of_new_server(value)
    assert result.returncode != 0
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in result.stderr.splitlines()[-1]
