"""HTTP mode end to end: a real server process, a real MCP client with OAuth."""

import asyncio
import re
import time
from types import SimpleNamespace
from urllib.parse import urlencode

import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fake_identity import EXCHANGE, MCP_CLIENT
from live_shapes import activity, collection, relation, work_package
from remote_harness import (
    CLAUDE_CLIENTS,
    FAST_PINGS,
    GITHUB_WORKFLOW,
    OFFLINE_CLIENT_METADATA_START,
    SHARED_CLIENT_START,
    Browser,
    Login,
    RemoteServer,
    ask,
    whoami,
)


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    good = RemoteServer(
        tmp_path_factory.mktemp("good"), FAST_PINGS + OFFLINE_CLIENT_METADATA_START
    )
    shared = RemoteServer(tmp_path_factory.mktemp("shared"), SHARED_CLIENT_START)
    shared.environment = {
        name: value
        for name, value in shared.environment.items()
        if not name.startswith("OPENPROJECT_MCP_GITHUB_")
    }
    try:
        for server in (good, shared):
            server.start()
        for server in (good, shared):
            server.wait_until_ready()
        yield good, shared
    finally:
        for server in (good, shared):
            server.stop()


@pytest.fixture
def server(servers):
    good = servers[0]
    yield good
    good.idp.ttl = 3600
    good.idp.refuse_exchange = None
    good.idp.refuse_refresh = None
    good.idp.omits_exchanged_scope = False
    good.idp.granted_api_scope = "api_v3"
    good.idp.is_down = False
    good.openproject.resources = {}


def authorize_url(server, **query):
    defaults = {
        "response_type": "code",
        "state": "client-state",
        "code_challenge": "x" * 43,
        "code_challenge_method": "S256",
        "scope": "openid offline_access",
    }
    return f"{server.url}/authorize?{urlencode(defaults | query)}"


def register(server, redirect_uri):
    return httpx2.post(
        f"{server.url}/register",
        json={
            "client_name": "a client",
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
        },
    )


async def refresh(server, http, tokens, client_id, **form):
    return await http.post(
        f"{server.url}/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens.refresh_token,
            "client_id": client_id,
        }
        | form,
    )


async def logged_in(server, user):
    """Log in and return the tokens and the client ID that a client would keep."""
    login = Login(server, user)
    async with server.client(login) as client:
        assert await whoami(client) == user
    store = login.token_storage_adapter
    return await store.get_tokens(), (await store.get_client_info()).client_id


def test_a_request_without_a_token_is_told_where_to_log_in(server):
    response = server.post()
    assert response.status_code == 401
    found = re.search(
        r'resource_metadata="([^"]+)"', response.headers["www-authenticate"]
    )
    resource = httpx2.get(found.group(1)).json()
    assert resource["resource"] == f"{server.url}/mcp"
    assert [s.rstrip("/") for s in resource["authorization_servers"]] == [server.url]


def test_metadata_offers_what_mcp_clients_need(server):
    metadata = httpx2.get(f"{server.url}/.well-known/oauth-authorization-server").json()
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert metadata["client_id_metadata_document_supported"] is True
    assert "none" in metadata["token_endpoint_auth_methods_supported"]
    assert metadata["registration_endpoint"] == f"{server.url}/register"


def test_health_needs_no_login(server):
    assert httpx2.get(f"{server.url}/healthz").json() == {"status": "ok"}


def test_a_foreign_host_is_refused(server):
    assert server.post(Host="evil.example").status_code == 421


def test_a_foreign_origin_is_refused(server):
    assert server.post(Origin="https://evil.example").status_code == 403


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_the_mcp_path_works_with_and_without_a_last_slash(server, path):
    response = httpx2.post(f"{server.url}{path}", json={})
    assert response.status_code == 401
    assert "location" not in response.headers


def test_vscode_can_register_all_its_callbacks(server):
    response = httpx2.post(
        f"{server.url}/register",
        json={
            "client_name": "Visual Studio Code",
            "redirect_uris": [
                "https://insiders.vscode.dev/redirect",
                "https://vscode.dev/redirect",
                "http://127.0.0.1/",
                "http://127.0.0.1:33418/",
            ],
            "application_type": "native",
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://evil.example/callback",
        "https://claude.ai.evil.example/api/mcp/auth_callback",
        "http://localhost@evil.example/callback",
    ],
)
def test_registration_refuses_a_foreign_redirect_uri(server, redirect_uri):
    assert register(server, redirect_uri).status_code == 400


def test_the_hosted_claude_callback_can_register(server):
    callback = "https://claude.ai/api/mcp/auth_callback"
    assert register(server, callback).status_code == 201


async def test_authorize_refuses_a_redirect_uri_that_was_not_registered(server):
    client_id = register(server, "http://localhost:9/cb").json()["client_id"]
    url = authorize_url(
        server, client_id=client_id, redirect_uri="https://evil.example/cb"
    )
    async with httpx2.AsyncClient() as http:
        assert (await http.get(url)).status_code == 400


@pytest.mark.parametrize(
    ("client_id", "redirect_uri"),
    list(
        zip(
            CLAUDE_CLIENTS,
            [
                "http://localhost:3118/callback",
                "https://claude.ai/api/mcp/auth_callback",
            ],
            strict=True,
        )
    ),
)
async def test_claude_logs_in_with_its_metadata_document(
    server, client_id, redirect_uri
):
    browser = Browser(server, "alice")
    query = {"client_id": client_id, "redirect_uri": redirect_uri}
    back = await browser.open(authorize_url(server, **query), redirect_uri)
    assert "code=" in back
    assert CLAUDE_CLIENTS[client_id]["client_name"] in browser.consent_page

    foreign = query | {"redirect_uri": "https://evil.example/cb"}
    async with httpx2.AsyncClient() as http:
        response = await http.get(authorize_url(server, **foreign))
    assert response.status_code == 400


async def test_a_login_makes_tools_act_as_the_user(server):
    login = Login(server, "alice")
    server.openproject.callers.clear()
    async with server.client(login) as client:
        assert await whoami(client) == "alice"
        assert "**User**: alice" in await ask(client, "test_connection")
    assert set(server.openproject.callers) == {"alice"}
    assert "client-of-alice" in login.browser.consent_page
    assert "localhost" in login.browser.consent_page


async def test_admin_tools_stay_off_if_writes_are_enabled(server):
    async with server.client(Login(server, "alice")) as client:
        tools = {tool.name for tool in await client.list_tools()}
    assert "create_work_package" in tools
    assert not tools & {
        "create_user",
        "update_user",
        "create_project",
        "delete_project",
    }


async def test_http_server_is_read_only_by_default(tmp_path):
    read_only = RemoteServer(tmp_path)
    del read_only.environment["OPENPROJECT_MCP_ENABLE_WRITE"]
    try:
        read_only.start()
        read_only.wait_until_ready()
        async with read_only.client(Login(read_only, "alice")) as client:
            tools = {tool.name for tool in await client.list_tools()}
    finally:
        read_only.stop()
    assert "get_work_package" in tools
    assert not tools & {"create_work_package", "add_work_package_comment"}


async def who_answers(server):
    """Each user's answers, from calls that two users make at the same time."""
    users = ("alice", "bob")
    logins = [Login(server, user) for user in users]
    async with server.client(logins[0]) as alice, server.client(logins[1]) as bob:
        answers = await asyncio.gather(
            *(whoami(client) for _ in range(15) for client in (alice, bob))
        )
    return {user: set(answers[i::2]) for i, user in enumerate(users)}


async def test_two_users_at_the_same_time_never_share_an_identity(server):
    assert await who_answers(server) == {"alice": {"alice"}, "bob": {"bob"}}


async def test_the_isolation_check_notices_a_shared_client(servers):
    answers = await who_answers(servers[1])
    assert answers != {"alice": {"alice"}, "bob": {"bob"}}


def work_package_of(user):
    wp = work_package(7, f"subject for {user}", customField3="5")
    wp["_links"]["schema"] = {"href": "/api/v3/work_packages/schemas/7"}
    ends = ((7, "Here"), (8, f"relation for {user}"))
    wp["_embedded"] = {
        "relations": collection(relation(1, "relates", "relates", *ends))
    }
    return wp


async def test_two_users_at_the_same_time_share_no_answer_connection_or_cookie(server):
    openproject = server.openproject
    openproject.callers_by_connection.clear()
    openproject.cookies.clear()
    openproject.resources = {
        "/work_packages/7": work_package_of,
        "/work_packages/7/activities": lambda user: collection(
            activity(1, 5, f"comment for {user}")
        ),
        "/work_packages/schemas/7": lambda user: {
            "customField3": {"name": f"field for {user}"}
        },
    }
    users = ("alice", "bob")
    logins = [Login(server, user) for user in users]
    async with server.client(logins[0]) as alice, server.client(logins[1]) as bob:
        answers = await asyncio.gather(
            *(
                ask(client, "get_work_package", {"work_package_id": 7})
                for _ in range(15)
                for client in (alice, bob)
            )
        )

    for i, (user, other) in enumerate((users, users[::-1])):
        (answer,) = set(answers[i::2])
        for part in ("subject", "comment", "field", "relation"):
            assert f"{part} for {user}" in answer
        assert other not in answer
    callers = openproject.callers_by_connection.values()
    assert {len(set(users)) for users in callers} == {1}
    assert max(len(users) for users in callers) > 1
    assert openproject.cookies == {""}


async def test_every_tool_call_exchanges_the_token_again(server):
    async with server.client(Login(server, "bob")) as client:
        before = server.idp.count(EXCHANGE, "bob")
        await whoami(client)
        await whoami(client)
    assert server.idp.count(EXCHANGE, "bob") == before + 2


async def test_an_expired_token_is_refreshed_without_a_new_login(server):
    server.idp.ttl = 5
    login = Login(server, "alice")
    async with server.client(login) as client:
        assert await whoami(client) == "alice"
        refreshes = server.idp.count("refresh_token", "alice")
        await asyncio.sleep(5.5)
        assert await whoami(client) == "alice"
    assert server.idp.count("refresh_token", "alice") > refreshes
    assert login.logins == 1


async def test_a_write_after_the_token_expired_is_sent_once(server):
    server.idp.ttl = 5
    watchers = ("POST", "/api/v3/work_packages/77/watchers")
    async with server.client(Login(server, "alice")) as client:
        assert await whoami(client) == "alice"
        refreshes = server.idp.count("refresh_token", "alice")
        await asyncio.sleep(5.5)
        await ask(client, "add_watcher", {"work_package_id": 77, "user_id": 1})
    assert server.idp.count("refresh_token", "alice") > refreshes
    assert server.openproject.requests.count(watchers) == 1


async def test_a_write_that_openproject_refuses_with_401_is_sent_once(server):
    watchers = ("POST", "/api/v3/work_packages/78/watchers")
    async with server.client(Login(server, "carol")) as client:
        text = await ask(
            client, "add_watcher", {"work_package_id": 78, "user_id": 1}, fails=True
        )
    assert "401" in text
    assert "Log in again" in text
    assert server.openproject.requests.count(watchers) == 1


async def test_a_login_ended_at_the_provider_cannot_be_refreshed(server):
    tokens, client_id = await logged_in(server, "alice")
    server.idp.end_all_sessions()
    async with httpx2.AsyncClient() as http:
        ended = await refresh(server, http, tokens, client_id)
    assert ended.json()["error"] == "invalid_grant"


async def test_a_login_survives_a_restart_and_is_encrypted_on_disk(server):
    login = Login(server, "alice")
    async with server.client(login) as client:
        await whoami(client)
    files = [p.read_bytes() for p in server.data_dir.rglob("*") if p.is_file()]
    assert files
    for secret in [*server.idp.secrets, "client-of-alice"]:
        assert not any(secret.encode() in content for content in files)

    server.stop()
    server.start()
    server.wait_until_ready()
    again = Login(server, "alice", previous=login)
    async with server.client(again) as client:
        assert await whoami(client) == "alice"
    assert again.logins == 0


async def test_a_callback_opened_in_another_browser_is_refused(server):
    redirect_uri = "http://localhost:9/cb"
    client_id = register(server, redirect_uri).json()["client_id"]
    url = authorize_url(server, client_id=client_id, redirect_uri=redirect_uri)
    callback = await Browser(server, "alice").open(url, f"{server.url}/auth/callback")
    async with httpx2.AsyncClient() as victim:
        assert (await victim.get(callback)).status_code == 403


def test_a_token_that_this_server_did_not_issue_is_refused(server):
    claims = {
        "iss": server.idp.issuer,
        "aud": MCP_CLIENT,
        "sub": "uid-alice",
        "scope": "openid offline_access",
    }
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert server.post("garbage").status_code == 401
    assert server.post(server.idp.sign(claims, other_key)).status_code == 401
    assert server.post(server.idp.sign(claims)).status_code == 401


def test_a_github_token_is_refused_when_github_access_is_not_configured(servers):
    without_github = servers[1]
    claims = {
        "iss": "https://token.actions.githubusercontent.com",
        "aud": without_github.url,
        "sub": "repo:octo/repo:ref:refs/heads/main",
        "repository_owner_id": "1001",
        "repository_id": "2001",
        "workflow_ref": GITHUB_WORKFLOW,
        "event_name": "schedule",
    }
    assert without_github.post(without_github.idp.sign(claims)).status_code == 401


@pytest.mark.parametrize("tool", ["check_permissions", "test_connection"])
async def test_a_user_whom_openproject_does_not_know_is_told_to_log_in(server, tool):
    async with server.client(Login(server, "carol")) as client:
        text = await ask(client, tool, fails=True)
    assert "401" in text
    assert "Log in again" in text
    assert "API key" not in text


async def test_a_user_whom_the_provider_refuses_is_told_to_log_in(server):
    async with server.client(Login(server, "denied")) as client:
        text = await ask(client, "check_permissions", fails=True)
    assert "refused your login" in text
    assert "Log in again" in text


async def test_a_wrong_provider_setup_is_not_blamed_on_the_user(server):
    async with server.client(Login(server, "alice")) as client:
        server.idp.refuse_exchange = "invalid_target"
        refused = await ask(client, "check_permissions", fails=True)
        server.idp.refuse_exchange = None
        server.idp.granted_api_scope = ""
        unscoped = await ask(client, "check_permissions", fails=True)
    for text in (refused, unscoped):
        assert "administrator" in text
        assert "Log in again" not in text
    assert "invalid_target" in refused
    assert "api_v3" in unscoped


async def test_an_exchange_without_a_scope_grants_what_was_requested(server):
    server.idp.omits_exchanged_scope = True
    async with server.client(Login(server, "alice")) as client:
        assert await whoami(client) == "alice"


@pytest.mark.parametrize("error", ["temporarily_unavailable", "server_error"])
async def test_a_temporary_error_of_the_exchange_is_retryable(server, error):
    async with server.client(Login(server, "alice")) as client:
        server.idp.refuse_exchange = error
        text = await ask(client, "check_permissions", fails=True)
    assert "Try again later" in text
    assert "administrator" not in text


async def test_an_outage_of_the_provider_is_retryable_and_keeps_the_login(server):
    tokens, client_id = await logged_in(server, "alice")
    async with httpx2.AsyncClient() as http:
        server.idp.is_down = True
        response = await refresh(server, http, tokens, client_id)
        assert response.status_code == 503
        assert int(response.headers["retry-after"]) > 0
        assert response.json()["error"] == "temporarily_unavailable"
        server.idp.is_down = False
        assert (await refresh(server, http, tokens, client_id)).status_code == 200


@pytest.mark.parametrize(
    ("error", "status"),
    [(None, 503), ("temporarily_unavailable", 503), ("invalid_grant", 401)],
)
async def test_a_token_that_ends_during_its_refresh_is_invalid_only_if_refused(
    server, error, status
):
    server.idp.ttl = 6
    tokens, _ = await logged_in(server, "alice")
    ends = time.time() + 6
    server.idp.refresh_delay = 7
    started = server.idp.refreshes_started
    try:
        call = asyncio.create_task(asyncio.to_thread(server.post, tokens.access_token))
        while server.idp.refreshes_started == started:
            assert time.time() < ends
            await asyncio.sleep(0.05)
        server.idp.is_down = error is None
        server.idp.refuse_refresh = error
        answer = await call
    finally:
        server.idp.refresh_delay = 0.0
    assert answer.status_code == status


async def test_a_token_close_to_its_end_is_refreshed_before_use(server):
    server.idp.ttl = 20
    tokens, _ = await logged_in(server, "bob")
    before = server.idp.count("refresh_token", "bob")
    assert server.post(tokens.access_token).status_code == 200
    assert server.idp.count("refresh_token", "bob") > before


async def test_parallel_refreshes_of_one_login_all_succeed(server):
    tokens, client_id = await logged_in(server, "alice")
    server.idp.refresh_delay = 0.2
    try:
        async with httpx2.AsyncClient() as http:
            answers = await asyncio.gather(
                *(refresh(server, http, tokens, client_id) for _ in range(6))
            )
    finally:
        server.idp.refresh_delay = 0.0
    assert [a.status_code for a in answers] == [200] * 6
    assert len({a.json()["refresh_token"] for a in answers}) == 1


async def test_parallel_refreshes_share_an_answer_only_for_the_same_scopes(server):
    tokens, client_id = await logged_in(server, "alice")
    async with httpx2.AsyncClient() as http:
        narrow = [
            await refresh(server, http, tokens, client_id, scope="offline_access")
            for _ in range(2)
        ]
        full = await refresh(server, http, tokens, client_id)
        narrow_tokens = SimpleNamespace(**narrow[0].json())
        later = await refresh(server, http, narrow_tokens, client_id)
    assert [answer.status_code for answer in narrow] == [200, 200]
    assert narrow[0].json() == narrow[1].json()
    assert narrow[0].json()["scope"] == "offline_access"
    assert full.json()["error"] == "invalid_grant"
    assert later.status_code == 200


async def test_a_refresh_by_the_client_and_one_by_the_server_do_not_collide(server):
    server.idp.ttl = 20
    tokens, client_id = await logged_in(server, "alice")
    server.idp.refresh_delay = 0.3
    headers = {
        "Authorization": f"Bearer {tokens.access_token}",
        "Accept": "application/json, text/event-stream",
    }
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    try:
        async with httpx2.AsyncClient() as http:
            used, refreshed = await asyncio.gather(
                http.post(f"{server.url}/mcp", json=call, headers=headers),
                refresh(server, http, tokens, client_id),
            )
    finally:
        server.idp.refresh_delay = 0.0
    assert (used.status_code, refreshed.status_code) == (200, 200), refreshed.text


async def test_a_refresh_token_cannot_be_used_by_another_client(server):
    tokens, client_id = await logged_in(server, "alice")
    other = register(server, "http://localhost:9/cb").json()["client_id"]
    async with httpx2.AsyncClient() as http:
        assert (await refresh(server, http, tokens, client_id)).status_code == 200
        stolen = await refresh(server, http, tokens, other)
    assert stolen.json()["error"] == "invalid_grant"


async def test_a_slow_tool_answers_at_once_and_sends_pings(server):
    tokens, _ = await logged_in(server, "alice")
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "check_permissions", "arguments": {}},
    }
    headers = {
        "Authorization": f"Bearer {tokens.access_token}",
        "Accept": "application/json, text/event-stream",
    }
    server.openproject.delay = 3
    started = time.monotonic()
    try:
        async with (
            httpx2.AsyncClient() as http,
            http.stream(
                "POST", f"{server.url}/mcp", json=call, headers=headers
            ) as response,
        ):
            waited = time.monotonic() - started
            body = (await response.aread()).decode()
    finally:
        server.openproject.delay = 0.0
    assert response.headers["content-type"].startswith("text/event-stream")
    assert waited < 3
    assert body.index(": ping") < body.index("alice")


def test_a_callback_cannot_forge_a_log_line(server):
    forged = "x\nFORGED \x1b[31mline\u2028FORGED"
    httpx2.get(
        f"{server.url}/auth/callback",
        params={"error": forged, "error_description": forged},
    )
    lines = server.log().splitlines()
    assert any("FORGED" in line for line in lines)
    assert not any(line.lstrip().startswith("FORGED") for line in lines)
    assert "\x1b" not in server.log()


async def test_the_log_contains_no_token_code_or_secret_even_at_debug(server):
    login = Login(server, "bob")
    async with server.client(login) as client:
        await whoami(client)
        server.idp.refuse_exchange = "invalid_grant"
        await ask(client, "check_permissions", fails=True)
    tokens = await login.token_storage_adapter.get_tokens()
    secrets = {
        *server.idp.secrets,
        server.signing_key,
        server.github_api_key,
        tokens.access_token,
        tokens.refresh_token,
        login.callback["code"],
    }
    log = re.sub(r"\s+", "", server.log())
    assert "DEBUG" in log
    leaked = [s[:12] for s in secrets if s in log or s.rsplit(".", 1)[-1] in log]
    assert not leaked
