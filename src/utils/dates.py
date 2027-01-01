"""The clock and the date parameter that the tools share."""

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated

from pydantic import AfterValidator


def now() -> datetime:
    """Return the current time in the timezone of the host."""
    return datetime.now().astimezone()


def today() -> date:
    return now().date()


def local_date(timestamp: str) -> date:
    """Return the date that an API timestamp has in the timezone of the host."""
    moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return moment.astimezone().date()


def start_of_day(day: date) -> str:
    """Return the start of a day of the host as a UTC timestamp for a filter."""
    return _midnight(day).strftime("%Y-%m-%dT%H:%M:%SZ")


def end_of_day(day: date) -> str:
    """Return the last microsecond of a day of the host as a UTC timestamp."""
    last = _midnight(day + timedelta(days=1)) - timedelta(microseconds=1)
    return last.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time()).astimezone(timezone.utc)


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
