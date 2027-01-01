"""FastMCP's OAuth proxy and token verifier, adapted to a public address.

Four things differ from FastMCP. An outage of the identity provider is reported as
such and not as an invalid login. Refreshes of one login never run at the same time,
because the provider accepts each refresh token once. What a caller can store before a
login is small and short-lived. A client ID that is a URL counts only on a known host.
"""

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx2
from fastmcp.server.auth import (
    AccessToken,
    JWTVerifier,
    OAuthProxy,
    TokenVerificationError,
)
from fastmcp.server.auth.oauth_proxy.models import UpstreamTokenSet
from fastmcp.server.auth.oauth_proxy.upstream import OAuthError
from fastmcp.utilities.auth import decode_jwt_payload
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from src.client_documents import ClientDocuments, names_a_host

logger = logging.getLogger(__name__)

STATE_CHARACTERS = 2048
UNUSED_REGISTRATION_SECONDS = 3600
REPEATED_REFRESH_SECONDS = 10.0
REFRESH_BEFORE_EXPIRY_SECONDS = 30
TEMPORARY_ERRORS = ("temporarily_unavailable", "server_error")
_KEY_RETRY_SECONDS = 30.0
_CHECKS_AT_ONCE = 50
_UNAVAILABLE = "The identity provider does not answer. Try again later"


def unverified_claims(token: str) -> dict[str, Any]:
    """Read a token's claims without a check, only to choose how to check it."""
    try:
        claims = decode_jwt_payload(token)
    except (ValueError, KeyError, IndexError):
        return {}
    return claims if isinstance(claims, dict) else {}


class _KeyClient(httpx2.AsyncClient):
    """Fetches signing keys and remembers when that last failed."""

    def __init__(self) -> None:
        super().__init__(timeout=10)
        self._failed_at: float | None = None

    async def get(self, *args: Any, **kwargs: Any) -> httpx2.Response:
        try:
            response = await super().get(*args, **kwargs)
            response.raise_for_status()
            response.json()
        except (httpx2.HTTPError, ValueError):
            self._failed_at = time.monotonic()
            raise
        self._failed_at = None
        return response

    def failed_recently(self) -> bool:
        return (
            self._failed_at is not None
            and time.monotonic() - self._failed_at < _KEY_RETRY_SECONDS
        )


class ProviderTokenVerifier(JWTVerifier):
    """Tell a token that is invalid from one that cannot be checked at the moment."""

    def __init__(self, **kwargs: Any) -> None:
        self._key_client = _KeyClient()
        self._checks = 0
        super().__init__(
            http_client=self._key_client,
            jwks_refresh_interval=_KEY_RETRY_SECONDS,
            **kwargs,
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the verified token, or None if it is invalid.

        Raises:
            TokenVerificationError: the provider's signing keys cannot be read, or
                too many callers wait for them already.
        """
        if self._checks >= _CHECKS_AT_ONCE:
            raise TokenVerificationError(_UNAVAILABLE)
        self._checks += 1
        try:
            access = await super().verify_token(token)
        finally:
            self._checks -= 1
        if access is None and self._key_client.failed_recently():
            expiry = unverified_claims(token).get("exp")
            if isinstance(expiry, int | float) and expiry > time.time():
                raise TokenVerificationError(_UNAVAILABLE)
        return access


@dataclass(frozen=True)
class _Refreshed:
    request: RefreshToken
    scopes: frozenset[str]
    answer: OAuthToken
    until: float


class LoginProxy(OAuthProxy):
    """The login of people, backed by the identity provider."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            token_expiry_threshold_seconds=REFRESH_BEFORE_EXPIRY_SECONDS, **kwargs
        )
        self._refreshed: dict[str, _Refreshed] = {}
        if self._cimd_manager is None:
            raise TypeError("LoginProxy needs client metadata documents (enable_cimd)")
        self._documents = ClientDocuments(self._cimd_manager.get_client)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        """Find a registered client, or one that a document on a known host describes."""
        if names_a_host(client_id):
            return await self._documents.client(client_id)
        return await super().get_client(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Keep a registration for a short time until a login completes with it.

        FastMCP gives it the full lifetime when the client gets its first token.
        """
        self._maybe_cull_expired_state()
        await super().register_client(client_info)
        key = str(client_info.client_id)
        stored = await self._client_store.get(key=key)
        if stored is not None:
            await self._client_store.put(
                key=key, value=stored, ttl=UNUSED_REGISTRATION_SECONDS
            )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Start a login, unless the client wants too much stored for it."""
        if len(params.state or "") > STATE_CHARACTERS:
            raise AuthorizeError("invalid_request", "state is too long")
        return await super().authorize(client, params)

    def _repeated(self, client_id: str | None, token: str) -> _Refreshed | None:
        now = time.monotonic()
        self._refreshed = {k: v for k, v in self._refreshed.items() if v.until > now}
        found = self._refreshed.get(token)
        return found if found and found.request.client_id == client_id else None

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        """Find a refresh token, also if a parallel request has just used it."""
        repeated = self._repeated(client.client_id, refresh_token)
        if repeated is not None:
            return repeated.request
        return await super().load_refresh_token(client, refresh_token)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """Refresh a login once, and repeat the answer to parallel equal requests.

        Raises:
            TokenVerificationError: the provider did not answer. The client keeps its
                tokens. They still work, unless the provider rotated its own refresh
                token and that answer was lost.
        """
        grant = unverified_claims(refresh_token.token).get("grant")
        async with self._get_refresh_lock(str(grant)):
            repeated = self._repeated(client.client_id, refresh_token.token)
            if repeated is not None and repeated.scopes == set(scopes):
                return repeated.answer
            try:
                answer = await super().exchange_refresh_token(
                    client, refresh_token, scopes
                )
            except (httpx2.HTTPError, OAuthError, ValueError) as e:
                logger.warning("A login was not refreshed: %s", type(e).__name__)
                raise TokenVerificationError(_UNAVAILABLE) from e
            self._refreshed[refresh_token.token] = _Refreshed(
                refresh_token,
                frozenset(scopes),
                answer,
                time.monotonic() + REPEATED_REFRESH_SECONDS,
            )
            return answer

    async def _try_transparent_refresh(
        self, upstream_token_set: UpstreamTokenSet
    ) -> UpstreamTokenSet:
        try:
            return await super()._try_transparent_refresh(upstream_token_set)
        except (httpx2.HTTPError, OAuthError, ValueError) as e:
            is_refusal = isinstance(e, OAuthError) and e.error not in TEMPORARY_ERRORS
            if not is_refusal and upstream_token_set.expires_at <= time.time():
                raise TokenVerificationError(_UNAVAILABLE) from e
            raise
