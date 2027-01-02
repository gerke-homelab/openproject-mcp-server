"""HTTP mode: people log in at the identity provider and act as themselves.

The MCP client gets a token that only this server accepts. For each tool call the
server exchanges the user's identity-provider token (RFC 8693) for a token whose
audience is OpenProject. No token and no OpenProject client outlives the call.
"""

import asyncio
import logging
import ssl
import tempfile
from collections.abc import Awaitable, Callable

import aiohttp
import fastmcp
import truststore
from fastmcp import FastMCP
from fastmcp.server.auth import (
    AuthContext,
    AuthProvider,
    MultiAuth,
    OAuthProxy,
)
from fastmcp.server.auth.oidc_proxy import OIDCConfiguration
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import AuthMiddleware
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import JSONResponse

from src.client import OpenProjectClient, OpenProjectError
from src.config import DATA_DIR, OIDC_ISSUER, ConfigurationError, HttpSettings
from src.github_actions import GITHUB_ISSUER, GitHubActionsVerifier
from src.log_format import use_one_format
from src.login import TEMPORARY_ERRORS, LoginProxy, ProviderTokenVerifier

logger = logging.getLogger(__name__)

_LOGIN_SCOPES = ["openid", "offline_access"]
_API_SCOPE = "api_v3"
_EXCHANGE_SCOPE = f"openid {_API_SCOPE}"
_ALGORITHM = "RS256"
_REGISTRATION_TTL_SECONDS = 90 * 24 * 3600
_MAX_CONNECTIONS = 200
LOG_IN_AGAIN = (
    "Log in again: reconnect this server in your MCP client. If that does not "
    "help, open OpenProject in a browser and sign in there once."
)


class SignInError(OpenProjectError):
    """The caller has no usable login, or the login setup is wrong."""


def discover(issuer: str) -> OIDCConfiguration:
    """Read the identity provider's metadata and check what the login needs."""
    url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    try:
        found = OIDCConfiguration.get_oidc_configuration(
            AnyHttpUrl(url), strict=True, timeout_seconds=10
        )
    except Exception as e:
        raise ConfigurationError(
            f"{OIDC_ISSUER}: cannot read {url} ({type(e).__name__})"
        ) from e
    if str(found.issuer) != issuer:
        raise ConfigurationError(
            f"{OIDC_ISSUER} is {issuer!r}, but the provider calls itself "
            f"{str(found.issuer)!r}"
        )
    missing = set(_LOGIN_SCOPES) - set(found.scopes_supported or _LOGIN_SCOPES)
    if missing:
        raise ConfigurationError(
            f"{OIDC_ISSUER}: the provider does not offer the scope "
            f"{', '.join(sorted(missing))}"
        )
    if _ALGORITHM not in (found.id_token_signing_alg_values_supported or ()):
        raise ConfigurationError(
            f"{OIDC_ISSUER}: the provider must sign tokens with {_ALGORITHM}"
        )
    return found


class TokenExchange:
    """Trade one user's identity-provider token for an OpenProject token."""

    def __init__(self, settings: HttpSettings, token_endpoint: str) -> None:
        self._settings = settings
        self._token_endpoint = token_endpoint
        self._ssl = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    async def __call__(self, subject_token: str) -> str:
        form = {
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "client_id": self._settings.oidc_client_id,
            "client_secret": self._settings.oidc_client_secret,
            "subject_token": subject_token,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "audience": self._settings.openproject_client_id,
            "scope": _EXCHANGE_SCOPE,
        }
        try:
            async with (
                aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(ssl=self._ssl),
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as session,
                session.post(
                    self._token_endpoint, data=form, allow_redirects=False
                ) as response,
            ):
                status = response.status
                body = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise SignInError(
                "The identity provider did not answer the token exchange "
                f"({type(e).__name__}). Try again later."
            ) from None
        return self._token_from(status, body if isinstance(body, dict) else {})

    def _token_from(self, status: int, body: dict) -> str:
        error = body.get("error")
        if status >= 500 or error in TEMPORARY_ERRORS:
            raise SignInError("The identity provider failed. Try again later.")
        if error == "invalid_grant":
            raise SignInError(
                "The identity provider refused your login for OpenProject. "
                f"{LOG_IN_AGAIN}"
            )
        token = body.get("access_token")
        if status != 200 or not isinstance(token, str):
            logger.error("Token exchange refused: HTTP %s, error %s", status, error)
            raise SignInError(
                "The identity provider refused the token exchange "
                f"({error or f'HTTP {status}'}). An administrator must check the "
                "provider's setup."
            )
        if _API_SCOPE not in str(body.get("scope", _EXCHANGE_SCOPE)).split():
            logger.error("Token exchange returned no %s scope", _API_SCOPE)
            raise SignInError(
                f"The identity provider did not grant the {_API_SCOPE} scope. An "
                "administrator must add that scope to the OpenProject provider."
            )
        return token


def _once(fetch: Callable[[], Awaitable[str]]) -> Callable[[], Awaitable[str]]:
    """Fetch on first use, then repeat the result for this one client."""
    lock = asyncio.Lock()
    result: list[str] = []

    async def get() -> str:
        async with lock:
            if not result:
                result.append(await fetch())
            return result[0]

    return get


class RemoteAccess:
    """Who may call the server over HTTP, and as whom each call reaches OpenProject."""

    def __init__(
        self, settings: HttpSettings, openproject_url: str, proxy: str | None = None
    ) -> None:
        self._settings = settings
        self._openproject_url = openproject_url
        self._proxy = proxy
        self._prepare_data_dir()
        provider = discover(settings.oidc_issuer)
        self._exchange = TokenExchange(settings, str(provider.token_endpoint))
        login = self._login(provider)
        self.auth: AuthProvider = login
        if settings.github is not None:
            self.auth = MultiAuth(
                server=login,
                server_source_id="login",
                verifiers={"github": GitHubActionsVerifier(settings.github)},
                required_scopes=[],
            )

    def _prepare_data_dir(self) -> None:
        path = self._settings.data_dir
        try:
            path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=path):
                pass
        except OSError as e:
            raise ConfigurationError(
                f"{DATA_DIR}: cannot write to {path} ({e.strerror})"
            ) from e
        fastmcp.settings.home = path

    def _login(self, provider: OIDCConfiguration) -> OAuthProxy:
        settings = self._settings
        return LoginProxy(
            upstream_authorization_endpoint=str(provider.authorization_endpoint),
            upstream_token_endpoint=str(provider.token_endpoint),
            upstream_client_id=settings.oidc_client_id,
            upstream_client_secret=settings.oidc_client_secret,
            token_verifier=ProviderTokenVerifier(
                jwks_uri=str(provider.jwks_uri),
                issuer=settings.oidc_issuer,
                audience=settings.oidc_client_id,
                algorithm=_ALGORITHM,
                required_scopes=_LOGIN_SCOPES,
            ),
            base_url=settings.public_url,
            forward_resource=False,
            allowed_client_redirect_uris=list(settings.allowed_redirect_uris),
            jwt_signing_key=settings.jwt_signing_key,
            client_registration_ttl_seconds=_REGISTRATION_TTL_SECONDS,
        )

    def client(self) -> OpenProjectClient:
        """Build the OpenProject client for the caller of the current request."""
        access = get_access_token()
        if access is None:
            raise SignInError(f"This request has no login. {LOG_IN_AGAIN}")
        issuer = access.claims.get("iss")
        if issuer == GITHUB_ISSUER and self._settings.github is not None:
            return OpenProjectClient(
                base_url=self._openproject_url,
                api_key=self._settings.github.api_key,
                unauthorized_hint="An administrator must check the GitHub bot's key.",
                proxy=self._proxy,
            )
        if issuer != self._settings.oidc_issuer:
            raise SignInError("This token source has no OpenProject identity.")
        subject_token = access.token
        return OpenProjectClient(
            base_url=self._openproject_url,
            bearer_token=_once(lambda: self._exchange(subject_token)),
            unauthorized_hint=f"OpenProject did not accept your login. {LOG_IN_AGAIN}",
            proxy=self._proxy,
        )

    def may_use(self, context: AuthContext) -> bool:
        """People may use every active tool; any other caller may only read."""
        if context.token is None:
            return False
        is_person = context.token.claims.get("iss") == self._settings.oidc_issuer
        return is_person or "read" in context.component.tags


async def _healthz(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def serve(mcp: FastMCP, access: RemoteAccess, settings: HttpSettings) -> None:
    """Run the HTTP server with the login in front of every MCP request."""
    use_one_format()
    mcp.auth = access.auth
    mcp.add_middleware(AuthMiddleware(auth=access.may_use))
    mcp.custom_route("/healthz", methods=["GET"])(_healthz)
    mcp.run(
        transport="http",
        show_banner=False,
        host=settings.bind_host,
        port=settings.port,
        path="/mcp",
        stateless_http=True,
        json_response=False,
        host_origin_protection=True,
        allowed_hosts=list(settings.allowed_hosts),
        allowed_origins=[settings.public_url],
        uvicorn_config={
            "access_log": False,
            "log_config": None,
            "limit_concurrency": _MAX_CONNECTIONS,
        },
    )
