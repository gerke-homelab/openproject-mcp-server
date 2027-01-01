"""HTTP failures reach the caller with their cause, for JSON calls and uploads."""

import json
from contextlib import asynccontextmanager

import aiohttp
import pytest

from src.client import OpenProjectClient

API_KEY = "secret-key"


class _Response:
    def __init__(self, status, body="", headers=None):
        self.status = status
        self.headers = headers or {}
        self._body = body

    async def text(self):
        return self._body

    async def read(self):
        return self._body.encode()


class _Session:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    @asynccontextmanager
    async def request(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        yield outcome

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def server(monkeypatch):
    """Queue the outcomes of the next requests; returns the session and the delays."""
    delays = []

    async def sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr("asyncio.sleep", sleep)
    monkeypatch.setattr("aiohttp.TCPConnector", lambda **kwargs: None)

    def start(*outcomes):
        session = _Session(outcomes)
        monkeypatch.setattr("aiohttp.ClientSession", lambda **kwargs: session)
        return session, delays

    return start


async def _get(client):
    return await client._request("GET", "/projects/5")


async def _upload(client):
    return await client.upload_attachment("work_packages", 5, b"data", "a.txt")


both = pytest.mark.parametrize("send", [_get, _upload], ids=["json", "upload"])


def _client(**kwargs):
    return OpenProjectClient("https://op.test", API_KEY, **kwargs)


@both
@pytest.mark.parametrize(
    ("status", "hint"),
    [(401, "check your API key"), (403, "permissions"), (404, "not found")],
)
async def test_client_error_is_raised_once_with_a_hint(server, send, status, hint):
    session, delays = server(_Response(status, '{"message": "server text"}'))

    with pytest.raises(Exception, match=hint) as error:
        await send(_client())

    assert f"API Error {status}" in str(error.value)
    assert "server text" in str(error.value)
    assert len(session.calls) == 1
    assert delays == []


@both
async def test_client_error_without_a_json_body_keeps_its_status(server, send):
    server(_Response(413, "<html>Too large</html>"))

    with pytest.raises(Exception, match="API Error 413"):
        await send(_client())


async def test_failed_upload_keeps_the_server_error(server):
    client = _client()
    server(*[_Response(503, "down")] * client._MAX_RETRIES)

    with pytest.raises(Exception, match="API Error 503"):
        await _upload(client)


@both
@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (aiohttp.ClientConnectionError("refused"), "Network error .*: refused"),
        (TimeoutError("slow"), "Timeout .*: no complete answer in"),
    ],
)
async def test_network_failure_is_raised_without_the_api_key(
    server, send, failure, message
):
    client = _client()
    server(*[failure] * client._MAX_RETRIES)

    with pytest.raises(Exception, match=message) as error:
        await send(client)

    assert API_KEY not in str(error.value)
    assert client._encode_api_key() not in str(error.value)


async def test_read_recovers_after_a_network_failure(server):
    server(aiohttp.ClientConnectionError("reset"), _Response(200, '{"id": 5}'))

    assert await _get(_client()) == {"id": 5}


async def test_rate_limited_upload_waits_as_long_as_the_server_asks(server):
    _, delays = server(
        _Response(429, headers={"Retry-After": "7"}),
        _Response(201, '{"fileSize": 4}'),
    )

    assert await _upload(_client()) == {"fileSize": 4}
    assert delays == [7.0]


@both
async def test_requests_go_through_the_configured_proxy(server, send):
    session, _ = server(_Response(200, '{"id": 5, "fileSize": 4}'))

    await send(_client(proxy="http://proxy.test:3128"))

    assert session.calls[0]["proxy"] == "http://proxy.test:3128"


async def test_empty_response_is_an_empty_result(server):
    server(_Response(204))

    assert await _get(_client()) == {}


async def test_upload_sends_the_file_with_its_metadata(server):
    session, _ = server(_Response(201, '{"fileSize": 4}'))

    await _upload(_client())

    (call,) = session.calls
    assert "Content-Type" not in call["headers"]
    assert call["headers"]["Authorization"].startswith("Basic ")
    body = call["data"]()
    parts = {part[0].headers["Content-Disposition"]: part[0] for part in body._parts}
    metadata, file = parts.values()
    assert json.loads(metadata._value)["fileName"] == "a.txt"
    assert file._value == b"data"


async def test_upload_to_an_unknown_container_sends_nothing(server):
    session, _ = server()

    with pytest.raises(ValueError, match="container_type"):
        await _client().upload_attachment("news", 5, b"data", "a.txt")

    assert session.calls == []
