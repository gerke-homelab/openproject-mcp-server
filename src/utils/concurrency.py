"""Run requests of one tool call at the same time."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar, copy_context
from typing import Any, TypeVar

__all__ = ["started", "wait_before_repeat"]

T = TypeVar("T")

_result_needed: ContextVar[asyncio.Event | None] = ContextVar(
    "result_needed", default=None
)


@asynccontextmanager
async def started(
    request: Coroutine[Any, Any, T],
) -> AsyncIterator[Callable[[], Awaitable[T]]]:
    """Run ``request`` alongside the body of the ``async with`` block.

    The body calls the yielded function where it needs the result, and sees an
    error only there. So the errors come in the order of the code, not of the
    answers. Until that call, a refused request is not repeated. A request that
    still runs at the end of the block is cancelled.
    """
    needed = asyncio.Event()
    context = copy_context()
    context.run(_result_needed.set, needed)
    task = asyncio.create_task(request, context=context)

    async def result() -> T:
        needed.set()
        return await task

    try:
        yield result
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def wait_before_repeat(delay: float) -> None:
    """Wait ``delay`` seconds, and in a ``started`` request until it is needed."""
    await asyncio.sleep(delay)
    needed = _result_needed.get()
    if needed is not None:
        await needed.wait()
