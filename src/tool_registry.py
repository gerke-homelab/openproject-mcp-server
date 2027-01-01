"""Registry shim that tracks every tool at decoration time.

FastMCP's `mcp.list_tools()` returns only tools left active after tag
filtering, and FastMCP 3.x exposes no public API to enumerate disabled
tools. To let `list_capabilities` report filtered-out tools, `tracked_tool`
wraps `mcp.tool` and records each tool in `_ALL_TOOLS` before any filtering
is applied.

`mcp` is imported lazily inside `tracked_tool` to avoid the import cycle:
`src.server` imports the tool modules, which import this module.
"""

import functools
import inspect
from dataclasses import dataclass
from typing import Any

from src.utils.sessions import shared_sessions


@dataclass(frozen=True)
class ToolInfo:
    """A tool's identity as captured at decoration time."""

    name: str
    tags: frozenset[str]
    doc: str  # full docstring; consumers take the first line for summaries


_ALL_TOOLS: dict[str, ToolInfo] = {}


def tracked_tool(*args: Any, **kwargs: Any):
    """Drop-in replacement for `@mcp.tool` that also records the tool.

    Accepts the same arguments as `mcp.tool`. Records the decorated
    function's name (the `name` kwarg if given, else `fn.__name__`), its
    `tags`, and its full docstring into `_ALL_TOOLS`, then delegates to
    `mcp.tool` and returns its result unchanged. The requests of one call of an
    async tool share their connections.

    Tools return text, so by default they have no output schema. With one,
    FastMCP sends every result a second time as JSON (`{"result": "..."}`),
    and a client can give the model that escaped copy.
    """
    from src.server import mcp  # lazy import to avoid cycle

    kwargs.setdefault("output_schema", None)

    def decorator(fn):
        name = kwargs.get("name") or fn.__name__
        tags = frozenset(kwargs.get("tags") or set())
        doc = inspect.getdoc(fn) or ""
        _ALL_TOOLS[name] = ToolInfo(name=name, tags=tags, doc=doc)
        if not inspect.iscoroutinefunction(fn):
            return mcp.tool(*args, **kwargs)(fn)

        @functools.wraps(fn)
        async def call(*fn_args: Any, **fn_kwargs: Any) -> Any:
            async with shared_sessions():
                return await fn(*fn_args, **fn_kwargs)

        return mcp.tool(*args, **kwargs)(call)

    return decorator


def all_tools() -> dict[str, ToolInfo]:
    """Return a copy of the full tool registry, keyed by tool name."""
    return dict(_ALL_TOOLS)
