"""The clock and the date parameter that the tools share."""

import json
import re
from datetime import date, datetime
from typing import Annotated

from pydantic import AfterValidator


def now() -> datetime:
    """Return the current time in the timezone of the host."""
    return datetime.now().astimezone()


def today() -> date:
    return now().date()


def _check_iso_date(value: str) -> str:
    try:
        if not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        got = json.dumps(value, ensure_ascii=False)
        raise ValueError(f"must be a date as YYYY-MM-DD. Got: {got}") from None
    return value


IsoDate = Annotated[str, AfterValidator(_check_iso_date)]
