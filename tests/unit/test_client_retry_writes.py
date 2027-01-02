"""A write must not be sent again when OpenProject can have processed it.

A local HTTP server plays OpenProject and the real aiohttp client talks to it.
"""

import asyncio
import json
import logging
import time
from email.utils import formatdate
from unittest.mock import AsyncMock

import aiohttp
import pytest

from src.client import (
    OpenProjectAPIError,
    OpenProjectClient,
    UnconfirmedWriteError,
    without_credentials,
)
from src.time_limit import SETTING, time_limit
from src.tools import weekly_reports
from src.utils.formatting import format_work_package_detail

WRITES = ["POST", "PATCH", "DELETE"]
OK = "ok"
HANG_AFTER_COMMIT = "hang after commit"
DROP_AFTER_COMMIT = "drop after commit"
RESET_IN_RESPONSE = "reset in response"
HTML_PAGE = "html page"
CUT_JSON = "cut json"
EMPTY_BODY = "empty body"
JSON_NULL = "json null"
JSON_LIST = "json list"
JSON_EMPTY = "json empty object"
BODIES = {
    HTML_PAGE: b"<html>sign in</html>",
    CUT_JSON: b'{"id": 1, "na',
    EMPTY_BODY: b"",
    JSON_EMPTY: b"{}",
    JSON_NULL: b"null",
    JSON_LIST: b"[1]",
}


def reply(status, commit=False, headers="", body=b"fault"):
    return (status, commit, headers, body)


class FakeOpenProject:
    """Holds items 1..n; each request uses up one scripted fault, then works."""

    client_timeout = 30.0

    def __init__(self, faults=()):
        self.faults = list(faults)
        self.items = {1: {"id": 1, "lockVersion": 0}}
        self.commits = 0
        self.requests = []
        self.heads = []
        self._writers = []
        if HANG_AFTER_COMMIT in self.faults:
            FakeOpenProject.client_timeout = 1.0

    async def __aenter__(self):
        await self.listen(0)
        return self

    async def listen(self, port):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def __aexit__(self, *exc):
        self._server.close()
        for writer in self._writers:
            writer.close()

    def _commit(self, method, data):
        if method == "POST":
            new_id = max(self.items, default=0) + 1
            self.items[new_id] = {"id": new_id, "lockVersion": 0, **(data or {})}
            self.commits += 1
            return 201, self.items[new_id]
        if 1 not in self.items:
            return 404, {"message": "not found"}
        if method == "PATCH":
            if data["lockVersion"] != self.items[1]["lockVersion"]:
                return 409, {"message": "conflict"}
            self.items[1]["lockVersion"] += 1
            self.commits += 1
        elif method == "DELETE":
            del self.items[1]
            self.commits += 1
            return 204, None
        return 200, self.items[1]

    async def _serve(self, reader, writer):
        self._writers.append(writer)
        try:
            while await self._answer(reader, writer):
                pass
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def _answer(self, reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        method = head.split(" ", 1)[0].upper()
        length = 0
        for line in head.split("\r\n"):
            if line.startswith("content-length:"):
                length = int(line.split(":")[1])
        raw = await reader.readexactly(length)
        data = json.loads(raw) if raw.startswith(b"{") else None
        if "multipart/form-data" in head:
            file = raw.rpartition(b"\r\n\r\n")[2].partition(b"\r\n--")[0]
            data = {"fileSize": len(file)}
        self.requests.append(method)
        self.heads.append(head)
        fault = self.faults.pop(0) if self.faults else OK

        if isinstance(fault, tuple):
            status, commit, headers, body = fault
            if commit:
                self._commit(method, data)
            body = b"" if status == 204 else body
            length = f"Content-Length: {len(body)}\r\n" if body else ""
            writer.write(
                f"HTTP/1.1 {status} X\r\n{headers}{length}\r\n".encode() + body
            )
            await writer.drain()
            return True

        status, item = self._commit(method, data)
        if fault == HANG_AFTER_COMMIT:
            await reader.read()
            return False
        if fault == DROP_AFTER_COMMIT:
            writer.transport.abort()
            return False
        body = b"" if item is None else json.dumps(item).encode()
        if fault in BODIES:
            status, body = 200, BODIES[fault]
        if fault == RESET_IN_RESPONSE:
            writer.write(
                b"HTTP/1.1 200 X\r\nContent-Type: application/json\r\n"
                b'Content-Length: 999\r\n\r\n{"id"'
            )
            await writer.drain()
            await asyncio.sleep(0.05)
            writer.transport.abort()
            return False
        extra = f"Content-Length: {len(body)}\r\n" if status != 204 else ""
        writer.write(f"HTTP/1.1 {status} X\r\n{extra}\r\n".encode() + body)
        await writer.drain()
        return True


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    real_timeout = aiohttp.ClientTimeout
    monkeypatch.setattr(FakeOpenProject, "client_timeout", 30.0)
    monkeypatch.setattr(
        aiohttp,
        "ClientTimeout",
        lambda total: real_timeout(total=FakeOpenProject.client_timeout),
    )
    monkeypatch.setattr(OpenProjectClient, "_BACKOFF_BASE", 0.05)


def _client(port, scheme="http"):
    return OpenProjectClient(base_url=f"{scheme}://127.0.0.1:{port}", api_key="k")


async def _call(server, method, scheme="http"):
    endpoint = "/items" if method == "POST" else "/items/1"
    data = {"lockVersion": 0} if method in ("POST", "PATCH") else None
    return await _client(server.port, scheme)._request(method, endpoint, data)


AMBIGUOUS = [
    HANG_AFTER_COMMIT,
    DROP_AFTER_COMMIT,
    reply(500, commit=True),
    reply(502, commit=True),
    reply(503, commit=True),
    reply(503),
    reply(504, commit=True),
]


@pytest.mark.parametrize("fault", AMBIGUOUS, ids=str)
@pytest.mark.parametrize("method", WRITES)
async def test_write_that_may_be_done_is_sent_once_and_reported_unknown(method, fault):
    async with FakeOpenProject([fault]) as server:
        with pytest.raises(UnconfirmedWriteError, match=r"unknown.*before you repeat"):
            await _call(server, method)
    assert server.requests == [method]
    assert server.commits <= 1


@pytest.mark.parametrize("method", WRITES)
async def test_server_error_on_a_write_does_not_advise_to_try_again(method):
    async with FakeOpenProject([reply(500)]) as server:
        with pytest.raises(UnconfirmedWriteError) as error:
            await _call(server, method)
    assert "try again" not in str(error.value)


@pytest.mark.parametrize("method", WRITES)
async def test_success_status_with_a_lost_body_is_reported_as_accepted(method):
    async with FakeOpenProject([RESET_IN_RESPONSE]) as server:
        with pytest.raises(UnconfirmedWriteError, match="accepted") as error:
            await _call(server, method)
    assert "unknown" not in str(error.value)
    assert server.requests == [method]
    assert server.commits == 1


@pytest.mark.parametrize(
    "fault", [HTML_PAGE, CUT_JSON, EMPTY_BODY, JSON_NULL, JSON_LIST, JSON_EMPTY]
)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_write_with_an_unreadable_success_answer_is_unknown(method, fault):
    async with FakeOpenProject([fault]) as server:
        with pytest.raises(
            UnconfirmedWriteError, match=r"(?s)unknown.*not a JSON object"
        ):
            await _call(server, method)
    assert server.requests == [method]


@pytest.mark.parametrize(
    "fault", [HTML_PAGE, CUT_JSON, EMPTY_BODY, JSON_NULL, JSON_LIST, JSON_EMPTY]
)
async def test_get_with_an_unreadable_success_answer_is_an_error(fault):
    async with FakeOpenProject([fault]) as server:
        with pytest.raises(Exception, match="not a JSON object") as error:
            await _call(server, "GET")
    assert not isinstance(error.value, (UnconfirmedWriteError, OpenProjectAPIError))


@pytest.mark.parametrize(
    ("method", "fault"),
    [
        ("DELETE", OK),
        ("DELETE", EMPTY_BODY),
        ("DELETE", reply(202, commit=True, body=b"null")),
        ("POST", reply(204)),
    ],
)
async def test_answer_that_has_no_body_by_design_is_a_success(method, fault):
    async with FakeOpenProject([fault]) as server:
        assert await _call(server, method) == {}


@pytest.mark.parametrize("method", [*WRITES, "GET"])
async def test_rate_limited_request_is_sent_again_after_retry_after(method):
    fault = reply(429, headers="Retry-After: 1\r\n")
    async with FakeOpenProject([fault]) as server:
        start = time.monotonic()
        await _call(server, method)
        assert time.monotonic() - start >= 1
    assert server.requests == [method, method]
    assert server.commits == (method != "GET")


@pytest.mark.parametrize("method", [*WRITES, "GET"])
async def test_long_retry_after_gives_an_error_at_once(method):
    fault = reply(429, headers="Retry-After: 3600\r\n")
    async with FakeOpenProject([fault]) as server:
        with pytest.raises(Exception, match="3600 s") as error:
            await asyncio.wait_for(_call(server, method), 2)
    assert not isinstance(error.value, (UnconfirmedWriteError, OpenProjectAPIError))
    assert server.requests == [method]


@pytest.mark.parametrize(
    "shorten",
    [
        lambda error: format_work_package_detail({}, {}, [], error),
        weekly_reports._error_summary,
    ],
    ids=["work package", "weekly report"],
)
@pytest.mark.parametrize(
    ("wait", "names_limit"), [(3600, False), (20, True)], ids=["long", "late"]
)
async def test_shortened_error_keeps_the_requested_wait(shorten, wait, names_limit):
    fault = reply(429, headers=f"Retry-After: {wait}\r\n")
    async with FakeOpenProject([fault]) as server:
        with time_limit(10), pytest.raises(Exception, match="429") as error:
            await asyncio.wait_for(_call(server, "GET"), 2)
    line = next(line for line in shorten(error.value).splitlines() if "429" in line)
    assert f"The server asks to wait {wait} s before the next request." in line
    assert (SETTING in line) is names_limit
    assert ".." not in line


@pytest.mark.parametrize("method", [*WRITES, "GET"])
async def test_refused_connection_is_tried_again(method):
    async with FakeOpenProject() as server:
        server._server.close()
        await server._server.wait_closed()
        call = asyncio.create_task(_call(server, method))
        await asyncio.sleep(0.02)
        await server.listen(server.port)
        await call
    assert server.requests == [method]


@pytest.mark.parametrize("method", WRITES)
async def test_write_that_never_connects_says_nothing_was_written(method):
    async with FakeOpenProject() as server:
        pass
    with pytest.raises(Exception, match="This request wrote nothing") as error:
        await _call(server, method)
    assert not isinstance(error.value, (UnconfirmedWriteError, OpenProjectAPIError))


async def test_timeout_before_the_request_is_sent_is_tried_again(caplog):
    FakeOpenProject.client_timeout = 1.0
    connections = []

    async def accept_and_hang(reader, writer):
        connections.append(writer)

    server = await asyncio.start_server(accept_and_hang, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    with pytest.raises(Exception, match="This request wrote nothing"):
        await _client(port, "https")._request("POST", "/items", {})
    retries = OpenProjectClient._MAX_RETRIES - 1
    repeated = [r for r in caplog.messages if f"/{retries} in " in r]
    assert len(repeated) == retries
    server.close()
    for writer in connections:
        writer.transport.abort()


@pytest.mark.parametrize(
    "fault",
    [HANG_AFTER_COMMIT, DROP_AFTER_COMMIT, RESET_IN_RESPONSE, reply(502), reply(503)],
    ids=str,
)
async def test_get_is_sent_again(fault):
    async with FakeOpenProject([fault]) as server:
        assert (await _call(server, "GET"))["id"] == 1
    assert server.requests == ["GET", "GET"]


async def test_form_post_is_sent_again_because_it_writes_nothing():
    async with FakeOpenProject([reply(502)]) as server:
        await _client(server.port)._request("POST", "/work_packages/form", {})
    assert server.requests == ["POST", "POST"]


@pytest.mark.parametrize(
    ("method", "status"), [("PATCH", 409), ("DELETE", 404), ("POST", 422)]
)
async def test_first_refusal_of_a_write_is_an_api_error_with_the_answer(method, status):
    async with FakeOpenProject([reply(status)]) as server:
        with pytest.raises(OpenProjectAPIError, match=f"API Error {status}") as error:
            await _call(server, method)
    assert error.value.response_text == "fault"
    assert error.value.status == status
    assert server.requests == [method]


@pytest.mark.parametrize(
    "fault", [HANG_AFTER_COMMIT, DROP_AFTER_COMMIT, reply(502, commit=True)], ids=str
)
async def test_upload_that_may_be_done_is_sent_once(fault):
    async with FakeOpenProject([fault]) as server:
        with pytest.raises(UnconfirmedWriteError, match="unknown"):
            await _client(server.port).upload_attachment(
                "work_packages", 1, b"data", "a.txt"
            )
    assert server.requests == ["POST"]
    assert server.commits == 1


async def test_rate_limited_upload_is_sent_again_with_its_body():
    async with FakeOpenProject([reply(429)]) as server:
        await _client(server.port).upload_attachment(
            "work_packages", 1, b"data", "a.txt"
        )
    assert server.requests == ["POST", "POST"]
    assert server.commits == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("method", [*WRITES, "UPLOAD", "FORM"])
async def test_redirected_write_is_an_error_and_is_not_followed(method, status):
    location = "Location: https://user:pw@other.test:8443/api?token=secret\r\n"
    is_unknown = method != "FORM" and status in (302, 303)
    async with FakeOpenProject([reply(status, headers=location)]) as server:
        client = _client(server.port)
        with pytest.raises(Exception, match="HTTP 30") as error:
            if method == "UPLOAD":
                await client.upload_attachment("work_packages", 1, b"data", "a.txt")
            elif method == "FORM":
                await client._request("POST", "/work_packages/form", {})
            else:
                await _call(server, method)
    text = str(error.value)
    assert f"HTTP {status} redirect to https://other.test:8443. " in text
    assert "OPENPROJECT_URL" in text
    assert "secret" not in text
    assert "pw" not in text
    assert isinstance(error.value, UnconfirmedWriteError) == is_unknown
    assert ("This request wrote nothing" in text) != is_unknown
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("headers", "target"),
    [
        ("", "an unknown address"),
        ("Location: /login\r\n", "http://127.0.0.1:"),
        ("Location: http://[bad\r\n", "an unknown address"),
    ],
)
async def test_redirect_error_names_the_target_if_there_is_one(headers, target):
    async with FakeOpenProject([reply(301, headers=headers)]) as server:
        with pytest.raises(Exception, match="This request wrote nothing") as error:
            await _call(server, "POST")
    assert f"redirect to {target}" in str(error.value)


async def test_redirect_after_a_committed_create_is_unknown():
    fault = reply(303, commit=True, headers="Location: /items/1\r\n")
    async with FakeOpenProject([fault]) as server:
        with pytest.raises(UnconfirmedWriteError, match="unknown"):
            await _call(server, "POST")
    assert server.commits == 1
    assert server.requests == ["POST"]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
async def test_get_redirect_to_another_origin_does_not_carry_the_api_key(host):
    async with FakeOpenProject() as other:
        location = f"Location: http://{host}:{other.port}/api/v3/items/1\r\n"
        async with FakeOpenProject([reply(302, headers=location)]) as server:
            assert (await _call(server, "GET"))["id"] == 1
    assert "authorization:" in server.heads[0]
    assert "authorization:" not in other.heads[0]


async def test_get_follows_a_redirect_on_the_same_origin():
    fault = reply(302, headers="Location: /api/v3/items/1\r\n")
    async with FakeOpenProject([fault]) as server:
        assert (await _call(server, "GET"))["id"] == 1
    assert "authorization:" in server.heads[1]


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("proxy_answers", [True, False])
async def test_proxy_credentials_are_not_in_an_error_or_a_log(
    scheme, proxy_answers, caplog
):
    caplog.set_level(logging.DEBUG)
    async with FakeOpenProject([reply(502)] * 9) as proxy:
        address = f"127.0.0.1:{proxy.port}"
        if not proxy_answers:
            proxy._server.close()
            await proxy._server.wait_closed()
        client = OpenProjectClient(
            f"{scheme}://op.invalid", "k", proxy=f"http://proxyuser:proxypw@{address}"
        )
        with pytest.raises(Exception) as error:
            await client._request("POST", "/items", {})
    assert f"Using proxy: http://{address}" in caplog.text
    for text in (str(error.value), caplog.text):
        assert "proxypw" not in text
        assert "proxyuser" not in text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("url='http://u:p@h:1/x'", "url='http://h:1/x'"),
        ("http://u:p@h, https://v:q@i", "http://h, https://i"),
        ("http://h/a mail a@b.test", "http://h/a mail a@b.test"),
        ("http://h/x?m=a@b.test", "http://h/x?m=a@b.test"),
        ("http://h:1/x", "http://h:1/x"),
    ],
)
def test_credentials_are_removed_from_each_url(text, expected):
    assert without_credentials(text) == expected


@pytest.mark.parametrize(
    "proxy", ["u:pw@h:1", "http://u:p w@h:1", "http://u:p/w@c#d@h:1", "http://u:pw@h:1"]
)
def test_credentials_of_a_configured_url_are_removed_in_any_form(proxy):
    scheme, separator, rest = proxy.rpartition("://")
    clean = f"{scheme}{separator}{rest.rpartition('@')[2]}"
    quoted = proxy.replace(" ", "%20")
    text = f"bad proxy {proxy!r}, sent as {quoted}"
    assert without_credentials(text, proxy) == f"bad proxy {clean!r}, sent as {clean}"


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_refused_get_is_sent_once_after_a_redirect(status):
    redirect = reply(302, headers="Location: /api/v3/items/1\r\n")
    async with FakeOpenProject([redirect, reply(status)] * 4) as server:
        with pytest.raises(OpenProjectAPIError, match=f"API Error {status}"):
            await _call(server, "GET")
    assert len(server.heads) == 2


@pytest.mark.parametrize("charset", ["", "; charset=utf-8", "; charset=zlib"])
@pytest.mark.parametrize("upload", [False, True])
async def test_error_page_that_is_not_utf8_keeps_the_result_unknown(upload, charset):
    headers = f"Content-Type: text/html{charset}\r\n"
    fault = reply(502, commit=True, headers=headers, body=b"d\xe9faut")
    async with FakeOpenProject([fault]) as server:
        client = _client(server.port)
        with pytest.raises(UnconfirmedWriteError, match=r"API Error 502: d.faut"):
            if upload:
                await client.upload_attachment("work_packages", 1, b"data", "a.txt")
            else:
                await _call(server, "POST")


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "soon", "Mon, 99 Foo 2027"])
async def test_invalid_retry_after_falls_back_to_the_backoff(value):
    fault = reply(429, headers=f"Retry-After: {value}\r\n")
    async with FakeOpenProject([fault]) as server:
        await asyncio.wait_for(_call(server, "POST"), 1)
    assert server.requests == ["POST", "POST"]


async def test_retry_after_date_is_obeyed():
    date = formatdate(time.time() + 2, usegmt=True)
    async with FakeOpenProject(
        [reply(429, headers=f"Retry-After: {date}\r\n")]
    ) as server:
        start = time.monotonic()
        await _call(server, "POST")
        assert time.monotonic() - start >= 0.9
    assert server.requests == ["POST", "POST"]


async def test_far_retry_after_date_gives_an_error_at_once():
    date = formatdate(time.time() + 3600, usegmt=True)
    async with FakeOpenProject(
        [reply(429, headers=f"Retry-After: {date}\r\n")]
    ) as server:
        with pytest.raises(Exception, match="asks to wait"):
            await asyncio.wait_for(_call(server, "POST"), 1)
    assert server.requests == ["POST"]


def test_past_retry_after_date_needs_no_wait():
    past = {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}
    assert OpenProjectClient._retry_delay(0, past) == 0


def _moved(status, path="/api/v3/moved/1"):
    return reply(status, headers=f"Location: {path}\r\n")


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("method", [*WRITES, "UPLOAD"])
async def test_write_moved_on_the_same_origin_is_done_at_the_new_address(
    method, status
):
    async with FakeOpenProject([_moved(status)]) as server:
        if method == "UPLOAD":
            await _client(server.port).upload_attachment(
                "work_packages", 1, b"data", "a.txt"
            )
        else:
            await _call(server, method)
    assert server.commits == 1
    assert len(server.requests) == 2
    assert server.requests[0] == server.requests[1]
    assert " /api/v3/moved/1 " in server.heads[1]
    assert "authorization:" in server.heads[1]


async def test_moved_write_that_may_be_done_is_not_repeated():
    async with FakeOpenProject([_moved(308), HANG_AFTER_COMMIT]) as server:
        with pytest.raises(UnconfirmedWriteError, match="unknown"):
            await _call(server, "POST")
    assert server.requests == ["POST", "POST"]
    assert server.commits == 1


async def test_endless_redirect_of_a_write_is_an_error():
    async with FakeOpenProject([_moved(308)] * 50) as server:
        with pytest.raises(Exception, match="This request wrote nothing"):
            await _call(server, "POST")
    assert len(server.requests) <= OpenProjectClient._MAX_RETRIES


async def test_write_with_a_301_on_the_same_origin_is_an_error():
    async with FakeOpenProject([_moved(301)]) as server:
        with pytest.raises(Exception, match="This request wrote nothing"):
            await _call(server, "POST")
    assert server.requests == ["POST"]


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_get_refused_at_another_origin_names_the_url_to_configure(status):
    async with FakeOpenProject([reply(status)]) as other:
        location = f"Location: http://localhost:{other.port}/api/v3/items/1\r\n"
        async with FakeOpenProject([reply(302, headers=location)]) as server:
            with pytest.raises(Exception) as error:
                await _call(server, "GET")
    assert str(error.value).endswith(
        f"OPENPROJECT_URL redirects to http://localhost:{other.port}, and no "
        f"credential is sent to another address. Correct OPENPROJECT_URL."
    )


async def test_get_refused_on_the_same_origin_does_not_blame_the_url():
    async with FakeOpenProject([_moved(302), reply(401)]) as server:
        with pytest.raises(Exception, match="API Error 401") as error:
            await _call(server, "GET")
    assert "OPENPROJECT_URL" not in str(error.value)


async def test_preferences_are_written_at_the_address_that_does_not_redirect():
    client = _client(1)
    client._request = AsyncMock(return_value={"timeZone": "Etc/UTC"})
    await client.update_my_preferences({"timeZone": "Etc/UTC"})
    await client.get_my_preferences()
    assert [call.args[:2] for call in client._request.call_args_list] == [
        ("PATCH", "/users/me/preferences"),
        ("GET", "/users/me/preferences"),
    ]


USER_TOKEN = "header.user-claims.signature"


class RemoteUser:
    """Makes calls with a user's token, and counts how often the token is fetched."""

    def __init__(self, port):
        self.fetches = 0
        self.client = OpenProjectClient(
            f"http://127.0.0.1:{port}",
            bearer_token=self._token,
            unauthorized_hint="Log in again.",
        )

    async def _token(self):
        self.fetches += 1
        return USER_TOKEN

    async def send(self, method):
        if method == "UPLOAD":
            return await self.client.upload_attachment("wiki_pages", 1, b"x", "a.txt")
        path = "/items" if method == "POST" else "/items/1"
        data = {"lockVersion": 0} if method in ("POST", "PATCH") else None
        return await self.client._request(method, path, data)


@pytest.mark.parametrize("fault", AMBIGUOUS, ids=str)
@pytest.mark.parametrize("method", [*WRITES, "UPLOAD"])
async def test_a_users_write_with_an_unknown_result_is_sent_once(method, fault):
    async with FakeOpenProject([fault]) as server:
        user = RemoteUser(server.port)
        with pytest.raises(UnconfirmedWriteError):
            await user.send(method)
    assert len(server.requests) == user.fetches == 1


@pytest.mark.parametrize("method", [*WRITES, "UPLOAD"])
async def test_a_users_write_refused_with_401_is_sent_once_and_asks_for_a_login(method):
    async with FakeOpenProject([reply(401)]) as server:
        user = RemoteUser(server.port)
        with pytest.raises(Exception, match="Log in again") as error:
            await user.send(method)
    assert not isinstance(error.value, UnconfirmedWriteError)
    assert len(server.requests) == user.fetches == 1
    assert server.commits == 0


@pytest.mark.parametrize("method", ["GET", *WRITES, "UPLOAD"])
@pytest.mark.parametrize(
    "fault", [reply(401), reply(500), HTML_PAGE, DROP_AFTER_COMMIT], ids=str
)
async def test_a_users_token_is_not_in_an_error_or_a_log(method, fault, caplog):
    caplog.set_level(logging.DEBUG)
    async with FakeOpenProject([fault] * 9) as server:
        with pytest.raises(Exception) as error:
            await RemoteUser(server.port).send(method)
    assert f"authorization: bearer {USER_TOKEN}" in server.heads[0]
    assert caplog.text
    for text in (repr(error.value), caplog.text):
        assert "signature" not in text
        assert "user-claims" not in text


@pytest.mark.parametrize("status", [302, 307])
@pytest.mark.parametrize("method", ["GET", *WRITES, "UPLOAD"])
async def test_a_users_token_does_not_go_to_another_origin(method, status):
    async with FakeOpenProject([reply(401)]) as other:
        location = f"Location: http://localhost:{other.port}/api/v3/items/1\r\n"
        async with FakeOpenProject([reply(status, headers=location)]) as server:
            with pytest.raises(Exception, match="OPENPROJECT_URL") as error:
                await RemoteUser(server.port).send(method)
    assert len(server.requests) == 1
    assert other.requests == (["GET"] if method == "GET" else [])
    assert not any("authorization:" in head for head in other.heads)
    assert "API key" not in str(error.value)


@pytest.mark.parametrize("method", [*WRITES, "UPLOAD"])
async def test_a_users_write_moved_on_the_same_origin_keeps_the_token(method):
    async with FakeOpenProject([_moved(307), reply(403)]) as server:
        user = RemoteUser(server.port)
        with pytest.raises(Exception, match="403"):
            await user.send(method)
    assert [f"bearer {USER_TOKEN}" in head for head in server.heads] == [True, True]
    assert user.fetches == 1
