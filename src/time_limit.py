"""Time limit that all requests of one tool call share."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

DEFAULT_SECONDS = 50.0
SETTING = "OPENPROJECT_MCP_TOOL_TIMEOUT"


def describe_seconds(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds >= 1 else "less than 1 s"


@dataclass
class TimeLimit:
    """The moment by which ``scope``, mostly a tool call, must have its answer.

    ``last_failure`` says why the last request failed that no retry could solve.
    """

    seconds: float
    scope: str = "one tool call"
    end: float = field(init=False)
    last_failure: str = field(default="", init=False)

    def __post_init__(self) -> None:
        self.end = time.monotonic() + self.seconds

    def remaining(self) -> float:
        return self.end - time.monotonic()

    def explain(self) -> str:
        """Say how much of the limit is left and what the caller can do."""
        left = self.remaining()
        limit = f"time limit of {self.seconds:g} s for {self.scope}"
        if left > 0:
            state = (
                f"Of the {limit}, {describe_seconds(int(left))} is left, which is too "
                f"little to continue."
            )
        else:
            state = f"The {limit} is used up."
        return (
            f"{state} Do not repeat the call before OpenProject answers again. If it "
            f"answers but needs more time, ask for less data or raise {SETTING}."
        )


_current: ContextVar[TimeLimit | None] = ContextVar("time_limit", default=None)


@contextmanager
def time_limit(seconds: float) -> Iterator[None]:
    """Give all requests that start in this block, in any task, one time limit.

    Inside a block that ends earlier, the limit of that block stays.
    """
    limit = TimeLimit(seconds)
    outer = _current.get()
    if outer is not None and outer.end <= limit.end:
        limit = outer
    token = _current.set(limit)
    try:
        yield
    finally:
        _current.reset(token)


def current_time_limit() -> TimeLimit:
    """Return the limit of this tool call, or a new one outside a tool call."""
    return _current.get() or TimeLimit(DEFAULT_SECONDS)
