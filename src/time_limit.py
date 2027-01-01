"""Time limit that all requests of one tool call share."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class TimeLimit:
    """The moment by which a tool call must have its answer."""

    seconds: float
    end: float

    def remaining(self) -> float:
        return self.end - time.monotonic()

    def __str__(self) -> str:
        return (
            f"Too little is left of the time limit of {self.seconds:g} s for one tool "
            f"call to continue. Do not repeat the call until OpenProject answers "
            f"again. If it answers but the call needs more time, ask for less data or "
            f"raise OPENPROJECT_MCP_TOOL_TIMEOUT."
        )


_current: ContextVar[TimeLimit | None] = ContextVar("time_limit", default=None)


@contextmanager
def time_limit(seconds: float) -> Iterator[None]:
    """Give all requests that start in this block, in any task, one time limit."""
    token = _current.set(TimeLimit(seconds, time.monotonic() + seconds))
    try:
        yield
    finally:
        _current.reset(token)


def current_time_limit() -> TimeLimit | None:
    return _current.get()
