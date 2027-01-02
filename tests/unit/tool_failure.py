"""Read the error of a tool call in a unit test."""

from collections.abc import Awaitable

import pytest
from fastmcp.exceptions import ToolError


async def failure(call: Awaitable[str]) -> str:
    """Return the message of a tool call that must fail."""
    with pytest.raises(ToolError) as caught:
        await call
    return str(caught.value)
