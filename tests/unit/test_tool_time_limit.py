"""One tool call ends inside its time limit, whatever its requests do.

A local HTTP server plays OpenProject and the real aiohttp client talks to it.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from fastmcp import Client, FastMCP

from src.client import OpenProjectClient, UnconfirmedWriteError
from src.server import ToolTimeLimit, mcp
from src.time_limit import time_limit
from src.utils.sessions import shared_sessions

LIMIT = 0.6
HANG = "hang"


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


@pytest.fixture(autouse=True)
def short_backoff(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0.05)


async def test_read_that_hangs_ends_at_the_limit_and_says_what_to_do():
    async with openproject(lambda method, path: HANG) as (client, _requests):
        start = time.monotonic()
        with (
            time_limit(LIMIT),
            pytest.raises(Exception, match=r"time limit of 0\.6 s") as error,
        ):
            await client._request("GET", "/items")
    assert time.monotonic() - start < LIMIT + 0.5
    assert "/api/v3/items" in str(error.value)
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in str(error.value)


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
async def test_write_that_hangs_at_the_limit_is_reported_unconfirmed(method):
    async with openproject(lambda method, path: HANG) as (client, requests):
        with (
            time_limit(LIMIT),
            pytest.raises(
                UnconfirmedWriteError, match=r"(?s)before you repeat.*time limit"
            ),
        ):
            await client._request(method, "/items/1")
    assert requests == [f"{method} /items/1"]


@pytest.mark.parametrize("method", ["GET", "PATCH"])
async def test_no_request_is_sent_after_the_limit(method):
    async with openproject(lambda method, path: {"id": 1}) as (client, requests):
        with time_limit(0.01):
            await asyncio.sleep(0.02)
            with pytest.raises(Exception, match="time limit") as error:
                await client._request(method, "/items/1")
    assert requests == []
    assert not isinstance(error.value, UnconfirmedWriteError)
    assert ("Nothing was written" in str(error.value)) == (method == "PATCH")


async def test_wait_that_does_not_fit_in_the_limit_fails_at_once():
    answer = (429, "Retry-After: 20\r\n")
    async with openproject(lambda method, path: answer) as (client, requests):
        start = time.monotonic()
        with time_limit(5), pytest.raises(Exception, match=r"429[\s\S]*time limit"):
            await client._request("GET", "/items")
    assert time.monotonic() - start < 2
    assert len(requests) == 1


async def test_requests_of_one_call_share_the_limit():
    server = FastMCP("test")
    server.add_middleware(ToolTimeLimit(LIMIT))

    async with openproject(lambda method, path: HANG) as (client, requests):

        @server.tool
        async def three_requests() -> str:
            for _ in range(2):
                with pytest.raises(Exception, match="time limit"):
                    await client._request("GET", "/items")
            results = await asyncio.gather(
                client._request("GET", "/items"), return_exceptions=True
            )
            return str(results[0])

        async with Client(server) as caller:
            for _ in range(2):
                start = time.monotonic()
                result = await caller.call_tool("three_requests")
                assert time.monotonic() - start < LIMIT + 0.5
                assert "time limit" in result.content[0].text
    assert requests == ["GET /items"] * 2


async def test_work_package_is_returned_when_only_its_activities_hang():
    def answer(method, path):
        if path.endswith("/activities"):
            return HANG
        return {"id": 7, "subject": "kept", "_embedded": {"elements": []}}

    limits = [m for m in mcp.middleware if isinstance(m, ToolTimeLimit)]
    async with openproject(answer) as (client, _requests):
        with (
            patch("src.tools.work_packages.get_client", return_value=client),
            patch.object(limits[0], "seconds", LIMIT),
        ):
            async with Client(mcp) as caller:
                result = await caller.call_tool(
                    "get_work_package", {"work_package_id": 7}
                )
    assert "kept" in result.content[0].text


async def test_connection_that_hangs_ends_before_the_read_timeout(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "_CONNECT_TIMEOUT", 0.1)
    connections = []

    async def accept_and_hang(reader, writer):
        connections.append(writer)

    server = await asyncio.start_server(accept_and_hang, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = OpenProjectClient(base_url=f"https://127.0.0.1:{port}", api_key="k")
    start = time.monotonic()
    with pytest.raises(
        Exception, match=r"no connection[\s\S]*OPENPROJECT_URL[\s\S]*Nothing was"
    ):
        await client._request("POST", "/items")
    assert time.monotonic() - start < 3
    assert len(connections) == OpenProjectClient._MAX_RETRIES
    server.close()
    for writer in connections:
        writer.transport.abort()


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


def test_limit_is_configurable():
    assert _limit_of_new_server("120").stdout.strip() == "[120.0]"


def test_default_limit_is_below_the_60_s_of_common_clients():
    limit = json.loads(_limit_of_new_server("").stdout)[0]
    assert 30 < limit < 60


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "soon"])
def test_invalid_limit_stops_the_start_with_the_name_of_the_setting(value):
    result = _limit_of_new_server(value)
    assert result.returncode != 0
    assert "OPENPROJECT_MCP_TOOL_TIMEOUT" in result.stderr.splitlines()[-1]
