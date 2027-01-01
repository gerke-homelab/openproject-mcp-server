"""A log format in which no logged value can look like a log line of its own."""

import logging
import re
from types import TracebackType

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"


class LineFormatter(logging.Formatter):
    """Escape control characters, and indent every line of a traceback."""

    def formatMessage(self, record: logging.LogRecord) -> str:
        """Format the record's line with all control characters escaped."""
        return _CONTROL.sub(
            lambda found: found[0].encode("unicode_escape").decode(),
            super().formatMessage(record),
        )

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        """Format the traceback so that no line starts like a record."""
        lines = super().formatException(ei).splitlines()
        return "\n".join(
            f"  | {_CONTROL.sub(lambda c: repr(c[0])[1:-1], line)}" for line in lines
        )


def use_one_format() -> None:
    """Send the records of FastMCP through the root handlers as well."""
    fastmcp_logger = logging.getLogger("fastmcp")
    fastmcp_logger.handlers.clear()
    fastmcp_logger.propagate = True
