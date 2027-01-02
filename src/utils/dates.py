"""The clock and the date and time parameters that the tools share."""

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from pydantic import AfterValidator


def now() -> datetime:
    """Return the current time in the timezone of the host."""
    return datetime.now().astimezone()


def today() -> date:
    return now().date()


def parse_timestamp(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def local_date(timestamp: str) -> date:
    """Return the date that an API timestamp has in the timezone of the host."""
    return parse_timestamp(timestamp).astimezone().date()


def start_of_day(day: date) -> str:
    """Return the start of a day of the host as a UTC timestamp for a filter."""
    return _as_utc(datetime.combine(day, time()))


def second_before(day: date) -> str:
    """Return the last whole second before a day of the host, as a UTC timestamp."""
    return _as_utc(datetime.combine(day, time()).astimezone() - timedelta(seconds=1))


def _as_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _check_iso_time(value: str) -> str:
    try:
        datetime.fromisoformat(value)
    except ValueError:
        got = json.dumps(value, ensure_ascii=False)
        raise ValueError(
            f"must be an ISO 8601 time, for example 2027-02-01T09:00:00Z or "
            f"2027-02-01T09:00:00+01:00. Got: {got}"
        ) from None
    return value


IsoTime = Annotated[str, AfterValidator(_check_iso_time)]
