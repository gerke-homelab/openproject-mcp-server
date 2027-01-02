"""Limits on what one HTTP request may cost, and retryable answers in an outage."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Hashable

from fastmcp.server.auth import AccessToken, TokenVerificationError
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

MCP_BODY_BYTES = 16 * 1024 * 1024
MCP_BYTES_IN_FLIGHT = 24 * 1024 * 1024
MCP_BYTES_IN_FLIGHT_PER_USER = 16 * 1024 * 1024
MCP_FREE_BYTES = 32 * 1024
JSON_VALUE_BYTES = 32
BODY_BYTES = 64 * 1024
LOGIN_BODY_BYTES = 8 * 1024
QUERY_BYTES = 4 * 1024
MCP_BODY_SECONDS = 60.0
BODY_SECONDS = 3.0
UNFINISHED_BODIES = 50
REGISTRATIONS_PER_MINUTE = 120
LOGIN_PAGES_PER_MINUTE = 300
RETRY_AFTER_SECONDS = 15


class _Refused(Exception):
    def __init__(self, status: int, error: str, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.error = error
        self.description = description

    def response(self) -> JSONResponse:
        headers = {"Connection": "close", "Cache-Control": "no-store"}
        if self.status in {429, 503}:
            headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
        return JSONResponse(
            {"error": self.error, "error_description": self.description},
            status_code=self.status,
            headers=headers,
        )


def _too_large() -> _Refused:
    return _Refused(
        413, "invalid_request", "The request body has too many bytes or JSON values"
    )


def _json_size(body: bytes) -> int:
    """Count the bytes of JSON text, and JSON_VALUE_BYTES more for each value.

    The parsed values can take many times the memory of the text. Every value but the
    first follows one of the three characters.
    """
    values = body.count(b",") + body.count(b"[") + body.count(b"{")
    return len(body) + values * JSON_VALUE_BYTES


class _Rate:
    """A token bucket for all callers together."""

    def __init__(self, per_minute: int) -> None:
        self._per_minute = per_minute
        self._left = float(per_minute)
        self._updated = time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        gained = (now - self._updated) * self._per_minute / 60
        self._left = min(self._per_minute, self._left + gained)
        self._updated = now
        if self._left < 1:
            return False
        self._left -= 1
        return True


def _user(scope: Scope) -> Hashable:
    """Name the user that the login found for a request."""
    access = getattr(scope.get("user"), "access_token", None)
    claims = access.claims if isinstance(access, AccessToken) else {}
    return str(claims.get("iss")), str(claims.get("sub"))


class _LargeBodies:
    """The size of the large MCP requests in progress, for each user and together.

    The first MCP_FREE_BYTES of every request are free, so that ordinary tool calls work
    while large uploads use up the limits.
    """

    def __init__(self) -> None:
        self._held: Counter[Hashable] = Counter()

    def add(self, user: Hashable, before: int, now: int) -> None:
        """Count a body that grew, or refuse it if too much is held."""
        growth = self._counted(now) - self._counted(before)
        if growth and (
            self._held[user] + growth > MCP_BYTES_IN_FLIGHT_PER_USER
            or self._held.total() + growth > MCP_BYTES_IN_FLIGHT
        ):
            raise _Refused(
                503, "temporarily_unavailable", "Too many large requests at once"
            )
        self._held[user] += growth

    def remove(self, user: Hashable, size: int) -> None:
        """Forget a body whose request is over."""
        self._held[user] -= self._counted(size)
        if not self._held[user]:
            del self._held[user]

    @staticmethod
    def _counted(size: int) -> int:
        return max(0, size - MCP_FREE_BYTES)


class _Arrival:
    """A request body that must be complete before a deadline."""

    def __init__(self, seconds: float) -> None:
        self._deadline = asyncio.get_running_loop().time() + seconds
        self._timeout: asyncio.Timeout | None = None

    async def next_part(self, receive: Receive) -> Message:
        """Wait for more of the body, until the deadline."""
        try:
            async with asyncio.timeout_at(self._deadline) as self._timeout:
                return await receive()
        except TimeoutError:
            raise _Refused(
                408, "invalid_request", "The request body did not arrive in time"
            ) from None
        finally:
            self._timeout = None

    def give_up(self) -> None:
        """Move the deadline to now."""
        self._deadline = asyncio.get_running_loop().time()
        if self._timeout and not self._timeout.expired():
            self._timeout.reschedule(self._deadline)


class RequestGuard:
    """The outermost layer of the HTTP app.

    It bounds what a caller without a login can make the server hold or store. The
    rates count all callers together, because the server cannot know the address of a
    caller behind a proxy. /token has no rate, so that nobody can stop the refreshes of
    other users.
    """

    def __init__(self, app: ASGIApp, mcp_path: str) -> None:
        self._app = app
        self._mcp_path = mcp_path
        self._large_bodies = _LargeBodies()
        self._unfinished: dict[_Arrival, None] = {}
        login_pages = _Rate(LOGIN_PAGES_PER_MINUTE)
        self._rates = {
            "/register": _Rate(REGISTRATIONS_PER_MINUTE),
            "/authorize": login_pages,
            "/consent": login_pages,
            "/auth/callback": login_pages,
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        if scope["path"] == f"{self._mcp_path}/":
            raw_path = self._mcp_path.encode()
            scope = {**scope, "path": self._mcp_path, "raw_path": raw_path}
        started = False

        async def watched_send(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            self._check_head(scope)
            await self._run(scope, receive, watched_send)
        except (_Refused, TokenVerificationError) as e:
            if started:
                raise
            refused = (
                e
                if isinstance(e, _Refused)
                else _Refused(503, "temporarily_unavailable", str(e))
            )
            await refused.response()(scope, receive, send)
        except ClientDisconnect:
            logger.info("A caller left before its request to %s ended", scope["path"])

    def _body_limit(self, path: str) -> int:
        if path == self._mcp_path:
            return MCP_BODY_BYTES
        if path in {"/register", "/authorize"}:
            return LOGIN_BODY_BYTES
        return BODY_BYTES

    def _check_head(self, scope: Scope) -> None:
        path = scope["path"]
        if len(scope.get("query_string", b"")) > QUERY_BYTES:
            raise _Refused(414, "invalid_request", "The query is too long")
        length = Headers(scope=scope).get("content-length", "")
        if length.isdecimal() and int(length) > self._body_limit(path):
            raise _too_large()
        rate = self._rates.get(path)
        if rate and scope["method"] != "OPTIONS" and not rate.take():
            raise _Refused(
                429, "temporarily_unavailable", "Too many logins. Try again later"
            )

    def _start_arrival(self, is_mcp: bool) -> _Arrival:
        """Begin to wait for a body.

        Only /mcp reads a body after a login. Of all others, a limited number may be
        unfinished, and a new one ends the oldest. So callers that stall cannot use up
        the connections, and a login passes, because its body arrives at once.
        """
        if is_mcp:
            return _Arrival(MCP_BODY_SECONDS)
        arrival = _Arrival(BODY_SECONDS)
        self._unfinished[arrival] = None
        if len(self._unfinished) > UNFINISHED_BODIES:
            oldest = next(iter(self._unfinished))
            del self._unfinished[oldest]
            oldest.give_up()
        return arrival

    async def _run(self, scope: Scope, receive: Receive, send: Send) -> None:
        is_mcp = scope["path"] == self._mcp_path
        limit = self._body_limit(scope["path"])
        size = 0
        user: Hashable = None
        arrival: _Arrival | None = None
        complete = False

        async def limited_receive() -> Message:
            nonlocal size, user, arrival, complete
            if complete:
                return await receive()
            arrival = arrival or self._start_arrival(is_mcp)
            message = await arrival.next_part(receive)
            part = message.get("body", b"")
            grown = size + (_json_size(part) if is_mcp else len(part))
            if grown > limit:
                raise _too_large()
            if is_mcp:
                user = _user(scope)
                self._large_bodies.add(user, size, grown)
            size = grown
            complete = not message.get("more_body", False)
            if complete:
                self._unfinished.pop(arrival, None)
            return message

        try:
            await self._app(scope, limited_receive, send)
        finally:
            if arrival:
                self._unfinished.pop(arrival, None)
            if is_mcp:
                self._large_bodies.remove(user, size)
