"""Report a delete that OpenProject does in a background job."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from src.client import OpenProjectAPIError
from src.utils.formatting import format_success

__all__ = ["report_background_delete"]

logger = logging.getLogger(__name__)

_WAITS = (0.5, 1.0, 2.0)
_MAX_SECONDS = 10.0


async def report_background_delete(
    what: str, read: Callable[[], Awaitable[Any]], check: str, repeat: str
) -> str:
    """Say if an accepted delete is done, after a few reads of the resource.

    OpenProject accepts the delete before it does it, and the job can fail later.

    Args:
        what: The resource, as in "Project #5"
        read: Reads the resource; an API error 404 means that it is gone
        check: Call of the tool that reads the resource
        repeat: Call of the tool that deletes the resource
    """
    state = "was still there a few seconds later"
    try:
        async with asyncio.timeout(_MAX_SECONDS):
            for wait in _WAITS:
                await asyncio.sleep(wait)
                await read()
    except OpenProjectAPIError as e:
        if e.status == 404:
            return format_success(f"{what} is deleted.")
        logger.info("The read after a delete was refused: %s", e)
        state = f"could not be read afterwards (API error {e.status})"
    except Exception as e:
        logger.info("The read after a delete failed: %r", e)
        state = "could not be read afterwards"
    return format_success(
        f"OpenProject accepted the delete of {what[0].lower()}{what[1:]} and does it "
        f"in the background. It {state}, so it is not known yet if the delete works.\n"
        f"Check later with `{check}`, or in OpenProject if this server does not offer "
        "that tool: a 404 error means that it is deleted. If it is still there after "
        "some minutes, the job can have failed or still wait for its turn. "
        f"`{repeat}` then starts a new one."
    )
