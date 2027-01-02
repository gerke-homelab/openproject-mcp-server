"""Read the server's settings from the environment and refuse contradictory ones."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

TRANSPORT = "OPENPROJECT_MCP_TRANSPORT"
PUBLIC_URL = "OPENPROJECT_MCP_PUBLIC_URL"
HTTP_HOST = "OPENPROJECT_MCP_HTTP_HOST"
HTTP_PORT = "OPENPROJECT_MCP_HTTP_PORT"
DATA_DIR = "OPENPROJECT_MCP_DATA_DIR"
ALLOWED_HOSTS = "OPENPROJECT_MCP_ALLOWED_HOSTS"
REDIRECT_URIS = "OPENPROJECT_MCP_ALLOWED_REDIRECT_URIS"
SIGNING_KEY = "OPENPROJECT_MCP_JWT_SIGNING_KEY"
OIDC_ISSUER = "OPENPROJECT_MCP_OIDC_ISSUER"
OIDC_CLIENT_ID = "OPENPROJECT_MCP_OIDC_CLIENT_ID"
OIDC_CLIENT_SECRET = "OPENPROJECT_MCP_OIDC_CLIENT_SECRET"
OPENPROJECT_CLIENT_ID = "OPENPROJECT_MCP_OPENPROJECT_CLIENT_ID"
GITHUB_OWNER_IDS = "OPENPROJECT_MCP_GITHUB_OWNER_IDS"
GITHUB_REPOSITORY_IDS = "OPENPROJECT_MCP_GITHUB_REPOSITORY_IDS"
GITHUB_WORKFLOW_REFS = "OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS"
GITHUB_AUDIENCE = "OPENPROJECT_MCP_GITHUB_AUDIENCE"
GITHUB_API_KEY = "OPENPROJECT_MCP_GITHUB_API_KEY"

_GITHUB_SETTINGS = (
    GITHUB_OWNER_IDS,
    GITHUB_REPOSITORY_IDS,
    GITHUB_WORKFLOW_REFS,
    GITHUB_AUDIENCE,
    GITHUB_API_KEY,
)
_WORKFLOW_REF = re.compile(
    r"[\w.-]+/[\w.-]+/\.github/workflows/[^@*/]+\.ya?ml@refs/(heads|tags)/[^*\s]+"
)
_LOGIN_SETTINGS = (
    PUBLIC_URL,
    OIDC_ISSUER,
    OIDC_CLIENT_ID,
    OIDC_CLIENT_SECRET,
    OPENPROJECT_CLIENT_ID,
    SIGNING_KEY,
)
_MIN_SIGNING_KEY_LENGTH = 32

DEFAULT_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "http://localhost:*",
    "http://127.0.0.1:*",
    "https://vscode.dev/redirect",
    "https://insiders.vscode.dev/redirect",
)


class ConfigurationError(ValueError):
    """The environment does not describe a server that may start."""


@dataclass(frozen=True)
class GitHubSettings:
    """Which GitHub Actions jobs may read, and the bot account they act as."""

    owner_ids: frozenset[str]
    repository_ids: frozenset[str]
    workflow_refs: frozenset[str]
    audience: str
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class HttpSettings:
    """Everything that HTTP mode needs. There is no form of it without a login."""

    public_url: str
    bind_host: str
    port: int
    data_dir: Path
    allowed_hosts: tuple[str, ...]
    allowed_redirect_uris: tuple[str, ...]
    oidc_issuer: str
    oidc_client_id: str
    openproject_client_id: str
    oidc_client_secret: str = field(repr=False)
    jwt_signing_key: str = field(repr=False)
    github: GitHubSettings | None = None


def _split(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _is_secure_url(url: str) -> bool:
    parts = urlsplit(url)
    if not parts.hostname or "@" in parts.netloc or parts.query or parts.fragment:
        return False
    return parts.scheme == "https" or (
        parts.scheme == "http" and _is_loopback(parts.hostname)
    )


def _redirect_problem(uri: str) -> str | None:
    if not re.match(r"^[a-z][a-z0-9+.-]*://[^/*]+", uri, re.IGNORECASE):
        return f"{REDIRECT_URIS}: {uri!r} needs a scheme and a host without a wildcard"
    return None


def _github_problems(values: Mapping[str, str]) -> list[str]:
    if not any(name in values for name in _GITHUB_SETTINGS):
        return []
    problems = [
        f"{name} is required for GitHub Actions access"
        for name in _GITHUB_SETTINGS
        if name not in values
    ]
    for name in (GITHUB_OWNER_IDS, GITHUB_REPOSITORY_IDS):
        if not all(part.isdecimal() for part in _split(values.get(name, ""))):
            problems.append(f"{name} must contain numeric IDs, not names")
    for ref in _split(values.get(GITHUB_WORKFLOW_REFS, "")):
        if not _WORKFLOW_REF.fullmatch(ref):
            problems.append(
                f"{GITHUB_WORKFLOW_REFS}: {ref!r} must look like "
                "owner/repo/.github/workflows/file.yml@refs/heads/branch"
            )
    return problems


def _load_github(values: Mapping[str, str]) -> GitHubSettings | None:
    if GITHUB_API_KEY not in values:
        return None
    return GitHubSettings(
        owner_ids=frozenset(_split(values[GITHUB_OWNER_IDS])),
        repository_ids=frozenset(_split(values[GITHUB_REPOSITORY_IDS])),
        workflow_refs=frozenset(_split(values[GITHUB_WORKFLOW_REFS])),
        audience=values[GITHUB_AUDIENCE],
        api_key=values[GITHUB_API_KEY],
    )


def load_http_settings(env: Mapping[str, str]) -> HttpSettings | None:
    """Return the HTTP settings, or None for stdio.

    Raises:
        ConfigurationError: names every missing or contradictory setting.
    """
    values = {name: value.strip() for name, value in env.items() if value.strip()}
    transport = values.get(TRANSPORT, "stdio")
    if transport not in {"stdio", "http"}:
        raise ConfigurationError(
            f"{TRANSPORT} must be 'stdio' or 'http', not {transport!r}"
        )
    if transport == "stdio":
        stray = [
            name for name in (*_LOGIN_SETTINGS, *_GITHUB_SETTINGS) if name in values
        ]
        if stray:
            raise ConfigurationError(
                f"{', '.join(stray)} applies only to HTTP mode. "
                f"Set {TRANSPORT}=http, or remove it."
            )
        return None

    problems = [
        f"{name} is required in HTTP mode"
        for name in ("OPENPROJECT_URL", DATA_DIR, *_LOGIN_SETTINGS)
        if name not in values
    ]
    if "OPENPROJECT_API_KEY" in values:
        problems.append(
            "OPENPROJECT_API_KEY must not be set in HTTP mode: each user acts "
            "with their own OpenProject account"
        )
    for name in (PUBLIC_URL, OIDC_ISSUER):
        if name in values and not _is_secure_url(values[name]):
            problems.append(f"{name} must be a plain https:// URL")
    public = urlsplit(values.get(PUBLIC_URL, ""))
    if public.path.strip("/"):
        problems.append(f"{PUBLIC_URL} must not contain a path")
    if 0 < len(values.get(SIGNING_KEY, "")) < _MIN_SIGNING_KEY_LENGTH:
        problems.append(
            f"{SIGNING_KEY} must have at least {_MIN_SIGNING_KEY_LENGTH} characters"
        )
    port = values.get(HTTP_PORT, "8000")
    if not port.isdecimal() or not 0 < int(port) < 65536:
        problems.append(f"{HTTP_PORT} must be a port number")
    redirect_uris = _split(values.get(REDIRECT_URIS, "")) or DEFAULT_REDIRECT_URIS
    problems += [p for uri in redirect_uris if (p := _redirect_problem(uri))]
    problems += _github_problems(values)
    if problems:
        raise ConfigurationError("Cannot start in HTTP mode: " + "; ".join(problems))

    return HttpSettings(
        public_url=values[PUBLIC_URL].rstrip("/"),
        bind_host=values.get(HTTP_HOST, "127.0.0.1"),
        port=int(port),
        data_dir=Path(values[DATA_DIR]),
        allowed_hosts=(public.netloc, *_split(values.get(ALLOWED_HOSTS, ""))),
        allowed_redirect_uris=redirect_uris,
        oidc_issuer=values[OIDC_ISSUER],
        oidc_client_id=values[OIDC_CLIENT_ID],
        openproject_client_id=values[OPENPROJECT_CLIENT_ID],
        oidc_client_secret=values[OIDC_CLIENT_SECRET],
        jwt_signing_key=values[SIGNING_KEY],
        github=_load_github(values),
    )
