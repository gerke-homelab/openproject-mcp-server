"""What a request may cost the server, with and without a login."""

import asyncio
import base64
import json
import socket
import time
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace

import httpx2
import pytest
from fastmcp.server.auth import AccessToken
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from remote_harness import Login, RemoteServer, whoami
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from src import limits
from src.limits import RequestGuard

MEBIBYTE = 1024 * 1024
OAUTH_PATHS = ["/register", "/token", "/consent", "/authorize"]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    server = RemoteServer(tmp_path_factory.mktemp("limits"))
    try:
        server.start()
        server.wait_until_ready()
        yield server
    finally:
        server.stop()


async def _echo(scope, receive, send):
    size = len(await Request(scope, receive).body())
    await PlainTextResponse(f"{scope['path']} {size}")(scope, receive, send)


def guarded(app=_echo):
    transport = httpx2.ASGITransport(app=RequestGuard(app, mcp_path="/mcp"))
    return httpx2.AsyncClient(transport=transport, base_url="http://mcp.example.com")


async def chunks(size):
    for _ in range(size // 1024):
        yield b"a" * 1024


@pytest.mark.parametrize("path", [*OAUTH_PATHS, "/anything", "/healthz"])
async def test_a_body_over_the_limit_is_refused_however_it_is_sent(path):
    async with guarded() as http:
        declared = await http.post(path, content=b"a" * (65 * 1024))
        streamed = await http.post(path, content=chunks(65 * 1024))
    assert (declared.status_code, streamed.status_code) == (413, 413)


async def test_a_body_within_the_limit_arrives_whole():
    async with guarded() as http:
        assert (await http.post("/token", content=b"a" * 60000)).text == "/token 60000"
        attachment = await http.post("/mcp", content=b"a" * (15 * MEBIBYTE))
    assert attachment.text == f"/mcp {15 * MEBIBYTE}"


async def test_an_mcp_body_over_its_limit_is_refused():
    async with guarded() as http:
        too_big = await http.post("/mcp", content=b"a" * (17 * MEBIBYTE))
    assert too_big.status_code == 413


@pytest.mark.parametrize("value", ["[]", "{}", "0", '""', '{"a":{"b":0}}', "[[[[]]]]"])
async def test_a_body_with_very_many_json_values_is_refused(value):
    values = 3 * MEBIBYTE // (len(value) + 1)
    async with guarded() as http:
        many = await http.post("/mcp", content=f"[{','.join([value] * values)}]")
        few = await http.post("/mcp", content=f"[{','.join([value] * 10000)}]")
    assert (many.status_code, few.status_code) == (413, 200)


async def _echo_for_user(scope, receive, send):
    name = Request(scope).headers["x-user"]
    access = AccessToken(
        token="t", client_id="c", scopes=[], claims={"iss": "i", "sub": name}
    )
    scope["user"] = AuthenticatedUser(access)
    await _echo(scope, receive, send)


class Uploads:
    """MCP requests whose bodies stay unfinished until the end of the block."""

    def __init__(self, http):
        self._http = http
        self._end = asyncio.Event()
        self._tasks = []

    async def start(self, user, mebibytes, content=b"a" * MEBIBYTE):
        sent = asyncio.Event()

        async def body():
            for _ in range(mebibytes):
                yield content
            sent.set()
            await self._end.wait()

        task = asyncio.create_task(post_as(self._http, user, body()))
        task.add_done_callback(lambda _: sent.set())
        self._tasks.append(task)
        await sent.wait()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self._end.set()
        self.statuses = [r.status_code for r in await asyncio.gather(*self._tasks)]


def post_as(http, user, content):
    return http.post("/mcp", content=content, headers={"x-user": user})


async def test_large_bodies_of_one_user_leave_room_for_another_user():
    async with guarded(_echo_for_user) as http:
        async with Uploads(http) as uploads:
            for _ in range(2):
                await uploads.start("bob", 16)
            large = await post_as(http, "alice", b"a" * (7 * MEBIBYTE))
        again = await post_as(http, "bob", b"a" * (15 * MEBIBYTE))
    assert large.status_code == 200
    assert uploads.statuses == [200, 503]
    assert again.status_code == 200


async def test_small_bodies_pass_while_large_ones_fill_the_memory():
    async with guarded(_echo_for_user) as http:
        async with Uploads(http) as uploads:
            await uploads.start("bob", 16)
            await uploads.start("carol", 8)
            small = await post_as(http, "alice", b"a" * 30000)
            large = await post_as(http, "alice", b"a" * (2 * MEBIBYTE))
    assert uploads.statuses == [200, 200]
    assert small.status_code == 200
    assert large.status_code == 503
    assert "retry-after" in large.headers


async def test_bodies_with_many_json_values_fill_the_memory_together():
    values = b"[]," * 100000
    async with guarded(_echo_for_user) as http:
        async with Uploads(http) as uploads:
            for user in ("bob", "bob", "carol", "dave"):
                await uploads.start(user, 1, values)
            large = await post_as(http, "alice", values)
            small = await post_as(http, "alice", values[:300])
    assert uploads.statuses == [200, 200, 200, 503]
    assert (large.status_code, small.status_code) == (503, 200)


async def test_a_body_that_does_not_arrive_in_time_is_refused(monkeypatch):
    monkeypatch.setattr(limits, "BODY_SECONDS", 0.1)

    async def stalled():
        yield b"a"
        await asyncio.sleep(5)

    async with guarded() as http:
        started = time.monotonic()
        response = await http.post("/register", content=stalled())
    assert response.status_code == 408
    assert time.monotonic() - started < 5


async def test_the_oldest_unfinished_body_ends_when_too_many_wait(monkeypatch):
    monkeypatch.setattr(limits, "UNFINISHED_BODIES", 2)
    end = asyncio.Event()

    async def slow():
        while not end.is_set():
            yield b"a"
            await asyncio.sleep(0.01)

    async with guarded() as http:
        waiting = []
        for _ in range(3):
            waiting.append(asyncio.create_task(http.post("/token", content=slow())))
            await asyncio.sleep(0.1)
        oldest = await asyncio.wait_for(waiting[0], 2)
        end.set()
        others = await asyncio.gather(*waiting[1:])
    assert oldest.status_code == 408
    assert [response.status_code for response in others] == [200, 200]


async def test_a_long_query_is_refused():
    async with guarded() as http:
        assert (await http.get(f"/authorize?state={'s' * 5000}")).status_code == 414


@pytest.mark.parametrize(
    ("path", "last_answer"),
    [("/register", 429), ("/authorize", 429), ("/auth/callback", 429), ("/token", 200)],
)
async def test_logins_are_limited_but_token_refreshes_are_not(
    path, last_answer, monkeypatch
):
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=lambda: 0.0))
    async with guarded() as http:
        answers = [(await http.post(path)).status_code for _ in range(700)]
    assert (answers[0], answers[-1]) == (200, last_answer)


def test_a_long_state_is_refused_before_it_is_stored(server):
    client = httpx2.post(
        f"{server.url}/register",
        json={
            "redirect_uris": ["http://localhost:9/cb"],
            "token_endpoint_auth_method": "none",
        },
    ).json()
    form = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": "http://localhost:9/cb",
        "code_challenge": "x" * 43,
        "code_challenge_method": "S256",
    }

    def transactions():
        return len(list(server.data_dir.rglob("*transactions*/*")))

    before = transactions()
    refused = httpx2.post(f"{server.url}/authorize", data=form | {"state": "s" * 3000})
    assert "error=invalid_request" in refused.headers["location"]
    assert transactions() == before
    accepted = httpx2.post(f"{server.url}/authorize", data=form | {"state": "s" * 900})
    assert "/consent" in accepted.headers["location"]
    assert transactions() > before


def test_a_registration_is_small(server):
    response = httpx2.post(
        f"{server.url}/register",
        json={"client_name": "a" * 9000, "redirect_uris": ["http://localhost:9/cb"]},
    )
    assert response.status_code == 413


def test_mcp_does_not_wait_for_the_body_of_a_request_without_a_login(server):
    host, port = server.url.removeprefix("http://").split(":")
    for credential in ("", "Authorization: Bearer garbage\r\n"):
        with socket.create_connection((host, int(port)), timeout=5) as s:
            s.sendall(
                f"POST /mcp HTTP/1.1\r\nHost: {host}:{port}\r\n{credential}"
                f"Content-Length: {8 * MEBIBYTE}\r\n\r\npartial".encode()
            )
            assert b" 401 " in s.recv(100)


@pytest.mark.parametrize("path", ["/token", "/register", "/consent"])
def test_a_caller_that_leaves_early_costs_one_log_line(server, path):
    host, port = server.url.removeprefix("http://").split(":")
    before = len(server.log())
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(
            f"POST {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
            "Content-Type: application/x-www-form-urlencoded\r\n"
            "Content-Length: 500\r\n\r\npartial".encode()
        )
        time.sleep(0.5)
    deadline = time.monotonic() + 20
    while f"request to {path} ended" not in server.log()[before:]:
        assert time.monotonic() < deadline, server.log()[before:]
        time.sleep(0.05)
    time.sleep(0.2)
    lines = server.log()[before:].splitlines()
    assert not [line for line in lines if "DEBUG" not in line][1:]


async def test_a_logged_in_user_can_send_a_large_attachment(server):
    login = Login(server, "alice")
    async with server.client(login) as client:
        await whoami(client)
        content = base64.b64encode(b"x" * (9 * MEBIBYTE)).decode()
        result = await client.call_tool(
            "upload_attachment",
            {
                "input": {
                    "container_type": "work_packages",
                    "container_id": 1,
                    "file_content_base64": content,
                    "filename": "large.bin",
                }
            },
        )
    assert "uploaded" in result.content[0].text.lower()


async def access_token(server, user):
    login = Login(server, user)
    async with server.client(login) as client:
        await whoami(client)
    return await login.access_token()


def post_raw(http, url, token, content):
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    return http.post(f"{url}/mcp", content=content, headers=headers)


WHO_AM_I = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "check_permissions", "arguments": {}},
    }
)


@pytest.mark.parametrize(("start", "end"), [("[", "]"), ('{"a":', "}")])
async def test_very_deep_json_gets_an_error_and_the_server_goes_on(server, start, end):
    token = await access_token(server, "alice")
    async with httpx2.AsyncClient(timeout=30) as http:
        for depth in (1000, 100000):
            deep = WHO_AM_I.replace("{}", f'{{"x":{start * depth}0{end * depth}}}')
            response = await post_raw(http, server.url, token, deep)
            assert response.status_code == 400
        assert "alice" in (await post_raw(http, server.url, token, WHO_AM_I)).text


async def test_the_server_counts_large_bodies_for_each_user(server):
    tokens = {user: await access_token(server, user) for user in ("alice", "bob")}

    async with httpx2.AsyncClient(timeout=30) as http:
        end = asyncio.Event()
        sent = asyncio.Event()

        async def unfinished():
            for _ in range(16):
                yield b" " * MEBIBYTE
            sent.set()
            await end.wait()

        held = asyncio.create_task(
            post_raw(http, server.url, tokens["bob"], unfinished())
        )
        await sent.wait()
        other_user = await post_raw(
            http, server.url, tokens["alice"], b" " * (7 * MEBIBYTE)
        )
        same_user = await post_raw(http, server.url, tokens["bob"], b" " * MEBIBYTE)
        end.set()
        await asyncio.gather(held, return_exceptions=True)
    assert other_user.status_code < 500
    assert same_user.status_code == 503


@asynccontextmanager
async def direct(server):
    yield server.url


@asynccontextmanager
async def through_a_proxy(server):
    """Open one connection to the server for each caller, and buffer nothing."""
    host, port = server.url.removeprefix("http://").split(":")

    async def copy(reader, writer):
        with suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()

    async def relay(reader, writer):
        server_reader, server_writer = await asyncio.open_connection(host, int(port))
        await asyncio.gather(copy(reader, server_writer), copy(server_reader, writer))

    async with await asyncio.start_server(relay, host) as proxy:
        yield f"http://{host}:{proxy.sockets[0].getsockname()[1]}"


@pytest.mark.parametrize("way", [direct, through_a_proxy])
async def test_callers_that_stall_leave_room_for_everybody_else(server, way):
    token = await access_token(server, "alice")
    public_host = server.url.removeprefix("http://")
    async with way(server) as url, httpx2.AsyncClient(timeout=30) as http:
        http.headers["Host"] = public_host
        host, port = url.removeprefix("http://").split(":")
        stalled = []
        for _ in range(260):
            _, writer = await asyncio.open_connection(host, int(port))
            writer.write(
                f"POST /token HTTP/1.1\r\nHost: {public_host}\r\n"
                "Content-Type: application/x-www-form-urlencoded\r\n"
                "Content-Length: 500\r\n\r\npartial".encode()
            )
            stalled.append(writer)
            await asyncio.sleep(0.005)
        healthy, answers, refreshes = [], [], []
        form = {"grant_type": "refresh_token", "refresh_token": "x", "client_id": "x"}
        for _ in range(5):
            healthy.append((await http.get(f"{url}/healthz")).status_code)
            answers.append((await post_raw(http, url, token, WHO_AM_I)).status_code)
            refreshes.append((await http.post(f"{url}/token", data=form)).status_code)
            await asyncio.sleep(0.1)
        for writer in stalled:
            writer.close()
    assert healthy == answers == [200] * 5
    assert refreshes == [401] * 5
