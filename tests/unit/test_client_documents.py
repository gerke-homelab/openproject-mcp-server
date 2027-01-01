"""A client ID that is a URL: which hosts the server asks, and at what cost."""

import asyncio
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import fastmcp
import httpx2
import pytest
from fastmcp.server.auth import TokenVerificationError
from starlette.applications import Starlette

from src import client_documents
from src.limits import RequestGuard
from src.login import LoginProxy, ProviderTokenVerifier

CLAUDE = "https://claude.ai/oauth/claude-code-client-metadata"
KNOWN = [
    CLAUDE,
    "https://claude.ai/oauth/mcp-oauth-client-metadata",
    "https://vscode.dev/oauth/client-metadata.json",
    "https://insiders.vscode.dev/oauth/client-metadata.json",
]
OTHER_URLS = [
    "https://evil.example/oauth/client",
    "https://claude.ai.evil.example/oauth/client",
    "https://evil-claude.ai/oauth/client",
    "https://sub.claude.ai/oauth/client",
    "https://claude.ai@evil.example/oauth/client",
    "https://user@claude.ai/oauth/client",
    "https://claude.ai:8443/oauth/client",
    "https://claude.ai:443/oauth/client",
    "https://claude.ai\\@evil.example/oauth/client",
    "https:\t//evil.example/oauth/client",
    " https://evil.example/oauth/client",
    "HTTPS://evil.example/oauth/client",
    "https://127.0.0.1/oauth/client",
    "https://[::1]/oauth/client",
    "https://[evil/oauth/client",
    "http://claude.ai/oauth/client",
    "//evil.example/oauth/client",
]
AUTHORIZE = {
    "response_type": "code",
    "redirect_uri": "http://localhost:3118/callback",
    "code_challenge": "x" * 43,
    "code_challenge_method": "S256",
}


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path)
    return LoginProxy(
        upstream_authorization_endpoint="https://login.example.com/authorize",
        upstream_token_endpoint="https://login.example.com/token",
        upstream_client_id="mcp-client",
        upstream_client_secret="s" * 32,
        token_verifier=ProviderTokenVerifier(
            jwks_uri="https://login.example.com/jwks",
            issuer="https://login.example.com/",
            audience="mcp-client",
            algorithm="RS256",
        ),
        base_url="https://mcp.example.com",
        jwt_signing_key="k" * 32,
    )


@pytest.fixture
def http(proxy):
    app = Starlette(routes=proxy.get_routes("/mcp"))
    app.add_middleware(RequestGuard, mcp_path="/mcp")
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://mcp.example.com"
    )


@pytest.fixture
def network(monkeypatch):
    return Network(monkeypatch)


class Network:
    """A name server and web servers that the test controls."""

    def __init__(self, monkeypatch):
        self.names = []
        self.requests = []
        self.silent = set()
        self.respond = self._document
        self.release = threading.Event()
        network = self

        def getaddrinfo(host, port, *_args, **_kwargs):
            network.names.append(host)
            if host in network.silent:
                network.release.wait(30)
                raise socket.gaierror("no answer")
            address = ("93.184.216.34", port)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)]

        async def handle(_transport, request):
            network.requests.append(request.headers["host"])
            return network.respond(request)

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle)

    def _document(self, request):
        return self.document(f"https://{request.headers['host']}{request.url.path}")

    @staticmethod
    def document(client_id):
        document = {
            "client_id": client_id,
            "client_name": "a client",
            "redirect_uris": ["http://localhost/callback"],
            "token_endpoint_auth_method": "none",
        }
        return httpx2.Response(
            200,
            headers={"cache-control": "no-store"},
            content=json.dumps(document).encode(),
        )


@pytest.fixture
async def one_resolver_thread():
    with ThreadPoolExecutor(1) as threads:
        asyncio.get_running_loop().set_default_executor(threads)
        yield


def ask_for_token(http, client_id):
    form = {"grant_type": "refresh_token", "refresh_token": "x", "client_id": client_id}
    return http.post("/token", data=form)


@pytest.mark.parametrize("url", KNOWN)
async def test_a_document_of_a_known_host_describes_a_client(proxy, network, url):
    client = await proxy.get_client(url)
    assert client.client_name == "a client"
    assert network.names == [urlsplit(url).hostname]


async def test_any_other_url_is_an_unknown_client_and_causes_no_lookup(http, network):
    for client_id in OTHER_URLS:
        page = await http.get("/authorize", params=AUTHORIZE | {"client_id": client_id})
        token = await ask_for_token(http, client_id)
        assert (page.status_code, token.status_code) == (400, 401), client_id
        assert token.json()["error"] == "invalid_client"
    assert network.names == network.requests == []


async def test_a_redirect_of_a_document_is_not_followed(proxy, network):
    network.respond = lambda _: httpx2.Response(
        302, headers={"location": "https://evil.example/oauth/client"}
    )
    assert await proxy.get_client(CLAUDE) is None
    assert network.names == network.requests == ["claude.ai"]


@pytest.mark.parametrize("url", [f"{CLAUDE}/", f"{CLAUDE}////", f"{CLAUDE}?a=1"])
async def test_a_document_must_name_exactly_the_url_that_was_read(proxy, network, url):
    network.respond = lambda _: network.document(CLAUDE)
    assert await proxy.get_client(url) is None
    assert await proxy.get_client(CLAUDE) is not None


@pytest.mark.parametrize("flood_first", [True, False])
async def test_invented_urls_take_few_places_and_none_of_a_real_client(
    proxy, network, flood_first
):
    invented = [f"https://vscode.dev/oauth/{i}" for i in range(50)]
    for url in invented + KNOWN if flood_first else KNOWN + invented:
        assert await proxy.get_client(url) is not None
    network.respond = lambda _: httpx2.Response(500)
    real = [await proxy.get_client(url) for url in KNOWN]
    others = [await proxy.get_client(url) for url in invented]
    assert [client and client.client_id for client in real] == KNOWN
    assert len([client for client in others if client]) < 20


async def test_names_that_do_not_resolve_leave_other_lookups_alone(
    http, network, one_resolver_thread
):
    network.silent = {"claude.ai"}
    urls = [f"https://claude.ai/{i}" for i in range(20)]
    asked = [asyncio.create_task(ask_for_token(http, url)) for url in urls]
    try:
        await asyncio.sleep(0.2)
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(5):
            await loop.getaddrinfo("openproject.example.com", 443)
    finally:
        network.release.set()
        answers = await asyncio.gather(*asked)
    statuses = [answer.status_code for answer in answers]
    assert statuses.count(503) > len(statuses) / 2
    assert set(statuses) == {401, 503}


async def test_a_silent_name_keeps_no_caller_waiting_for_long(
    proxy, network, monkeypatch
):
    monkeypatch.setattr(client_documents, "WAIT_SECONDS", 0.1)
    network.silent = {"claude.ai"}
    started = time.monotonic()
    try:
        with pytest.raises(TokenVerificationError):
            await proxy.get_client(CLAUDE)
    finally:
        network.release.set()
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("is_silent", [True, False])
async def test_a_client_stays_known_while_its_document_cannot_be_read(
    proxy, network, is_silent
):
    vscode = "https://vscode.dev/oauth/client-metadata.json"
    assert await proxy.get_client(vscode) is not None
    network.silent = {"vscode.dev"} if is_silent else set()
    network.respond = lambda _: httpx2.Response(500)
    others = [
        asyncio.create_task(proxy.get_client(f"https://vscode.dev/{i}"))
        for i in range(8)
    ]
    try:
        await asyncio.sleep(0.1)
        client = await proxy.get_client(vscode)
    finally:
        network.release.set()
        await asyncio.gather(*others, return_exceptions=True)
    assert client.client_id == vscode
