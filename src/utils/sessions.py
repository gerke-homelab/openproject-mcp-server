"""HTTP sessions that live as long as one tool call."""

from collections.abc import AsyncIterator, Callable, Hashable
from contextlib import asynccontextmanager
from contextvars import ContextVar

import aiohttp

__all__ = ["session_of", "shared_sessions"]

_sessions: ContextVar[dict[Hashable, aiohttp.ClientSession] | None] = ContextVar(
    "sessions", default=None
)


@asynccontextmanager
async def shared_sessions() -> AsyncIterator[None]:
    """Let the requests of each client reuse connections within this block.

    The sessions belong to the block, not to the client: they close with it, so
    none outlives its event loop or a tool call.
    """
    sessions: dict[Hashable, aiohttp.ClientSession] = {}
    token = _sessions.set(sessions)
    try:
        yield
    finally:
        _sessions.reset(token)
        for session in sessions.values():
            await session.close()


@asynccontextmanager
async def session_of(
    client: Hashable, new_session: Callable[[], aiohttp.ClientSession]
) -> AsyncIterator[aiohttp.ClientSession]:
    """Yield the client's session in a ``shared_sessions`` block, else a new one."""
    shared = _sessions.get()
    if shared is None:
        async with new_session() as session:
            yield session
        return
    if client not in shared:
        shared[client] = new_session()
    yield shared[client]
