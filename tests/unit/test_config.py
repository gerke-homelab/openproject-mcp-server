"""Settings for HTTP mode: everything needed, nothing contradictory, no secret shown."""

import pytest

from src.config import DEFAULT_REDIRECT_URIS, ConfigurationError, load_http_settings

COMPLETE = {
    "OPENPROJECT_MCP_TRANSPORT": "http",
    "OPENPROJECT_URL": "https://openproject.example.com",
    "OPENPROJECT_MCP_PUBLIC_URL": "https://mcp.example.com/",
    "OPENPROJECT_MCP_DATA_DIR": "/data",
    "OPENPROJECT_MCP_OIDC_ISSUER": "https://auth.example.com/application/o/mcp/",
    "OPENPROJECT_MCP_OIDC_CLIENT_ID": "mcp",
    "OPENPROJECT_MCP_OIDC_CLIENT_SECRET": "client-secret-value",
    "OPENPROJECT_MCP_OPENPROJECT_CLIENT_ID": "openproject",
    "OPENPROJECT_MCP_JWT_SIGNING_KEY": "signing-key-value-" * 2,
}

GITHUB = {
    "OPENPROJECT_MCP_GITHUB_OWNER_IDS": "1001",
    "OPENPROJECT_MCP_GITHUB_REPOSITORY_IDS": "2001, 2002",
    "OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS": (
        "octo/repo/.github/workflows/agent.yml@refs/heads/main"
    ),
    "OPENPROJECT_MCP_GITHUB_AUDIENCE": "https://mcp.example.com",
    "OPENPROJECT_MCP_GITHUB_API_KEY": "github-key-value",
}


def problem(env):
    with pytest.raises(ConfigurationError) as caught:
        load_http_settings(env)
    return str(caught.value)


def test_stdio_is_the_default():
    assert load_http_settings({}) is None
    assert load_http_settings({"OPENPROJECT_API_KEY": "key"}) is None
    assert load_http_settings({"OPENPROJECT_MCP_TRANSPORT": "stdio"}) is None


def test_complete_settings_load():
    settings = load_http_settings(COMPLETE)
    assert settings.public_url == "https://mcp.example.com"
    assert settings.allowed_hosts == ("mcp.example.com",)
    assert settings.allowed_redirect_uris == DEFAULT_REDIRECT_URIS
    assert (settings.bind_host, settings.port) == ("127.0.0.1", 8000)


def test_lists_can_be_extended():
    settings = load_http_settings(
        COMPLETE
        | {
            "OPENPROJECT_MCP_ALLOWED_HOSTS": "mcp.internal, 192.0.2.1",
            "OPENPROJECT_MCP_ALLOWED_REDIRECT_URIS": "https://client.example/cb",
        }
    )
    assert settings.allowed_hosts == ("mcp.example.com", "mcp.internal", "192.0.2.1")
    assert settings.allowed_redirect_uris == ("https://client.example/cb",)


def test_an_unknown_transport_is_refused():
    assert "OPENPROJECT_MCP_TRANSPORT" in problem({"OPENPROJECT_MCP_TRANSPORT": "sse"})


@pytest.mark.parametrize("name", [n for n in COMPLETE if not n.endswith("TRANSPORT")])
@pytest.mark.parametrize("value", [None, "  "])
def test_each_missing_setting_is_named(name, value):
    env = {k: v for k, v in COMPLETE.items() if k != name}
    if value is not None:
        env[name] = value
    assert f"{name} is required" in problem(env)


def test_all_missing_settings_are_named_at_once():
    message = problem({"OPENPROJECT_MCP_TRANSPORT": "http"})
    assert all(n in message for n in COMPLETE if not n.endswith("TRANSPORT"))


def test_an_api_key_is_refused_in_http_mode():
    message = problem(COMPLETE | {"OPENPROJECT_API_KEY": "the-api-key"})
    assert "OPENPROJECT_API_KEY must not be set" in message
    assert "the-api-key" not in message


def test_login_settings_without_http_mode_are_refused():
    env = {k: v for k, v in COMPLETE.items() if not k.endswith("TRANSPORT")}
    message = problem(env)
    assert "OPENPROJECT_MCP_TRANSPORT=http" in message
    assert "OPENPROJECT_MCP_OIDC_ISSUER" in message


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPENPROJECT_MCP_PUBLIC_URL", "http://mcp.example.com"),
        ("OPENPROJECT_MCP_PUBLIC_URL", "https://mcp.example.com/path"),
        ("OPENPROJECT_MCP_OIDC_ISSUER", "https://user:pw@auth.example.com/"),
        ("OPENPROJECT_MCP_OIDC_ISSUER", "https://:pw@auth.example.com/"),
        ("OPENPROJECT_MCP_PUBLIC_URL", "mcp.example.com"),
        ("OPENPROJECT_MCP_OIDC_ISSUER", "http://auth.example.com/"),
        ("OPENPROJECT_MCP_JWT_SIGNING_KEY", "short"),
        ("OPENPROJECT_MCP_HTTP_PORT", "http"),
        ("OPENPROJECT_MCP_HTTP_PORT", "70000"),
        ("OPENPROJECT_MCP_ALLOWED_REDIRECT_URIS", "*"),
        ("OPENPROJECT_MCP_ALLOWED_REDIRECT_URIS", "https://*.example.com/cb"),
    ],
)
def test_an_unusable_value_is_named(name, value):
    assert name in problem(COMPLETE | {name: value})


def test_github_access_is_off_unless_configured():
    assert load_http_settings(COMPLETE).github is None


def test_github_access_loads():
    settings = load_http_settings(COMPLETE | GITHUB)
    assert settings.github.repository_ids == {"2001", "2002"}
    assert "github-key-value" not in repr(settings)


@pytest.mark.parametrize("name", GITHUB)
def test_github_access_needs_every_setting(name):
    env = COMPLETE | {k: v for k, v in GITHUB.items() if k != name}
    assert f"{name} is required for GitHub Actions access" in problem(env)


def test_github_access_without_http_mode_is_refused():
    assert "OPENPROJECT_MCP_GITHUB_API_KEY" in problem(GITHUB)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPENPROJECT_MCP_GITHUB_OWNER_IDS", "octo"),
        ("OPENPROJECT_MCP_GITHUB_REPOSITORY_IDS", "2001,octo/repo"),
        ("OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS", "octo/repo"),
        (
            "OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS",
            "octo/repo/.github/workflows/agent.yml@refs/heads/*",
        ),
        (
            "OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS",
            "octo/repo/.github/workflows/agent.yml@refs/pull/1/merge",
        ),
    ],
)
def test_github_access_refuses_names_and_wildcards(name, value):
    assert name in problem(COMPLETE | GITHUB | {name: value})


def test_neither_errors_nor_repr_show_a_secret():
    secrets = ("client-secret-value", "signing-key-value")
    shown = repr(load_http_settings(COMPLETE)) + problem(
        COMPLETE | {"OPENPROJECT_API_KEY": "x"}
    )
    assert not any(secret in shown for secret in secrets)
