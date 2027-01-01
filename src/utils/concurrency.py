"""Run requests of one tool call at the same time."""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any, TypeVar

__all__ = ["started"]

T = TypeVar("T")


@asynccontextmanager
async def started(request: Coroutine[Any, Any, T]) -> AsyncIterator["asyncio.Task[T]"]:
    """Run ``request`` alongside the body of the ``async with`` block.

    The body awaits the task where it needs the result, and sees its error only
    there. So the errors come in the order of the code, not of the answers. A
    task that still runs at the end of the block is cancelled.
    """
    task = asyncio.ensure_future(request)
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
