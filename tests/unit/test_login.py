"""The login proxy's promises that need a clock or an outage to be seen."""

import asyncio
import inspect
import time

import fastmcp
import httpx2
import pytest
from fake_identity import MCP_CLIENT, FakeIdentityProvider
from fastmcp.server.auth import TokenVerificationError
from fastmcp.server.auth.oauth_proxy.models import UpstreamTokenSet
from fastmcp.server.auth.oauth_proxy.upstream import OAuthError
from mcp.shared.auth import OAuthClientInformationFull

from src import login
from src.log_format import LineFormatter
from src.login import LoginProxy, ProviderTokenVerifier
from src.server import OpenProjectMCP

NINETY_DAYS = 90 * 24 * 3600


@pytest.fixture
def provider():
    return FakeIdentityProvider("http://127.0.0.1/auth/callback")


def verifier(provider):
    return ProviderTokenVerifier(
        jwks_uri=f"{provider.url}/jwks",
        issuer=provider.issuer,
        audience=MCP_CLIENT,
        algorithm="RS256",
    )


def login_proxy(provider):
    return LoginProxy(
        upstream_authorization_endpoint=f"{provider.url}/authorize",
        upstream_token_endpoint=f"{provider.url}/token",
        upstream_client_id=MCP_CLIENT,
        upstream_client_secret=provider.client_secret,
        token_verifier=verifier(provider),
        base_url="https://mcp.example.com",
        jwt_signing_key="k" * 32,
        client_registration_ttl_seconds=NINETY_DAYS,
    )


def token(provider, **claims):
    return provider.sign({"iss": provider.issuer, "aud": MCP_CLIENT} | claims)


async def test_a_token_that_cannot_be_checked_is_not_called_invalid(provider):
    checks = verifier(provider)
    provider.is_down = True
    with pytest.raises(TokenVerificationError):
        await checks.verify_token(token(provider))
    assert await checks.verify_token(token(provider, exp=1)) is None


async def test_checks_work_again_after_an_outage(provider, monkeypatch):
    monkeypatch.setattr(login, "_KEY_RETRY_SECONDS", 0.0)
    checks = verifier(provider)
    provider.is_down = True
    assert await checks.verify_token(token(provider)) is None
    provider.is_down = False
    assert await checks.verify_token(token(provider)) is not None
    assert await checks.verify_token(token(provider, aud="other")) is None


async def test_only_some_callers_wait_for_keys_that_do_not_arrive(
    provider, monkeypatch
):
    checks = verifier(provider)
    arrived = asyncio.Event()

    async def hang(*_args, **_kwargs):
        await arrived.wait()
        raise httpx2.ConnectTimeout("")

    monkeypatch.setattr(httpx2.AsyncClient, "get", hang)
    waiting = [
        asyncio.create_task(checks.verify_token(token(provider))) for _ in range(300)
    ]
    await asyncio.sleep(0)
    _, pending = await asyncio.wait(waiting, timeout=1)
    arrived.set()
    answers = await asyncio.gather(*waiting, return_exceptions=True)
    assert 0 < len(pending) < 100
    assert {type(answer) for answer in answers} == {TokenVerificationError}


async def test_keys_stay_usable_during_an_outage_while_they_are_fresh(provider):
    checks = verifier(provider)
    assert await checks.verify_token(token(provider)) is not None
    provider.is_down = True
    assert await checks.verify_token(token(provider)) is not None


async def test_a_registration_is_short_lived_until_a_login_completes(
    provider, tmp_path, monkeypatch
):
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path)
    proxy = login_proxy(provider)
    client = OAuthClientInformationFull(
        client_id="a-client", redirect_uris=["http://localhost:9/cb"]
    )
    await proxy.register_client(client)
    _, unused = await proxy._client_store.ttl(key="a-client")
    await proxy._renew_client_registration(client)
    _, used = await proxy._client_store.ttl(key="a-client")
    assert unused <= 3600 < NINETY_DAYS - 60 < used


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        ("temporarily_unavailable", TokenVerificationError),
        ("server_error", TokenVerificationError),
        ("invalid_grant", OAuthError),
    ],
)
async def test_only_a_temporary_error_makes_an_ended_token_retryable(
    provider, tmp_path, monkeypatch, error, raised
):
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path)
    provider.refuse_refresh = error
    now = time.time()
    ended = UpstreamTokenSet(
        upstream_token_id="a-login",
        access_token="a",
        refresh_token="r",
        refresh_token_expires_at=now + 60,
        expires_at=now - 1,
        token_type="Bearer",
        scope="openid",
        client_id="a-client",
        created_at=now,
    )
    with pytest.raises(raised):
        await login_proxy(provider)._try_transparent_refresh(ended)


@pytest.mark.parametrize(
    ("ours", "not_in_base"),
    [
        (LoginProxy, {"_repeated"}),
        (ProviderTokenVerifier, set()),
        (OpenProjectMCP, set()),
        (login._KeyClient, {"failed_recently"}),
        (LineFormatter, set()),
    ],
)
def test_every_method_that_we_replace_exists_in_the_library(ours, not_in_base):
    methods = {name for name, value in vars(ours).items() if inspect.isfunction(value)}
    assert {m for m in methods if not hasattr(ours.__base__, m)} == not_in_base


def test_claims_of_garbage_are_empty(provider):
    assert login.unverified_claims(token(provider))["iss"] == provider.issuer
    for garbage in ("", "x", "a.b.c", "a.W10.c"):
        assert login.unverified_claims(garbage) == {}
