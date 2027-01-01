"""The server starts over HTTP only with a working login in front of it."""

import subprocess
import sys

import pytest
from fake_identity import FakeIdentityProvider
from remote_harness import START, clean_environment

from src.config import ConfigurationError
from src.remote import discover
from src.server import _client, get_client, mcp


def start(directory, **settings):
    return subprocess.run(
        [sys.executable, "-c", START],
        cwd=directory,
        env=clean_environment() | settings,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def test_incomplete_http_settings_stop_the_start(tmp_path):
    done = start(tmp_path, OPENPROJECT_MCP_TRANSPORT="http")
    assert done.returncode != 0
    assert "OPENPROJECT_MCP_OIDC_ISSUER is required" in done.stderr


def test_stdio_starts_with_an_api_key_and_ends_with_its_input(tmp_path):
    done = start(
        tmp_path, OPENPROJECT_URL="http://test.example.com", OPENPROJECT_API_KEY="k"
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("transport", ["http", "streamable-http", "sse"])
def test_no_http_app_exists_without_a_login(transport):
    with pytest.raises(RuntimeError, match="without a login"):
        mcp.http_app(transport=transport)


def test_the_login_cannot_be_switched_off_by_argument():
    with pytest.raises(RuntimeError, match="without a login"):
        mcp.http_app(auth=None)


async def test_running_over_http_without_a_login_fails():
    with pytest.raises(RuntimeError, match="without a login"):
        await mcp.run_http_async(port=0, show_banner=False)


def test_stdio_tools_use_the_one_api_key_client():
    assert get_client() is _client
    assert _client.headers["Authorization"].startswith("Basic ")


@pytest.fixture(scope="module")
def provider():
    return FakeIdentityProvider("http://127.0.0.1/auth/callback")


def test_discovery_finds_the_provider(provider):
    assert str(discover(provider.issuer).token_endpoint) == f"{provider.url}/token"


def test_discovery_refuses_an_issuer_that_differs_by_its_slash(provider):
    with pytest.raises(ConfigurationError, match="calls itself"):
        discover(provider.issuer.rstrip("/"))


def test_discovery_names_the_setting_when_the_provider_is_absent():
    with pytest.raises(ConfigurationError, match="OPENPROJECT_MCP_OIDC_ISSUER"):
        discover("http://127.0.0.1:9/")


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("scopes_supported", ["openid"], "offline_access"),
        ("id_token_signing_alg_values_supported", ["HS256"], "RS256"),
    ],
)
def test_discovery_refuses_a_provider_that_cannot_serve_the_login(
    monkeypatch, field, value, message
):
    provider = FakeIdentityProvider("http://127.0.0.1/auth/callback")
    metadata = provider._metadata
    monkeypatch.setattr(
        provider, "_metadata", lambda path: metadata(path) | {field: value}
    )
    with pytest.raises(ConfigurationError, match=message):
        discover(provider.issuer)
