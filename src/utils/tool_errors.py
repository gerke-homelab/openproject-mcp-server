"""The one way in which a tool reports a failed call."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from fastmcp.exceptions import ToolError

from src.client import OpenProjectError, UnconfirmedWriteError, ValueNotStoredError

logger = logging.getLogger(__name__)


def wrote_nothing(error: Exception) -> bool:
    """Tell whether the error proves that the failed write changed nothing."""
    return isinstance(error, (OpenProjectError, ValueError)) and not isinstance(
        error, (UnconfirmedWriteError, ValueNotStoredError)
    )


def describe_failure(action: str, error: Exception) -> str:
    """Say what a tool tried to do, and why it failed.

    A ValueNotStoredError says that the write happened, so it gets no
    "Failed to ..." prefix, which would invite a retry. An UnconfirmedWriteError
    says that the write possibly happened, so it does not get that prefix either.
    Any other error that does not explain itself is a defect, which can also follow a
    completed write: its details go to the log and not to the caller.

    Args:
        action: What the tool tried to do, e.g. "assign work package"
        error: The exception that the client raised
    """
    if isinstance(error, ValueNotStoredError):
        return str(error)
    if isinstance(error, UnconfirmedWriteError):
        return f"Tried to {action}. {error}"
    if isinstance(error, (OpenProjectError, ValueError)):
        return f"Failed to {action}: {error}"
    logger.error("Tried to %s: unexpected error", action, exc_info=error)
    return (
        f"Tried to {action}, and stopped at an unexpected {type(error).__name__}. The "
        "server log has the details. If this call writes, check the current state in "
        "OpenProject before you repeat it."
    )


@contextmanager
def tool_errors(action: str) -> Iterator[None]:
    """Turn an exception into a ToolError, which marks the result as an error.

    A ToolError from inside the block passes unchanged.

    Args:
        action: What the tool tries to do, e.g. "assign work package"
    """
    try:
        yield
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(describe_failure(action, e)) from e
