"""
OpenProject API Client

A comprehensive async client for OpenProject API v3 with proxy support.
"""

import asyncio
import base64
import json
import logging
import math
import os
import re
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar
from urllib.parse import quote, urljoin, urlsplit

import aiohttp
import truststore

from src.time_limit import SETTING, TimeLimit, current_time_limit, describe_seconds
from src.utils.concurrency import wait_before_repeat
from src.utils.id_filters import ID_LIST_SHAPE, id_filter
from src.utils.list_fields import read_list_page
from src.utils.sessions import session_of

# Configure logging
logger = logging.getLogger(__name__)

# Version information
__version__ = "3.0.0"

# OpenProject custom-field properties are always named customField<N> (e.g.
# customField12). We restrict the custom_fields dict to this pattern before
# merging so a stray/typo'd key (e.g. "subject", "lockVersion") can't silently
# overwrite a real top-level work-package property.
_CUSTOM_FIELD_KEY = re.compile(r"^customField\d+$")

_INVALID_QUERY = "urn:openproject-org:api:v3:errors:InvalidQuery"


_PAGE_SIZE = 1000
_COLLECTION_LIMIT = 5000


def _offset_to_page(offset: int, page_size: int) -> int:
    """Translate a row offset into OpenProject's page number.

    OpenProject API v3's ``offset`` query parameter is a **1-based page number**,
    not a row index (see https://www.openproject.org/docs/api/collections — "offset
    (page number for offset-based pagination)"). Our tools, however, expose
    ``offset`` as a starting *row* index (0, page_size, 2*page_size, …). Passing
    that value straight through made ``offset=page_size`` request page N and return
    zero results for any multi-page result set (WP #1011).
    """
    # Clamp to a valid 1-based page: a negative offset floor-divides below 1.
    return max(1, (offset // page_size) + 1)


REQUESTED_WAIT = "The server asks to wait"


def _retry_after_seconds(value: str) -> float | None:
    """Return the wait that a Retry-After header asks for, or None if invalid."""
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            seconds = (date - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def without_credentials(text: str, *configured_urls: str | None) -> str:
    """Remove ``user:password@`` from each URL in a text, for errors and logs.

    The credentials of a configured URL are removed by value, so that they are
    found also if the URL has no scheme or is not valid.
    """
    for url in configured_urls:
        url = url or ""
        credentials, at, _ = (url.partition("://")[2] or url).rpartition("@")
        if credentials:
            for form in (credentials, quote(credentials, safe="%:/?#[]@!$&'()*+,;=")):
                text = text.replace(form + at, "")
    return re.sub(r"://[^/?#\s]*@", "://", text)


class ValueNotStoredError(ValueError):
    """A write succeeded, but the server did not store every value that was sent.

    ``resource`` is the answer of the server in the form that was compared: a new
    relation starts at the work package of the request.
    """

    def __init__(self, message: str, resource: dict) -> None:
        super().__init__(message)
        self.resource = resource


class OpenProjectError(Exception):
    """A failed request, with a text that explains it to the caller."""


class OpenProjectAPIError(OpenProjectError):
    """OpenProject refused the request (4xx, not 429), so a write changed nothing."""

    def __init__(self, message: str, response_text: str, status: int | None = None):
        super().__init__(message)
        self.response_text = response_text
        self.status = status

    @property
    def is_invalid_query(self) -> bool:
        """Whether OpenProject refused the query, alone or among several errors."""
        return _INVALID_QUERY in self.response_text


class UnconfirmedWriteError(OpenProjectError):
    """A write reached the server, but no usable answer says what it did."""


@dataclass
class _Delivery:
    """What the HTTP layer saw of one request, and the time limit of its connection.

    ``connect_timer`` runs only while a connection is made: aiohttp's own limit also
    counts the wait for a free place in the connection pool.
    """

    connect_seconds: float
    connect_timer: asyncio.Timeout = dataclass_field(
        default_factory=lambda: asyncio.timeout(None)
    )
    is_connecting: bool = False
    is_sent: bool = False
    status: int | None = None
    redirected_to: str = ""

    @property
    def reached_server(self) -> bool:
        return self.is_sent or self.status is not None

    def start_connection(self) -> None:
        self.is_connecting = True
        now = asyncio.get_running_loop().time()
        self.connect_timer.reschedule(now + self.connect_seconds)

    def end_connection(self) -> None:
        if not self.connect_timer.expired():
            self.is_connecting = False
            self.connect_timer.reschedule(None)


def _redirect_target(url: str, location: str) -> str:
    """Return the absolute address of a redirect, or "" if it is not usable."""
    try:
        target = urljoin(url, location)
        return target if urlsplit(target).netloc and location else ""
    except ValueError:
        return ""


def _origin(url: str) -> str:
    """Return the scheme, host and port of a URL, without credentials."""
    if not url:
        return ""
    address = urlsplit(url)
    default_port = {"http": ":80", "https": ":443"}.get(address.scheme, "")
    host = address.netloc.rpartition("@")[2].lower().removesuffix(default_port)
    return f"{address.scheme}://{host}"


def _delivery_trace() -> aiohttp.TraceConfig:
    """Record the steps of a request in its ``_Delivery``."""

    async def start_connection(session: Any, context: Any, params: Any) -> None:
        context.trace_request_ctx.start_connection()

    async def end_connection(session: Any, context: Any, params: Any) -> None:
        context.trace_request_ctx.end_connection()

    async def note_send(session: Any, context: Any, params: Any) -> None:
        context.trace_request_ctx.is_sent = True

    async def note_redirect(session: Any, context: Any, params: Any) -> None:
        context.trace_request_ctx.redirected_to = _redirect_target(
            str(params.url), params.response.headers.get("Location", "")
        )

    trace = aiohttp.TraceConfig()
    trace.on_connection_create_start.append(start_connection)
    trace.on_connection_create_end.append(end_connection)
    trace.on_request_headers_sent.append(note_send)
    trace.on_request_redirect.append(note_redirect)
    return trace


async def _send_once(
    request: aiohttp.ClientRequest, send: aiohttp.ClientHandlerType
) -> aiohttp.ClientResponse:
    """Keep aiohttp from sending a write again after a broken connection.

    aiohttp does this for a DELETE or PUT, and only after these two errors.
    """
    try:
        return await send(request)
    except (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError) as e:
        raise aiohttp.ClientConnectionError(str(e)) from e


def _prepare_custom_fields(custom_fields: dict | None, schema: dict) -> dict:
    """Validate custom fields against a form schema and return the values to send.

    The schema lists exactly the custom fields of the project and type. A bare
    string for a long-text ("Formattable") field is wrapped as ``{"raw": ...}``,
    because OpenProject discards the bare string.

    Raises:
        ValueError: If a key is not a custom field that this tool can write.
    """
    if not custom_fields:
        return {}

    prepared: dict[str, Any] = {}
    problems = []
    for key, value in custom_fields.items():
        if not _CUSTOM_FIELD_KEY.fullmatch(key):
            problems.append(
                f"{key!r} is not a custom field key: it must match 'customField<N>'"
            )
            continue
        field = schema.get(key)
        if field is None:
            problems.append(
                f"{key} does not exist for this project and work package type"
            )
            continue
        label = f"{key} ({field.get('name')})"
        if field.get("location") == "_links":
            problems.append(
                f"{label} is a link-type custom field (list, user, version or "
                f"hierarchy), which this tool does not support"
            )
        elif field.get("writable") is False:
            problems.append(f"{label} is read-only")
        elif field.get("type") == "Formattable" and isinstance(value, str):
            prepared[key] = {"raw": value}
        elif (
            field.get("type") == "Formattable"
            and value is not None
            and not (isinstance(value, dict) and "raw" in value)
        ):
            problems.append(f'{label} is long text: give a string or {{"raw": "..."}}')
        elif (
            field.get("type") == "Boolean"
            and value is not None
            and not isinstance(value, bool)
        ):
            problems.append(f"{label} is a boolean: give true, false or null")
        elif field.get("type") in ("String", "Link") and isinstance(
            value, (dict, list)
        ):
            problems.append(f"{label} is text: give a string")
        elif field.get("type") in ("String", "Link") and isinstance(
            value, (bool, int, float)
        ):
            prepared[key] = json.dumps(value)
        else:
            prepared[key] = value

    if problems:
        available = ", ".join(
            f"{key} ({field.get('name')})"
            for key, field in schema.items()
            if _CUSTOM_FIELD_KEY.fullmatch(key)
            and field.get("location") != "_links"
            and field.get("writable") is not False
        )
        raise ValueError(
            f"Nothing was written. {'; '.join(problems)}. "
            f"Available custom fields: {available or 'none'}."
        )
    return prepared


def _collapse_spaces(name: str) -> str:
    """Trim a project name and collapse its whitespace, as OpenProject stores it."""
    return " ".join(name.split())


_INVISIBLE = re.compile(r"[\x00-\x1f\x7f\u200b\u200c\u200d\u2060\ufeff]")


def _remove_invisible(text: str) -> str:
    """Remove control and zero-width characters, as OpenProject does."""
    return _INVISIBLE.sub("", text)


def _empty_if_blank(text: str) -> str:
    """Return an empty text for a text of only whitespace, as OpenProject does."""
    return text if text.strip() else ""


def _link_to(collection: str, resource_id: int | str | None) -> dict[str, str | None]:
    """Build a HAL link to a resource; an ID of None builds the link that clears it."""
    if resource_id is None:
        return {"href": None}
    return {"href": f"/api/v3/{collection}/{resource_id}"}


def _text_or_value(value: Any) -> Any:
    """Return the raw text of a Formattable value, and any other value as it is."""
    if isinstance(value, dict) and "raw" in value:
        return value["raw"]
    return value


def _is_empty(value: Any) -> bool:
    return value is None or value == ""


_DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%G-W%V-%u", "%Y-%j")


def _is_same_date(sent: str, stored: str) -> bool:
    day = sent.strip().split("T")[0]
    for date_format in _DATE_FORMATS:
        try:
            return datetime.strptime(day, date_format).date().isoformat() == stored
        except ValueError:
            continue
    return False


def _is_same_moment(sent: str, stored: str) -> bool:
    """Compare two ISO 8601 times to the second; one without a zone is in UTC."""
    moments = []
    for text in (sent, stored):
        try:
            moment = datetime.fromisoformat(text).replace(microsecond=0)
        except ValueError:
            return False
        moments.append(moment if moment.tzinfo else moment.replace(tzinfo=UTC))
    return moments[0] == moments[1]


_DURATION = re.compile(
    r"P(?:([\d.]+)D)?(?:T(?:([\d.]+)H)?(?:([\d.]+)M)?(?:([\d.]+)S)?)?"
)
_SECONDS_PER_UNIT = (86400, 3600, 60, 1)


def _is_same_duration(sent: str, stored: str) -> bool:
    """Compare two ISO 8601 durations; OpenProject cuts off parts of a second."""
    seconds = []
    for duration in (sent, stored):
        match = _DURATION.fullmatch(duration)
        if match is None:
            return False
        amounts = (float(amount or 0) for amount in match.groups())
        seconds.append(
            sum(a * s for a, s in zip(amounts, _SECONDS_PER_UNIT, strict=True))
        )
    return abs(seconds[0] - seconds[1]) <= 1


def _canonical_url(url: str) -> str:
    """Lowercase the scheme and host, and add the scheme that OpenProject adds."""
    url = url.strip()
    if not re.match(r"[a-z][a-z0-9+.-]*://", url, re.IGNORECASE):
        url = f"http://{url}"
    scheme, _, rest = url.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    user, at, host = authority.rpartition("@")
    return f"{scheme.lower()}://{user}{at}{host.lower()}{rest[len(authority) :]}"


_BLANK_IS_NULL_TYPES = ("Date", "Integer", "Float", "Link")


def _is_stored(sent: Any, stored: Any, field_type: str | None) -> bool:
    """Tell whether a stored value is the sent value after server-side casting.

    OpenProject stores text unchanged, including line breaks and edge spaces. It
    casts numbers, rounds a float field to double precision, rewrites dates to
    YYYY-MM-DD, and adds or lowercases a URL scheme. It stores blank text as null
    in a field that is not text. Of an object, only the sent keys are compared.
    """
    sent, stored = _text_or_value(sent), _text_or_value(stored)
    if field_type in _BLANK_IS_NULL_TYPES and isinstance(sent, str):
        sent = sent.strip()
    if _is_empty(sent) or _is_empty(stored):
        return _is_empty(sent) and _is_empty(stored)
    if field_type == "Date":
        return _is_same_date(str(sent), stored)
    if field_type == "DateTime":
        return _is_same_moment(str(sent), str(stored))
    if field_type == "Duration":
        return _is_same_duration(str(sent), str(stored))
    if field_type == "Integer":
        try:
            return Decimal(sent) == Decimal(stored)
        except (InvalidOperation, TypeError, ValueError):
            return False
    if field_type == "Float":
        try:
            return float(sent) == float(stored)
        except (TypeError, ValueError):
            return False
    if field_type == "Link":
        return _canonical_url(str(sent)) == _canonical_url(str(stored))
    if isinstance(sent, dict) and isinstance(stored, dict):
        return all(stored.get(key) == value for key, value in sent.items())
    return bool(sent == stored)


def _link_ids(link: Any) -> list[str]:
    """Return the resource IDs of one link or a list of links."""
    links = link if isinstance(link, list) else [link or {}]
    return [item["href"].rsplit("/", 1)[-1] for item in links if item.get("href")]


_QUERY_NAME_ALIASES = {
    "assignedto": "assignee",
    "createdon": "createdat",
    "doneratio": "percentagedone",
    "estimatedhours": "estimatedtime",
    "spenthours": "spenttime",
    "updatedon": "updatedat",
}


def _canonical_id(link_id: str) -> str:
    """Reduce an ID to one spelling; the API renames query columns and sorts.

    It accepts internal names such as due_date, done_ratio or cf_2 and stores
    dueDate, percentageDone or customField2.
    """
    name, dash, direction = link_id.partition("-")
    name = re.sub(r"^cf_(\d+)$", r"customField\1", name).replace("_", "").lower()
    return f"{_QUERY_NAME_ALIASES.get(name, name)}{dash}{direction}"


def _same_ids(sent: list[str], stored: list[str]) -> bool:
    return [_canonical_id(i) for i in sent] == [_canonical_id(i) for i in stored]


def _describe_link(link: Any) -> str:
    links = link if isinstance(link, list) else [link or {}]
    names = [
        f"{item['title']!r} (id {item_id})" if item.get("title") else f"id {item_id}"
        for item in links
        for item_id in _link_ids(item)
    ]
    return ", ".join(names) or "nothing"


def _describe(value: Any) -> str:
    value = _text_or_value(value)
    return "nothing" if _is_empty(value) else repr(value)[:100]


_DATE_COUNTERPART = {"startDate": "date", "dueDate": "date", "date": "dueDate"}

_BUILT_IN_TYPES = {
    "startDate": "Date",
    "dueDate": "Date",
    "date": "Date",
    "endDate": "Date",
    "spentOn": "Date",
    "remindAt": "DateTime",
    "hours": "Duration",
    "percentageDone": "Integer",
}


_FIELDS_HIDDEN_WITHOUT_PERMISSION = {
    "User": ("admin",),
    "Project": ("description", "status", "statusExplanation"),
}

_DEFAULT_REMEDY = "Do not repeat the call; correct the stored values if necessary."
_REMEDIES = {
    "Attachment": "Delete the attachment and upload it again.",
    "The list of file links": (
        "List the file links of the work package, and link only the files that are "
        "missing."
    ),
}


def _verify_stored(
    response: dict, sent: dict, resource: str, outcome: str, schema: dict | None = None
) -> None:
    """Raise if the server did not store every value that the caller sent.

    OpenProject can answer with success and still ignore a value, for example a
    date that it derives. A milestone has one ``date`` in place of two dates.

    OpenProject leaves some values out if the user has no permission to see them.
    Such a value is unknown, not lost. A member can also keep roles that were not
    sent, for example from a group. Both become a note for ``format_notes``.

    Args:
        response: The resource that the server returned. Gets the key ``_notes``
            if there is a note.
        sent: The request payload; it must hold only what the caller asked for.
            ``_meta`` and ``password`` are not compared: no answer holds them.
        resource: Name of the resource for the message, e.g. "Work package".
        outcome: What happened to the resource ("created" or "updated").
        schema: The form schema, which gives the types of the custom fields.

    Raises:
        ValueNotStoredError: Names each field, the value sent and the value stored.
    """
    problems = []
    notes = []
    unknown = []
    hidden = _FIELDS_HIDDEN_WITHOUT_PERMISSION.get(resource, ())
    date_hint = ""
    for name, value in sent.items():
        if name in ("lockVersion", "_links", "_meta", "password"):
            continue
        if name in hidden and name not in response:
            unknown.append(name)
            continue
        stored = response.get(name, response.get(_DATE_COUNTERPART.get(name, name)))
        field_type = _BUILT_IN_TYPES.get(name) or (schema or {}).get(name, {}).get(
            "type"
        )
        if not _is_stored(value, stored, field_type):
            if name in _DATE_COUNTERPART and resource == "Work package":
                date_hint = (
                    " OpenProject derives the dates of an automatically scheduled "
                    "parent or successor, and moves dates off non-working days."
                )
            problems.append(
                f"{name}: asked for {_describe(value)}, stored {_describe(stored)}"
            )
    stored_links = response.get("_links", {})
    for name, link in sent.get("_links", {}).items():
        if name in hidden and name not in stored_links:
            unknown.append(name)
            continue
        stored_link = stored_links.get(name)
        sent_ids, stored_ids = _link_ids(link), _link_ids(stored_link)
        if name == "roles":
            other_roles = [
                role
                for role in stored_link or []
                if not set(_link_ids(role)) <= set(sent_ids)
            ]
            if other_roles:
                notes.append(
                    f"The member also has roles that were not sent, for example from "
                    f"a group: {_describe_link(other_roles)}."
                )
            is_stored = set(sent_ids) <= set(stored_ids)
        else:
            is_stored = _same_ids(sent_ids, stored_ids)
        if not is_stored:
            problems.append(
                f"{name}: asked for {_describe_link(link)}, "
                f"stored {_describe_link(stored_link)}"
            )
    if unknown:
        notes.append(
            f"{', '.join(unknown)} could not be checked, because OpenProject does not "
            f"show it to this user."
        )
    if notes:
        response["_notes"] = notes
    if problems:
        remedy = _REMEDIES.get(resource, _DEFAULT_REMEDY)
        if response.get("id") is not None:
            resource = f"{resource} #{response['id']}"
        raise ValueNotStoredError(
            f"{resource} was {outcome}, but OpenProject did "
            f"not store every value. {'; '.join(problems)}. The other values were "
            f"saved.{date_hint} {remedy}{''.join(f' {note}' for note in notes)}",
            response,
        )


def _require_allowed_links(links: dict, schema: dict) -> None:
    """Raise if the form does not allow a type, status or priority.

    OpenProject replaces such a value with the default when it creates a work
    package.
    """
    for name in ("type", "status", "priority"):
        allowed = schema.get(name, {}).get("_embedded", {}).get("allowedValues")
        if name not in links or allowed is None:
            continue
        requested = _link_ids(links[name])
        if requested not in [[str(value["id"])] for value in allowed]:
            options = ", ".join(f"{v['name']} (id {v['id']})" for v in allowed)
            raise ValueError(
                f"Nothing was written. {name} id {requested[0]} is not allowed for a "
                f"new work package of this project and type. Allowed: {options}."
            )


def _require_lag_support(relation_type: str | None) -> None:
    """Raise if OpenProject would discard a lag on this relation type."""
    if relation_type not in ("follows", "precedes"):
        raise ValueError(
            f"Nothing was written. A lag is valid only for 'follows' and "
            f"'precedes' relations, not for {relation_type!r}."
        )


_REVERSE_RELATION_TYPES = {
    "follows": "precedes",
    "blocks": "blocked",
    "duplicates": "duplicated",
    "includes": "partof",
    "requires": "required",
}


def _relation_seen_from(work_package_id: int, relation: dict) -> dict:
    """Return a relation in the direction that starts at the given work package.

    OpenProject stores "A precedes B" as "B follows A".
    """
    links = relation.get("_links", {})
    if _link_ids(links.get("to")) != [str(work_package_id)]:
        return relation
    relation_type = relation.get("type", "")
    return {
        **relation,
        "type": _REVERSE_RELATION_TYPES.get(relation_type, relation_type),
        "_links": {**links, "from": links["to"], "to": links.get("from")},
    }


def _values_by_file(files: list[dict]) -> dict[str, Any]:
    """Return each value of the linked files under a name that is unique."""
    return {
        f"{name} of file {file['id']}": value
        for file in files
        for name, value in file.items()
    }


def _linked_file_data(answer: dict) -> dict[str, Any]:
    links = answer.get("_embedded", {}).get("elements", [])
    return _values_by_file([link["originData"] for link in links])


class OpenProjectClient:
    """Client for the OpenProject API v3 with optional proxy support"""

    # Total attempts for a single request before giving up (includes the first
    # try). Retries apply only to transient failures (429 / 5xx / network).
    _MAX_RETRIES: ClassVar[int] = 4
    # Base for exponential backoff (seconds): 1, 2, 4, ... per attempt.
    _BACKOFF_BASE: ClassVar[float] = 1.0
    _MAX_RETRY_AFTER: ClassVar[float] = 30.0
    _CONNECT_TIMEOUT: ClassVar[float] = 5.0
    _MIN_CONNECT_TIME: ClassVar[float] = 1.0
    _READ_SHARE: ClassVar[float] = 0.6
    MIN_WRITE_TIME: ClassVar[float] = 5.0
    _UPLOAD_SECONDS: ClassVar[float] = 60.0
    _MAX_CONNECTIONS: ClassVar[int] = 5
    _MAX_IDLE_SECONDS: ClassVar[float] = 2.0

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        proxy: str | None = None,
        ca_bundle: str | None = None,
        *,
        bearer_token: Callable[[], Awaitable[str]] | None = None,
        unauthorized_hint: str = "Authentication failed. Please check your API key.",
    ):
        """
        Initialize the OpenProject client.

        Args:
            base_url: The base URL of the OpenProject instance
            api_key: API key for authentication. Give this or bearer_token.
            proxy: Optional HTTP proxy URL
            ca_bundle: Optional path to a CA bundle (PEM) trusted in addition to
                the OS trust store. Needed only where the OS store lacks the
                issuing CA, e.g. Linux containers or CI. Falls back to the
                OPENPROJECT_CA_BUNDLE env var.
            bearer_token: Returns the OAuth token of the user this client acts for
            unauthorized_hint: What the user must do after a 401

        Raises:
            ValueError: If both credentials are given, or neither.
        """
        if (api_key is None) == (bearer_token is None):
            raise ValueError("Give exactly one of api_key and bearer_token")
        self._bearer_token = bearer_token
        self._unauthorized_hint = unauthorized_hint
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.proxy = proxy
        self.ca_bundle = ca_bundle or os.getenv("OPENPROJECT_CA_BUNDLE") or None

        # The OS trust store, not the interpreter's OpenSSL bundle: a private CA
        # installed in the macOS keychain is otherwise trusted only by Python
        # builds that happen to ship a bundle containing it.
        self.ssl_context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if self.ca_bundle:
            try:
                self.ssl_context.load_verify_locations(cafile=self.ca_bundle)
            except FileNotFoundError:
                raise ValueError(
                    f"OPENPROJECT_CA_BUNDLE file not found: {self.ca_bundle}"
                ) from None

        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"OpenProject-MCP/{__version__}",
        }
        if api_key is not None:
            self.headers["Authorization"] = f"Basic {self._encode_api_key()}"

        logger.debug(
            f"OpenProject Client initialized for: {self._without_credentials(self.base_url)}"
        )
        if self.proxy:
            logger.debug(f"Using proxy: {self._without_credentials(self.proxy)}")
        if self.ca_bundle:
            logger.debug(f"Using custom CA bundle: {self.ca_bundle}")

    def _without_credentials(self, text: str) -> str:
        return without_credentials(text, self.proxy, self.base_url)

    def _encode_api_key(self) -> str:
        """Encode API key for Basic Auth"""
        credentials = f"apikey:{self.api_key}"
        return base64.b64encode(credentials.encode()).decode()

    async def _request_headers(self) -> dict[str, str]:
        """Return the headers for one request, with this client's credential."""
        if self._bearer_token is None:
            return self.headers
        return {
            **self.headers,
            "Authorization": f"Bearer {await self._bearer_token()}",
        }

    @staticmethod
    def _requested_wait(headers: Any | None) -> float | None:
        """Return the seconds of a valid ``Retry-After`` header."""
        retry_after = headers.get("Retry-After") if headers is not None else None
        return _retry_after_seconds(retry_after) if retry_after else None

    @classmethod
    def _retry_delay(cls, attempt: int, headers: Any | None) -> float:
        """Compute the backoff delay for a retry attempt (0-indexed).

        A valid ``Retry-After`` header (seconds or an HTTP date) wins over the
        exponential backoff of ``_BACKOFF_BASE * 2**attempt``.
        """
        seconds = cls._requested_wait(headers)
        if seconds is not None:
            return seconds
        backoff: float = cls._BACKOFF_BASE * (2**attempt)
        return backoff

    def _new_session(self, for_writes: bool = False) -> aiohttp.ClientSession:
        """Open a session that stores no cookies.

        With a session cookie, OpenProject could use the login of the cookie in
        place of the credential in the header.

        A server can close a kept connection at any moment. A request that meets
        this is lost, and looks like one whose answer was lost. A read can be
        repeated then, but a write cannot, so a session ``for_writes`` keeps no
        connections. It also sends each request only once.
        """
        return aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(
                ssl=self.ssl_context,
                limit=self._MAX_CONNECTIONS,
                keepalive_timeout=None if for_writes else self._MAX_IDLE_SECONDS,
                force_close=for_writes,
            ),
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[_delivery_trace()],
            middlewares=[_send_once] if for_writes else [],
        )

    async def _request(
        self, method: str, endpoint: str, data: dict | None = None
    ) -> dict:
        """
        Execute an API request.

        Args:
            method: HTTP method (GET, POST, etc.)
            endpoint: API endpoint path
            data: Optional request body data

        Returns:
            Dict: Response data from the API

        Raises:
            OpenProjectAPIError: If OpenProject refused the request
            UnconfirmedWriteError: If a write was sent and its result is not known
            OpenProjectError: If the request fails
        """
        if data:
            logger.debug(f"Request fields: {sorted(data)}")
        return await self._send(
            method,
            endpoint,
            lambda headers: {"headers": headers, "json": data},
        )

    async def _send(
        self,
        method: str,
        endpoint: str,
        build_content: Callable[[dict[str, str]], dict[str, Any]],
        limit: TimeLimit | None = None,
    ) -> dict:
        """Send a request, and send it again only if that cannot repeat a write.

        A GET, or a POST to a form (which only validates), is repeated after a
        network error, a timeout, a 429 or a 5xx. Any other request is repeated
        only after a 429 or if it was never sent. No 5xx proves that a write did
        not happen: Puma, for example, answers 503 when a shutdown interrupts a
        running request.

        aiohttp follows the redirects of a GET only, because it changes a redirected
        POST into a GET, whose answer looks like the success of the write. This
        method follows a 307 or 308 on the same origin: OpenProject answers so for
        an endpoint that moved, before it does anything.

        All attempts and waits together end at the time limit of the tool call. A
        write can use all the time that is left, but it starts only if there is
        enough time for a connection and a normal answer. A read that gets no answer
        is stopped earlier, so that there is time to send it again. The connection
        (DNS, TCP and TLS) has a shorter limit, because its time does not depend on
        the work that OpenProject does. It also ends early enough to leave a write
        its time.

        Args:
            method: HTTP method
            endpoint: API endpoint path
            build_content: Takes the headers of the client, and returns the headers and
                body arguments for one attempt
            limit: Time limit of the request in place of that of the tool call

        Raises:
            OpenProjectAPIError: If OpenProject refused the request
            UnconfirmedWriteError: If a write was sent and its result is not known
            OpenProjectError: If the request fails
        """
        url = f"{self.base_url}/api/v3{endpoint}"
        is_write = method != "GET" and not endpoint.endswith("/form")
        safe_url = self._without_credentials(url)
        logger.debug(f"API Request: {method} {safe_url}")
        limit = limit or current_time_limit()
        min_answer_seconds = self.MIN_WRITE_TIME if is_write else 0.0
        min_seconds = min_answer_seconds + self._MIN_CONNECT_TIME if is_write else 0.0
        request_headers = await self._headers_in_time(
            method, safe_url, is_write, limit, min_seconds
        )

        async with (
            self._new_session(for_writes=True)
            if is_write
            else session_of(self, self._new_session)
        ) as session:
            attempt = 0
            failure = ""
            while True:
                start = time.monotonic()
                seconds = limit.remaining()
                if seconds <= min_seconds:
                    raise self._too_late(method, safe_url, is_write, limit, failure)
                read_seconds = self._READ_SHARE * limit.seconds
                is_shortened = not is_write and read_seconds < seconds
                if is_shortened:
                    seconds = read_seconds
                delivery = _Delivery(
                    min(self._CONNECT_TIMEOUT, seconds - min_answer_seconds)
                )
                headers = None
                body = None
                request_params: dict[str, Any] = {
                    "method": method,
                    "url": url,
                    "allow_redirects": method == "GET",
                    "trace_request_ctx": delivery,
                    "timeout": aiohttp.ClientTimeout(total=seconds),
                    **build_content(request_headers),
                }
                if self.proxy:
                    request_params["proxy"] = self.proxy
                try:
                    async with (
                        delivery.connect_timer,
                        session.request(**request_params) as response,
                    ):
                        delivery.status = response.status
                        headers = response.headers
                        if method != "GET" and 300 <= response.status < 400:
                            target = _redirect_target(url, headers.get("Location", ""))
                            if (
                                response.status in (307, 308)
                                and _origin(target) == _origin(url)
                                and attempt < self._MAX_RETRIES - 1
                            ):
                                attempt += 1
                                url = target
                                safe_url = self._without_credentials(url)
                                continue
                            raise self._redirected(
                                method, target, response.status, is_write
                            )
                        body = (await response.read()).decode(errors="replace")
                        logger.debug(f"Response status: {response.status}")
                except (aiohttp.ClientError, TimeoutError) as e:
                    took = describe_seconds(time.monotonic() - start)
                    if not isinstance(e, TimeoutError):
                        failure = (
                            f"Network error accessing {safe_url}: "
                            f"{self._without_credentials(str(e))}"
                        )
                    elif not delivery.is_connecting:
                        failure = f"Timeout accessing {safe_url}: no complete answer in {took}"
                        if is_shortened:
                            failure += (
                                f", the limit for one attempt to read "
                                f"({self._READ_SHARE:.0%} of {SETTING})"
                            )
                    else:
                        took = describe_seconds(delivery.connect_seconds)
                        failure = (
                            f"Timeout accessing {safe_url}: no connection (DNS, TCP and "
                            f"TLS) in {took}. Check the network, the VPN or proxy, and "
                            f"OPENPROJECT_URL"
                        )
                else:
                    if response.status < 400:
                        return self._parse_body(method, response.status, body, is_write)
                    failure = f"API Error {response.status}: {body}"

                status = delivery.status
                is_refused = status is not None and 400 <= status < 500
                if is_write and delivery.reached_server and not is_refused:
                    if limit.remaining() <= 0:
                        failure += f"\n\n{limit.explain()}"
                    raise self._unconfirmed(method, status, failure)
                if body is not None and status is not None:
                    failure = self._format_error_message(status, body)
                    actual = _origin(delivery.redirected_to)
                    if actual and actual != _origin(url):
                        failure += (
                            f"\n\nOPENPROJECT_URL redirects to {actual}, and no "
                            f"credential is sent to another address. Correct "
                            f"OPENPROJECT_URL."
                        )
                if is_refused and status != 429 and (is_write or body is not None):
                    raise OpenProjectAPIError(failure, body or "", status)
                if is_write and not delivery.reached_server:
                    note = "\n\nThe request was not sent. This request wrote nothing."
                elif is_write:
                    note = "\n\nThis request wrote nothing."
                else:
                    note = ""

                delay = self._retry_delay(attempt, headers)
                if self._requested_wait(headers):
                    note += (
                        f"\n\n{REQUESTED_WAIT} {describe_seconds(delay)} before the "
                        f"next request."
                    )
                attempt += 1
                is_last = attempt == self._MAX_RETRIES or delay > self._MAX_RETRY_AFTER
                is_late = delay + min_seconds >= limit.remaining()
                if is_last or is_late:
                    limit.last_failure = failure
                    if not is_last or limit.remaining() <= 0:
                        note += f"\n\n{limit.explain()}"
                    logger.error(f"{method} {safe_url} failed: {failure}{note}")
                    raise OpenProjectError(f"{failure}{note}")
                logger.warning(
                    f"{method} {safe_url}: {failure}{note}; "
                    f"retry {attempt}/{self._MAX_RETRIES - 1} in {delay:.1f}s"
                )
                await wait_before_repeat(delay, OpenProjectError(f"{failure}{note}"))

    async def _headers_in_time(
        self,
        method: str,
        safe_url: str,
        is_write: bool,
        limit: TimeLimit,
        min_seconds: float,
    ) -> dict[str, str]:
        """Return the headers, or raise if the login leaves no time for the request.

        Over HTTP, the login asks the identity provider for a token.
        """
        start = time.monotonic()
        seconds = limit.remaining() - min_seconds
        if seconds <= 0:
            raise self._too_late(method, safe_url, is_write, limit, "")
        login_timer = asyncio.timeout(seconds)
        try:
            async with login_timer:
                return await self._request_headers()
        except TimeoutError:
            if not login_timer.expired():
                raise
        took = describe_seconds(time.monotonic() - start)
        limit.last_failure = f"The login for OpenProject did not finish in {took}."
        raise self._too_late(method, safe_url, is_write, limit, "")

    def _too_late(
        self,
        method: str,
        safe_url: str,
        is_write: bool,
        limit: TimeLimit,
        failure: str,
    ) -> OpenProjectError:
        """Build the error for a request that the time limit leaves no time for.

        ``failure`` is the reason why the previous attempt of this request failed.
        """
        text = f"{method} {safe_url} was not sent{' again' if failure else ''}."
        if is_write:
            min_seconds = self.MIN_WRITE_TIME + self._MIN_CONNECT_TIME
            text += (
                f" This request wrote nothing. A write starts only if at least "
                f"{min_seconds:g} s are left, because a write that is cut off has an "
                f"unknown result."
            )
        cause = "The requests before it took too long."
        if failure or limit.last_failure:
            cause = f"Earlier in this call: {failure or limit.last_failure}"
        return OpenProjectError(f"{text}\n\n{cause}\n\n{limit.explain()}")

    def _redirected(
        self,
        method: str,
        target: str,
        status: int,
        is_write: bool,
    ) -> OpenProjectError:
        """Build the error for a redirect that a request other than GET cannot follow.

        A 302 or 303 can follow a completed write; the other redirects ask for the
        same request at another address.
        """
        failure = (
            f"HTTP {status} redirect to {_origin(target) or 'an unknown address'}."
        )
        hint = (
            "Correct OPENPROJECT_URL: it must be the address that OpenProject answers "
            "on without a redirect."
        )
        if is_write and status in (302, 303):
            return self._unconfirmed(method, None, f"{failure} {hint}")
        return OpenProjectError(f"{failure} This request wrote nothing. {hint}")

    def _parse_body(
        self, method: str, status: int, body: str, is_write: bool
    ) -> dict[str, Any]:
        """Parse the body of a success response; only a 204 or DELETE may have none.

        OpenProject answers a DELETE that it finishes in the background with a
        202 and the body ``null``.
        """
        if method == "DELETE" and body.strip() in ("", "null"):
            return {}
        if status == 204 and not body:
            return {}
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and parsed:
            return parsed
        failure = (
            f"The answer (HTTP {status}) is not a JSON object with content, so it is possibly not "
            f"from OpenProject: {body[:200] or 'empty body'}"
        )
        if is_write:
            raise self._unconfirmed(method, None, failure)
        raise OpenProjectError(failure)

    @staticmethod
    def _unconfirmed(
        method: str, status: int | None, failure: str
    ) -> UnconfirmedWriteError:
        """Build the error for a write that was sent and has no usable answer."""
        if status is not None and status < 400:
            result = (
                f"The server accepted the {method} (HTTP {status}), but its answer "
                f"was lost."
            )
        else:
            result = (
                f"The result is unknown: the {method} was sent, and OpenProject "
                f"possibly completed it."
            )
        return UnconfirmedWriteError(
            f"{result} Check the current state in OpenProject before you repeat the "
            f"call.\n\nCause: {failure}"
        )

    def _format_error_message(self, status: int, response_text: str) -> str:
        """Format error message based on HTTP status code"""
        base_msg = f"API Error {status}: {response_text}"

        error_hints = {
            401: self._unauthorized_hint,
            403: "Access denied. The user lacks required permissions.",
            404: "Resource not found. Please verify the URL and resource exists.",
            407: "Proxy authentication required.",
            429: "Too many requests. The server did not process this request.",
            500: "Internal server error. Please try again later.",
            502: "Bad gateway. The server or proxy is not responding correctly.",
            503: "Service unavailable. The server might be under maintenance.",
        }

        if status in error_hints:
            base_msg += f"\n\n{error_hints[status]}"

        return base_msg

    async def test_connection(self) -> dict:
        """Test the API connection and authentication"""
        logger.info("Testing API connection...")
        return await self._request("GET", "")

    async def _get_collection(
        self,
        endpoint: str,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
        sort_by: str | None = None,
        at_time: str | None = None,
        fields: tuple[str, ...] | None = None,
    ) -> dict:
        """
        Read a range of rows of a paged collection, or all without ``page_size``.

        The server lowers ``pageSize`` to its own maximum and counts the pages in
        that size. The rows are then read in pages of the size that it reports.
        An answer without ``pageSize`` is the whole collection: OpenProject does
        not page some collections, such as the queries.
        Reading stops at ``_COLLECTION_LIMIT`` elements without ``page_size``;
        ``total`` is then higher than ``count``.

        Args:
            endpoint: Collection path without a query string
            filters: Optional JSON-encoded filter string
            offset: First row to read
            page_size: Number of rows to read; without it all rows are read
            sort_by: Optional JSON-encoded sort criteria
            at_time: Optional past time whose state is read (work packages only)
            fields: Element fields to read; without it the full elements are read

        Returns:
            Dict: One collection response that holds the elements read
        """
        query = f"filters={quote(filters)}&" if filters else ""
        if sort_by:
            query += f"sortBy={quote(sort_by)}&"
        if at_time:
            query += f"timestamps={quote(at_time)}&"
        if fields:
            selected = ",".join(f"elements/{field}" for field in fields)
            query += f"select=total,count,pageSize,offset,{selected}&"
        first_row = max(0, offset or 0)
        end_row = first_row + (page_size or _COLLECTION_LIMIT)
        size = page_size or _PAGE_SIZE
        page = _offset_to_page(first_row, size)

        elements: list[dict] = []
        while True:
            result = await self._get_filtered(
                f"{endpoint}?{query}pageSize={size}&offset={page}", filters
            )
            batch = result.get("_embedded", {}).get("elements", [])
            served_size = result.get("pageSize")
            if served_size is None:
                elements, skipped = batch, first_row
                total = result.get("total", len(batch))
                break
            if served_size < size:
                size = served_size
                elements = []
                if page != _offset_to_page(first_row, size):
                    page = _offset_to_page(first_row, size)
                    continue
            elements.extend(batch)
            skipped = first_row % size
            total = result.get("total", len(elements))
            if not batch or page * size >= min(total, end_row):
                break
            page += 1

        elements = elements[skipped : skipped + end_row - first_row]
        return {
            **result,
            "total": total,
            "count": len(elements),
            "_embedded": {"elements": elements},
        }

    async def get_projects(
        self,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """
        Retrieve all projects.

        Args:
            filters: Optional JSON-encoded filter string
            offset: Row that the page starts at
            page_size: Rows in the page; without it all pages are read

        Returns:
            Dict: API response containing projects
        """
        return await self._get_collection("/projects", filters, offset, page_size)

    async def _get_filtered(self, endpoint: str, filters: str | None) -> dict:
        """Run a filtered GET; a refusal names the filters that were sent."""
        try:
            return await self._request("GET", endpoint)
        except OpenProjectAPIError as e:
            if not filters or not e.is_invalid_query:
                raise
            raise OpenProjectAPIError(
                f"{e}\n\nFilters sent: {filters}\n"
                "Each ID must exist (see the list_* tool for its kind). "
                f"Parameters that end in _ids take {ID_LIST_SHAPE}. "
                "Dates take YYYY-MM-DD.",
                e.response_text,
                e.status,
            ) from e

    async def get(self, endpoint: str) -> dict:
        """Read an endpoint. A write needs its own method, which checks its result."""
        return await self._request("GET", endpoint)

    async def get_selected(
        self,
        endpoint: str,
        fields: tuple[str, ...],
        filters: str | None,
        offset: int | None = None,
        page_size: int | None = None,
        sort_by: str | None = None,
    ) -> dict:
        """Read only ``fields`` of each row, or full rows if the server refuses that."""
        try:
            return await self._get_collection(
                endpoint, filters, offset, page_size, sort_by, fields=fields
            )
        except OpenProjectAPIError as e:
            if e.status not in (400, 403):
                raise
            logger.info("Reading full rows, the limited query was refused: %s", e)
            return await self._get_collection(
                endpoint, filters, offset, page_size, sort_by
            )

    async def get_work_packages(
        self,
        project_id: int | None = None,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
        at_time: str | None = None,
        list_fields_only: bool = False,
        sort_by: str | None = None,
    ) -> dict:
        """
        Retrieve work packages.

        Args:
            project_id: Optional project ID to filter by
            filters: Optional JSON-encoded filter string
            offset: First row to read
            page_size: Number of rows to read; without it all rows are read
            at_time: Optional ISO timestamp in whole seconds (OpenProject drops
                fractions); filters and values are then those of that time. Without
                an Enterprise token, OpenProject refuses a time before yesterday.
            list_fields_only: The caller needs only the fields that a list prints
            sort_by: Optional JSON-encoded order of the rows; without it by ID

        Returns:
            Dict: API response containing work packages
        """
        if project_id:
            endpoint = f"/projects/{project_id}/work_packages"
        else:
            endpoint = "/work_packages"

        result = None
        if list_fields_only and page_size and at_time is None:
            result = await read_list_page(
                self, endpoint, filters, offset, page_size, sort_by
            )
        if result is None:
            result = await self._get_collection(
                endpoint, filters, offset, page_size, sort_by, at_time=at_time
            )
        return result

    async def create_work_package(self, data: dict) -> dict:
        """
        Create a new work package.

        Args:
            data: Work package data including project, subject, type, etc.

        Returns:
            Dict: Created work package data, always with its ID

        Raises:
            UnconfirmedWriteError: If the answer to the create has no ID
        """
        # Prepare initial payload for form
        form_payload: dict[str, Any] = {"_links": {}}

        # Set required links
        if "project" in data:
            form_payload["_links"]["project"] = {
                "href": f"/api/v3/projects/{data['project']}"
            }
        if "type" in data:
            form_payload["_links"]["type"] = {"href": f"/api/v3/types/{data['type']}"}

        # Set subject if provided
        if "subject" in data:
            form_payload["subject"] = data["subject"]

        # Get form with initial payload
        form = await self._request("POST", "/work_packages/form", form_payload)

        schema = form.get("_embedded", {}).get("schema", {})
        payload = form_payload

        # Add optional fields
        if "description" in data:
            payload["description"] = {"raw": data["description"]}
        if "status_id" in data:
            payload["_links"]["status"] = {
                "href": f"/api/v3/statuses/{data['status_id']}"
            }
        if "priority_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["priority"] = {
                "href": f"/api/v3/priorities/{data['priority_id']}"
            }
        if "assignee_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["assignee"] = _link_to("users", data["assignee_id"])
        if "version_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["version"] = _link_to("versions", data["version_id"])
        if "parent_id" in data:
            payload["_links"]["parent"] = _link_to("work_packages", data["parent_id"])

        # Add date fields (ISO 8601 format: YYYY-MM-DD)
        if "startDate" in data:
            payload["startDate"] = data["startDate"]
        if "dueDate" in data:
            payload["dueDate"] = data["dueDate"]
        if "date" in data:
            payload["date"] = data["date"]

        payload.update(_prepare_custom_fields(data.get("custom_fields"), schema))
        _require_allowed_links(payload["_links"], schema)
        if (
            "date" in schema
            and {"startDate", "dueDate"} <= payload.keys()
            and payload["startDate"] != payload["dueDate"]
        ):
            raise ValueError(
                "Nothing was written. A milestone has one date: startDate and dueDate "
                "must be equal."
            )

        result = await self._request("POST", "/work_packages", payload)
        if result.get("id") is None:
            raise self._unconfirmed(
                "POST", None, "The answer has no ID for the new work package."
            )
        _verify_stored(result, payload, "Work package", "created", schema)
        return result

    async def get_types(self, project_id: int | None = None) -> dict:
        """
        Retrieve available work package types.

        Args:
            project_id: Optional project ID to filter types by

        Returns:
            Dict: API response containing types
        """
        if project_id:
            endpoint = f"/projects/{project_id}/types"
        else:
            endpoint = "/types"

        result = await self._request("GET", endpoint)

        # Ensure proper response structure
        if "_embedded" not in result:
            result["_embedded"] = {"elements": []}
        elif "elements" not in result.get("_embedded", {}):
            result["_embedded"]["elements"] = []

        return result

    async def get_users(
        self,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """
        Retrieve users.

        Args:
            filters: Optional JSON-encoded filter string
            offset: Row that the page starts at
            page_size: Rows in the page; without it all pages are read

        Returns:
            Dict: API response containing users
        """
        return await self._get_collection("/users", filters, offset, page_size)

    async def get_user(self, user_id: int) -> dict:
        """
        Retrieve a specific user by ID.

        Args:
            user_id: The user ID

        Returns:
            Dict: User data
        """
        return await self._request("GET", f"/users/{user_id}")

    async def get_memberships(
        self,
        project_id: int | None = None,
        user_id: int | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """
        Retrieve memberships.

        Args:
            project_id: Optional project ID to filter memberships by project
            user_id: Optional user ID to filter memberships by user
            offset: Row that the page starts at
            page_size: Rows in the page; without it all pages are read

        Returns:
            Dict: API response containing memberships
        """
        filters = []
        if project_id:
            filters.append({"project": {"operator": "=", "values": [project_id]}})
        if user_id:
            filters.append({"principal": {"operator": "=", "values": [str(user_id)]}})

        return await self._get_collection(
            "/memberships", json.dumps(filters) if filters else None, offset, page_size
        )

    async def get_statuses(self) -> dict:
        """
        Retrieve available work package statuses.

        Returns:
            Dict: API response containing statuses
        """
        result = await self._request("GET", "/statuses")

        # Ensure proper response structure
        if "_embedded" not in result:
            result["_embedded"] = {"elements": []}
        elif "elements" not in result.get("_embedded", {}):
            result["_embedded"]["elements"] = []

        return result

    async def get_priorities(self) -> dict:
        """
        Retrieve available work package priorities.

        Returns:
            Dict: API response containing priorities
        """
        result = await self._request("GET", "/priorities")

        # Ensure proper response structure
        if "_embedded" not in result:
            result["_embedded"] = {"elements": []}
        elif "elements" not in result.get("_embedded", {}):
            result["_embedded"]["elements"] = []

        return result

    async def get_work_package(self, work_package_id: int) -> dict:
        """
        Retrieve a specific work package by ID.

        Args:
            work_package_id: The work package ID

        Returns:
            Dict: Work package data
        """
        return await self._request("GET", f"/work_packages/{work_package_id}")

    async def require_relation_targets(self, work_package_ids: list[int]) -> None:
        """
        Raise if the user cannot create a relation to one of the work packages.

        OpenProject links ``addRelation`` only for a user with the right to manage
        the relations of that work package, and needs this right on both ends.

        OpenProject refuses a filter that holds an unknown ID and does not say
        which one, so only then each ID is read on its own.

        Args:
            work_package_ids: The IDs to look up, at most one result page

        Raises:
            ValueError: Names the IDs that were not found or lack the right
        """
        filters = quote(json.dumps(id_filter("id", "relations", work_package_ids)))
        try:
            result = await self._request(
                "GET",
                f"/work_packages?filters={filters}&pageSize={len(work_package_ids)}",
            )
            found = {wp["id"]: wp["_links"] for wp in result["_embedded"]["elements"]}
            missing = [i for i in work_package_ids if i not in found]
            locked = [i for i, links in found.items() if "addRelation" not in links]
        except OpenProjectAPIError as refusal:
            if refusal.status != 400:
                raise
            locked = []
            missing = [
                i for i in work_package_ids if not await self._has_work_package(i)
            ]
            if not missing:
                raise
        if missing:
            raise ValueError(
                f"Nothing was written. These work packages do not exist, or you "
                f"cannot see them: {', '.join(f'#{i}' for i in missing)}."
            )
        if locked:
            raise ValueError(
                f"Nothing was written. You have no right to manage the relations of: "
                f"{', '.join(f'#{i}' for i in locked)}."
            )

    async def _has_work_package(self, work_package_id: int) -> bool:
        try:
            await self.get_work_package(work_package_id)
        except OpenProjectAPIError as refusal:
            if refusal.status != 404:
                raise
            return False
        return True

    async def get_allowed_status_transitions(
        self, work_package_id: int, lock_version: int | None = None
    ) -> list[dict[str, Any]]:
        """Return the statuses this work package may legally transition to NOW.

        OpenProject enforces a configurable workflow: from a given status, only
        certain target statuses are valid for the work package's type and the
        acting user's role. The authoritative allowed set comes from the work
        package's update form — we ask OpenProject rather than reimplement the
        workflow rules.

        Args:
            work_package_id: The work package ID.
            lock_version: Current lockVersion. Fetched if not supplied. The
                /form endpoint is optimistic-locked and 409s without it.

        Returns:
            List of ``{"id": int, "name": str}`` allowed target statuses
            (includes the current status, which OpenProject lists as allowed).
        """
        if lock_version is None:
            current = await self.get_work_package(work_package_id)
            lock_version = current.get("lockVersion", 0)

        form = await self._request(
            "POST",
            f"/work_packages/{work_package_id}/form",
            {"lockVersion": lock_version},
        )
        status_schema = form.get("_embedded", {}).get("schema", {}).get("status", {})
        allowed = status_schema.get("_embedded", {}).get("allowedValues", [])
        return [
            {"id": v.get("id"), "name": v.get("name")}
            for v in allowed
            if v.get("id") is not None
        ]

    async def _describe_refused_transition(
        self,
        work_package_id: int,
        target_status_id: int,
        allowed: list[dict[str, Any]],
    ) -> str:
        """Explain why OpenProject does not offer a status for a work package.

        OpenProject withholds every closed status from a work package while an
        open one blocks it, and its form does not say so. Name the blockers in
        that case; otherwise report the workflow's allowed transitions.
        """
        options = ", ".join(f"{s['name']} (id {s['id']})" for s in allowed)
        refusal = (
            f"Status transition to id {target_status_id} is not allowed "
            f"from the current status by the workflow. "
            f"Allowed transitions: {options or 'none'}."
        )
        try:
            statuses = (await self.get_statuses())["_embedded"]["elements"]
            target: dict[str, Any] = next(
                (s for s in statuses if s["id"] == target_status_id), {}
            )
            if not target.get("isClosed"):
                return refusal
            result = await self.get_selected(
                "/work_packages",
                ("id", "subject"),
                json.dumps(
                    [
                        {"blocks": {"operator": "=", "values": [str(work_package_id)]}},
                        {"status": {"operator": "o", "values": []}},
                    ]
                ),
            )
        except Exception as e:
            logger.warning(
                "could not look up blockers of WP %s: %s", work_package_id, e
            )
            return refusal

        blockers = result["_embedded"]["elements"]
        if not blockers:
            return (
                f"{refusal} OpenProject also withholds closed statuses while an open "
                f"work package that you cannot see blocks this one."
            )
        names = ", ".join(f"#{wp['id']} ({wp.get('subject')})" for wp in blockers)
        unlisted = result.get("total", len(blockers)) - len(blockers)
        if unlisted > 0:
            names += f" and {unlisted} more"
        return (
            f"Work package #{work_package_id} cannot move to {target['name']} "
            f"(id {target_status_id}): it is blocked by open work package(s) {names}. "
            f"Close each blocker or remove its 'blocks' relation first. To close it "
            f"regardless, set validate_status_transition=false."
        )

    async def update_work_package(self, work_package_id: int, data: dict) -> dict:
        """
        Update an existing work package.

        Args:
            work_package_id: The work package ID
            data: Update data including fields to modify

        Returns:
            Dict: Updated work package data
        """
        # First get current work package to get lock version
        current_wp = await self.get_work_package(work_package_id)
        lock_version = current_wp.get("lockVersion", 0)

        # Workflow-aware status transition guard: if the caller is changing the
        # status, confirm the target is a legal transition from the current
        # status (OpenProject enforces a per-type/role workflow). A blind
        # status_id poke to a disallowed value otherwise fails with an opaque
        # 422; here we fail early with the list of valid options. Skip the check
        # when validate_status_transition is False (e.g. trusted bulk loads).
        if data.get("status_id") is not None and data.get(
            "validate_status_transition", True
        ):
            current_status_href = (
                current_wp.get("_links", {}).get("status", {}).get("href", "")
            )
            current_status_id = (
                int(current_status_href.rstrip("/").split("/")[-1])
                if current_status_href
                else None
            )
            target_status_id = int(data["status_id"])
            if target_status_id != current_status_id:
                allowed = await self.get_allowed_status_transitions(
                    work_package_id, lock_version
                )
                allowed_ids = {s["id"] for s in allowed}
                if target_status_id not in allowed_ids:
                    raise OpenProjectError(
                        await self._describe_refused_transition(
                            work_package_id, target_status_id, allowed
                        )
                    )

        # Prepare payload with lock version
        payload = {"lockVersion": lock_version}

        # Add fields to update
        if "subject" in data:
            payload["subject"] = data["subject"]
        if "description" in data:
            payload["description"] = {"raw": data["description"]}
        if "type_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["type"] = {"href": f"/api/v3/types/{data['type_id']}"}
        if "status_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["status"] = {
                "href": f"/api/v3/statuses/{data['status_id']}"
            }
        if "priority_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["priority"] = {
                "href": f"/api/v3/priorities/{data['priority_id']}"
            }
        if "assignee_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["assignee"] = _link_to("users", data["assignee_id"])
        if "version_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["version"] = _link_to("versions", data["version_id"])
        if "percentage_done" in data:
            payload["percentageDone"] = data["percentage_done"]
        if "parent_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["parent"] = _link_to("work_packages", data["parent_id"])

        # Add date fields (ISO 8601 format: YYYY-MM-DD)
        if "startDate" in data:
            payload["startDate"] = data["startDate"]
        if "dueDate" in data:
            payload["dueDate"] = data["dueDate"]
        if "date" in data:
            payload["date"] = data["date"]

        schema: dict = {}
        if data.get("custom_fields"):
            form_payload: dict[str, Any] = {"lockVersion": lock_version}
            if "type_id" in data:
                form_payload["_links"] = {"type": payload["_links"]["type"]}
            form = await self._request(
                "POST", f"/work_packages/{work_package_id}/form", form_payload
            )
            schema = form.get("_embedded", {}).get("schema", {})
            payload.update(_prepare_custom_fields(data["custom_fields"], schema))

        result = await self._request(
            "PATCH", f"/work_packages/{work_package_id}", payload
        )
        _verify_stored(result, payload, "Work package", "updated", schema)
        return result

    async def delete_work_package(self, work_package_id: int) -> bool:
        """
        Delete a work package.

        Args:
            work_package_id: The work package ID

        Returns:
            bool: True if successful
        """
        await self._request("DELETE", f"/work_packages/{work_package_id}")
        return True

    async def add_work_package_comment(
        self, work_package_id: int, comment: str, internal: bool = False
    ) -> dict:
        """
        Add a comment/activity to a work package.

        Args:
            work_package_id: The work package ID
            comment: Comment text (supports markdown)
            internal: Whether the comment is internal (visible only to team members)

        Returns:
            Dict: API response containing the created activity
        """
        payload: dict[str, Any] = {"comment": {"format": "markdown", "raw": comment}}

        if internal:
            payload["internal"] = internal

        result = await self._request(
            "POST", f"/work_packages/{work_package_id}/activities", payload
        )
        _verify_stored(result, payload, "Comment", "created")
        return result

    async def get_work_package_activities(self, work_package_id: int) -> dict:
        """
        Retrieve activities (comments, changes) for a work package.

        Args:
            work_package_id: The work package ID

        Returns:
            Dict: API response containing activities
        """
        result = await self._request(
            "GET", f"/work_packages/{work_package_id}/activities"
        )

        # Ensure proper response structure
        if "_embedded" not in result:
            result["_embedded"] = {"elements": []}
        elif "elements" not in result.get("_embedded", {}):
            result["_embedded"]["elements"] = []

        return result

    async def get_time_entries(
        self,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """
        Retrieve time entries.

        Args:
            filters: Optional JSON-encoded filter string
            offset: Row that the page starts at
            page_size: Rows in the page; without it all pages are read

        Returns:
            Dict: API response containing time entries
        """
        return await self._get_collection("/time_entries", filters, offset, page_size)

    async def create_time_entry(self, data: dict) -> dict:
        """
        Create a new time entry.

        Args:
            data: Time entry data including work package, hours, etc.

        Returns:
            Dict: Created time entry data
        """
        # Prepare payload
        payload: dict[str, Any] = {}

        # Set required fields
        if "work_package_id" in data:
            payload["_links"] = {
                "workPackage": {
                    "href": f"/api/v3/work_packages/{data['work_package_id']}"
                }
            }
        if "hours" in data:
            payload["hours"] = f"PT{data['hours']}H"
        if "spent_on" in data:
            payload["spentOn"] = data["spent_on"]
        if "comment" in data:
            payload["comment"] = {"raw": data["comment"]}
        if "activity_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["activity"] = {
                "href": f"/api/v3/time_entries/activities/{data['activity_id']}"
            }

        result = await self._request("POST", "/time_entries", payload)
        _verify_stored(result, payload, "Time entry", "created")
        return result

    async def update_time_entry(self, time_entry_id: int, data: dict) -> dict:
        """
        Update an existing time entry.

        Args:
            time_entry_id: The time entry ID
            data: Update data including fields to modify

        Returns:
            Dict: Updated time entry data
        """
        payload: dict[str, Any] = {}
        if "hours" in data:
            payload["hours"] = f"PT{data['hours']}H"
        if "spent_on" in data:
            payload["spentOn"] = data["spent_on"]
        if "comment" in data:
            payload["comment"] = {"raw": data["comment"]}
        if "activity_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["activity"] = {
                "href": f"/api/v3/time_entries/activities/{data['activity_id']}"
            }

        result = await self._request("PATCH", f"/time_entries/{time_entry_id}", payload)
        _verify_stored(result, payload, "Time entry", "updated")
        return result

    async def delete_time_entry(self, time_entry_id: int) -> bool:
        """
        Delete a time entry.

        Args:
            time_entry_id: The time entry ID

        Returns:
            bool: True if successful
        """
        await self._request("DELETE", f"/time_entries/{time_entry_id}")
        return True

    async def get_time_entry_activities(
        self, work_package_id: int | None = None
    ) -> dict:
        """Retrieve available time entry activities via the form schema.

        There is no dedicated collection endpoint (GET /time_entries/activities
        does not exist in v3). Activities are discovered via the create-form's
        allowedValues, which requires a work package context to be populated.
        If no work_package_id is provided, the first work package found is used.
        """
        payload: dict = {}
        wp_id = work_package_id
        if wp_id is None:
            # allowedValues is empty without a WP context — fetch any WP
            wps = await self._request("GET", "/work_packages?pageSize=1")
            elements = wps.get("_embedded", {}).get("elements", [])
            if elements:
                wp_id = elements[0].get("id")
        if wp_id is not None:
            payload["_links"] = {
                "workPackage": {"href": f"/api/v3/work_packages/{wp_id}"}
            }
        form = await self._request("POST", "/time_entries/form", payload)
        raw_allowed = (
            form.get("_embedded", {})
            .get("schema", {})
            .get("activity", {})
            .get("_embedded", {})
            .get("allowedValues", [])
        )
        # allowedValues may be link objects {href, title} rather than {id, name}.
        # Normalize to {id, name} so downstream formatting is consistent.
        elements = []
        for item in raw_allowed:
            if "id" in item:
                elements.append(item)
            else:
                href = item.get("href", "")
                item_id = href.rstrip("/").split("/")[-1] if href else None
                name = item.get("title") or item.get("name", "Unknown")
                elements.append({"id": item_id, "name": name, **item})
        result: dict = {"_embedded": {"elements": elements}}

        return result

    async def get_versions(self, project_id: int | None = None) -> dict:
        """
        Retrieve project versions.

        Args:
            project_id: Optional project ID to filter versions by project

        Returns:
            Dict: API response containing versions
        """
        if project_id:
            endpoint = f"/projects/{project_id}/versions"
        else:
            endpoint = "/versions"

        result = await self._request("GET", endpoint)

        # Ensure proper response structure
        if "_embedded" not in result:
            result["_embedded"] = {"elements": []}
        elif "elements" not in result.get("_embedded", {}):
            result["_embedded"]["elements"] = []

        return result

    async def create_version(self, project_id: int, data: dict) -> dict:
        """
        Create a new project version.

        Args:
            project_id: The project ID
            data: Version data including name, description, etc.

        Returns:
            Dict: Created version data
        """
        # Prepare payload
        payload = {
            "_links": {"definingProject": {"href": f"/api/v3/projects/{project_id}"}}
        }

        # Set required fields
        if "name" in data:
            payload["name"] = data["name"]
        if "description" in data:
            payload["description"] = {"raw": data["description"]}
        if "start_date" in data:
            payload["startDate"] = data["start_date"]
        if "due_date" in data:
            payload["endDate"] = data["due_date"]
        if "status" in data:
            payload["status"] = data["status"]

        result = await self._request("POST", "/versions", payload)
        _verify_stored(result, payload, "Version", "created")
        return result

    async def check_permissions(self) -> dict:
        """
        Check user permissions and capabilities.

        Returns:
            Dict: User information including permissions

        Raises:
            OpenProjectError: If the request fails
        """
        return await self._request("GET", "/users/me")

    async def create_project(self, data: dict) -> dict:
        """
        Create a new project.

        Args:
            data: Project data including name, identifier, description, etc.

        Returns:
            Dict: Created project data
        """
        # Prepare payload
        payload: dict[str, Any] = {}

        # Set required fields
        if "name" in data:
            payload["name"] = _collapse_spaces(data["name"])
        if "identifier" in data:
            payload["identifier"] = _remove_invisible(data["identifier"])
        if "description" in data:
            payload["description"] = {"raw": data["description"]}
        if "public" in data:
            payload["public"] = data["public"]
        if "status_explanation" in data:
            payload["statusExplanation"] = {"raw": data["status_explanation"]}
        if "status" in data:
            payload["_links"] = {"status": _link_to("project_statuses", data["status"])}
        if "parent_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["parent"] = _link_to("projects", data["parent_id"])

        result = await self._request("POST", "/projects", payload)
        _verify_stored(result, payload, "Project", "created")
        return result

    async def update_project(self, project_id: int, data: dict) -> dict:
        """
        Update an existing project.

        Args:
            project_id: The project ID
            data: Update data including fields to modify

        Returns:
            Dict: Updated project data
        """
        # First get current project to get lock version if needed
        try:
            current_project = await self.get_project(project_id)
            lock_version = current_project.get("lockVersion", 0)
        except Exception:
            lock_version = 0

        # Prepare payload with lock version
        payload: dict[str, Any] = {"lockVersion": lock_version}

        # Add fields to update
        if "name" in data:
            payload["name"] = _collapse_spaces(data["name"])
        if "identifier" in data:
            payload["identifier"] = _remove_invisible(data["identifier"])
        if "description" in data:
            payload["description"] = {"raw": data["description"]}
        if "public" in data:
            payload["public"] = data["public"]
        if "status_explanation" in data:
            payload["statusExplanation"] = {"raw": data["status_explanation"]}
        if "status" in data:
            payload["_links"] = {"status": _link_to("project_statuses", data["status"])}
        if "parent_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["parent"] = _link_to("projects", data["parent_id"])

        result = await self._request("PATCH", f"/projects/{project_id}", payload)
        _verify_stored(result, payload, "Project", "updated")
        return result

    async def delete_project(self, project_id: int) -> bool:
        """
        Delete a project.

        Args:
            project_id: The project ID

        Returns:
            bool: True if successful
        """
        await self._request("DELETE", f"/projects/{project_id}")
        return True

    async def get_project(self, project_id: int) -> dict:
        """
        Retrieve a specific project by ID.

        Args:
            project_id: The project ID

        Returns:
            Dict: Project data
        """
        return await self._request("GET", f"/projects/{project_id}")

    async def get_subprojects(self, parent_id: int) -> dict:
        """
        Retrieve direct subprojects of a parent project.

        Args:
            parent_id: The parent project ID

        Returns:
            Dict: API response containing direct child projects
        """
        # Use parent_id filter for direct children only
        filters = json.dumps(
            [{"parent_id": {"operator": "=", "values": [str(parent_id)]}}]
        )
        return await self.get_projects(filters)

    async def get_roles(self) -> dict:
        """
        Retrieve available roles.

        Returns:
            Dict: API response containing roles
        """
        result = await self._request("GET", "/roles")

        # Ensure proper response structure
        if "_embedded" not in result:
            result["_embedded"] = {"elements": []}
        elif "elements" not in result.get("_embedded", {}):
            result["_embedded"]["elements"] = []

        return result

    async def get_role(self, role_id: int) -> dict:
        """
        Retrieve a specific role by ID.

        Args:
            role_id: The role ID

        Returns:
            Dict: Role data
        """
        return await self._request("GET", f"/roles/{role_id}")

    async def create_membership(self, data: dict) -> dict:
        """
        Create a new membership.

        Args:
            data: Membership data including project, user/group, and roles

        Returns:
            Dict: Created membership data
        """
        # Prepare payload
        payload: dict[str, Any] = {"_links": {}}

        # Set required fields
        if "project_id" in data:
            payload["_links"]["project"] = {
                "href": f"/api/v3/projects/{data['project_id']}"
            }
        if "user_id" in data:
            payload["_links"]["principal"] = {
                "href": f"/api/v3/users/{data['user_id']}"
            }
        elif "group_id" in data:
            payload["_links"]["principal"] = {
                "href": f"/api/v3/groups/{data['group_id']}"
            }
        if "role_ids" in data:
            payload["_links"]["roles"] = [
                {"href": f"/api/v3/roles/{role_id}"} for role_id in data["role_ids"]
            ]
        elif "role_id" in data:
            payload["_links"]["roles"] = [{"href": f"/api/v3/roles/{data['role_id']}"}]
        if "notification_message" in data:
            payload["_meta"] = {
                "notificationMessage": {"raw": data["notification_message"]}
            }

        result = await self._request("POST", "/memberships", payload)
        _verify_stored(result, payload, "Membership", "created")
        return result

    async def update_membership(self, membership_id: int, data: dict) -> dict:
        """
        Update an existing membership.

        Args:
            membership_id: The membership ID
            data: Update data including fields to modify

        Returns:
            Dict: Updated membership data
        """
        payload: dict[str, Any] = {}
        if "role_ids" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["roles"] = [
                {"href": f"/api/v3/roles/{role_id}"} for role_id in data["role_ids"]
            ]
        elif "role_id" in data:
            if "_links" not in payload:
                payload["_links"] = {}
            payload["_links"]["roles"] = [{"href": f"/api/v3/roles/{data['role_id']}"}]
        if "notification_message" in data:
            payload["_meta"] = {
                "notificationMessage": {"raw": data["notification_message"]}
            }

        result = await self._request("PATCH", f"/memberships/{membership_id}", payload)
        _verify_stored(result, payload, "Membership", "updated")
        return result

    async def delete_membership(self, membership_id: int) -> bool:
        """
        Delete a membership.

        Args:
            membership_id: The membership ID

        Returns:
            bool: True if successful
        """
        await self._request("DELETE", f"/memberships/{membership_id}")
        return True

    async def get_membership(self, membership_id: int) -> dict:
        """
        Retrieve a specific membership by ID.

        Args:
            membership_id: The membership ID

        Returns:
            Dict: Membership data
        """
        return await self._request("GET", f"/memberships/{membership_id}")

    async def list_work_package_children(
        self,
        parent_id: int,
        include_descendants: bool = False,
        offset: int | None = None,
        page_size: int | None = None,
        list_fields_only: bool = False,
    ) -> dict:
        """
        List all child work packages of a parent.

        Args:
            parent_id: The parent work package ID
            include_descendants: If True, includes grandchildren and below
            offset: Optional starting index for pagination
            page_size: Optional number of results per page
            list_fields_only: The caller needs only the fields that a list prints

        Returns:
            Dict: API response containing child work packages
        """
        if include_descendants:
            # Use descendants filter to get all levels
            filters = json.dumps(
                [{"descendantsOf": {"operator": "=", "values": [str(parent_id)]}}]
            )
        else:
            # Use parent filter to get direct children only
            filters = json.dumps(
                [{"parent": {"operator": "=", "values": [str(parent_id)]}}]
            )

        return await self.get_work_packages(
            filters=filters,
            offset=offset,
            page_size=page_size,
            list_fields_only=list_fields_only,
        )

    async def create_work_package_relation(self, data: dict) -> dict:
        """
        Create a relationship between work packages.

        Args:
            data: Relation data including from_id, to_id, type, lag, description

        Returns:
            Dict: Created relation data
        """
        from_id = data.get("from_id")
        if not from_id:
            raise ValueError("from_id is required")
        if "lag" in data:
            _require_lag_support(data.get("type"))

        # Prepare payload according to OpenProject API v3 spec
        payload: dict[str, Any] = {"_links": {}}

        # Set required fields
        if "to_id" in data:
            payload["_links"]["to"] = {"href": f"/api/v3/work_packages/{data['to_id']}"}
        if "type" in data:
            payload["type"] = data["type"]
        if "lag" in data:
            payload["lag"] = data["lag"]
        if "description" in data:
            payload["description"] = data["description"]

        # POST to /api/v3/work_packages/{id}/relations
        result = await self._request(
            "POST", f"/work_packages/{from_id}/relations", payload
        )
        if result.get("id") is None:
            raise self._unconfirmed(
                "POST", None, "The answer has no ID for the new relation."
            )
        _verify_stored(
            _relation_seen_from(from_id, result), payload, "Relation", "created"
        )
        return result

    async def list_work_package_relations(self, filters: str | None = None) -> dict:
        """
        List work package relations.

        Args:
            filters: Optional JSON-encoded filter string

        Returns:
            Dict: API response containing relations
        """
        return await self._get_collection("/relations", filters)

    async def update_work_package_relation(self, relation_id: int, data: dict) -> dict:
        """
        Update an existing work package relation.

        Args:
            relation_id: The relation ID
            data: Update data including fields to modify

        Returns:
            Dict: Updated relation data
        """
        current_relation = await self.get_work_package_relation(relation_id)
        if "lag" in data:
            _require_lag_support(current_relation.get("type"))

        # Prepare payload with lock version
        payload = {"lockVersion": current_relation.get("lockVersion", 0)}

        # Add fields to update
        if "lag" in data:
            payload["lag"] = data["lag"]
        if "description" in data:
            payload["description"] = data["description"]

        result = await self._request("PATCH", f"/relations/{relation_id}", payload)
        _verify_stored(result, payload, "Relation", "updated")
        return result

    async def delete_work_package_relation(self, relation_id: int) -> bool:
        """
        Delete a work package relation.

        Args:
            relation_id: The relation ID

        Returns:
            bool: True if successful
        """
        await self._request("DELETE", f"/relations/{relation_id}")
        return True

    async def get_work_package_relation(self, relation_id: int) -> dict:
        """
        Retrieve a specific work package relation by ID.

        Args:
            relation_id: The relation ID

        Returns:
            Dict: Relation data
        """
        return await self._request("GET", f"/relations/{relation_id}")

    # ============================================================
    # News API Methods
    # ============================================================

    async def get_news(
        self,
        filters: str | None = None,
        sort_by: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """
        Retrieve news entries with filtering and pagination.

        Args:
            filters: Optional JSON-encoded filter string (e.g., project_id filter)
            sort_by: Optional JSON-encoded sort criteria (e.g., [["created_at", "asc"]])
            offset: First row to read
            page_size: Number of rows to read; without it all rows are read

        Returns:
            Dict: API response containing news entries
        """
        return await self._get_collection("/news", filters, offset, page_size, sort_by)

    async def get_news_item(self, news_id: int) -> dict:
        """
        Retrieve a specific news entry by ID.

        Args:
            news_id: The news ID

        Returns:
            Dict: News entry data
        """
        return await self._request("GET", f"/news/{news_id}")

    async def create_news(self, data: dict) -> dict:
        """
        Create a new news entry.

        Args:
            data: News data including:
                - project (int): Project ID (required)
                - title (str): News headline (required)
                - summary (str): Short summary (required)
                - description (str): Main body content, supports markdown (required)

        Returns:
            Dict: Created news entry data
        """
        # Prepare payload
        payload = {}

        # Set required fields
        if "title" in data:
            payload["title"] = data["title"]
        if "summary" in data:
            payload["summary"] = data["summary"]
        if "description" in data:
            payload["description"] = {"raw": _empty_if_blank(data["description"])}

        # Set project link (required)
        if "project" in data:
            payload["_links"] = {
                "project": {"href": f"/api/v3/projects/{data['project']}"}
            }

        result = await self._request("POST", "/news", payload)
        _verify_stored(result, payload, "News entry", "created")
        return result

    async def update_news(self, news_id: int, data: dict) -> dict:
        """
        Update an existing news entry.

        Args:
            news_id: The news ID
            data: Update data including fields to modify:
                - title (str): New headline (optional)
                - summary (str): New summary (optional)
                - description (str): New content, supports markdown (optional)

        Returns:
            Dict: Updated news entry data
        """
        payload: dict[str, Any] = {}
        if "title" in data:
            payload["title"] = data["title"]
        if "summary" in data:
            payload["summary"] = data["summary"]
        if "description" in data:
            payload["description"] = {"raw": _empty_if_blank(data["description"])}

        result = await self._request("PATCH", f"/news/{news_id}", payload)
        _verify_stored(result, payload, "News entry", "updated")
        return result

    async def delete_news(self, news_id: int) -> bool:
        """
        Delete a news entry.

        Args:
            news_id: The news ID

        Returns:
            bool: True if successful
        """
        await self._request("DELETE", f"/news/{news_id}")
        return True

    async def get_wiki_page_by_id(self, wiki_page_id: int) -> dict:
        """Get a wiki page by integer ID.

        The OpenProject v3 API wiki support is currently a stub: only this
        single GET endpoint is available.  List, create, update, and delete
        operations are not exposed via the API.
        """
        return await self._request("GET", f"/wiki_pages/{wiki_page_id}")

    async def get_groups(
        self, offset: int | None = None, page_size: int | None = None
    ) -> dict:
        """List all groups in the OpenProject instance."""
        return await self._get_collection("/groups", None, offset, page_size)

    async def get_group(self, group_id: int) -> dict:
        """Get a specific group by ID."""
        return await self._request("GET", f"/groups/{group_id}")

    async def get_notifications(
        self,
        filters: str | None = None,
        page_size: int = 20,
    ) -> dict:
        """List notifications for the current API user."""
        return await self._get_collection(
            "/notifications", filters, page_size=page_size
        )

    async def mark_notification_read(self, notification_id: int) -> bool:
        """Mark a single notification as read."""
        await self._request("POST", f"/notifications/{notification_id}/read_ian")
        return True

    async def mark_all_notifications_read(self) -> bool:
        """Mark all notifications as read for the current user."""
        await self._request("POST", "/notifications/read_ian")
        return True

    async def _upload_request(
        self,
        endpoint: str,
        file_bytes: bytes,
        filename: str,
        content_type: str,
    ) -> dict:
        """Upload a file via multipart form-data POST.

        OpenProject v3 attachment upload requires a two-part multipart body:
          - 'metadata': JSON part with {"fileName": "...", "contentType": "..."}
          - 'file': binary part with the actual file bytes

        An upload has at least 60 s, also if less is left of the tool call.
        """

        def build_content(headers: dict[str, str]) -> dict[str, Any]:
            form = aiohttp.FormData()
            form.add_field(
                "metadata",
                json.dumps({"fileName": filename, "contentType": content_type}),
                content_type="application/json",
            )
            form.add_field(
                "file", file_bytes, filename=filename, content_type=content_type
            )
            headers = {
                name: value
                for name, value in headers.items()
                if name.lower() != "content-type"
            }
            return {"headers": headers, "data": form}

        limit = current_time_limit()
        if limit.remaining() < self._UPLOAD_SECONDS:
            limit = TimeLimit(self._UPLOAD_SECONDS, "one upload")
        return await self._send("POST", endpoint, build_content, limit)

    _ATTACHMENT_CONTAINERS: ClassVar[frozenset[str]] = frozenset(
        {"work_packages", "wiki_pages"}
    )

    async def upload_attachment(
        self,
        container_type: str,
        container_id: int,
        file_bytes: bytes,
        filename: str,
        content_type: str = "application/octet-stream",
    ) -> dict:
        """Upload a file attachment to a work package or wiki page.

        Args:
            container_type: 'work_packages' or 'wiki_pages'
            container_id: ID of the container resource
            file_bytes: Raw file bytes
            filename: Original filename (used for Content-Disposition)
            content_type: MIME type (default: application/octet-stream)
        """
        if container_type not in self._ATTACHMENT_CONTAINERS:
            raise ValueError(
                f"container_type must be one of {self._ATTACHMENT_CONTAINERS}, got '{container_type}'"
            )
        endpoint = f"/{container_type}/{container_id}/attachments"
        result = await self._upload_request(
            endpoint, file_bytes, filename, content_type
        )
        _verify_stored(result, {"fileSize": len(file_bytes)}, "Attachment", "uploaded")
        return result

    async def get_attachment(self, attachment_id: int) -> dict:
        """Get metadata for an attachment by ID."""
        return await self._request("GET", f"/attachments/{attachment_id}")

    async def delete_attachment(self, attachment_id: int) -> bool:
        """Delete an attachment by ID."""
        await self._request("DELETE", f"/attachments/{attachment_id}")
        return True

    async def list_attachments(self, container_type: str, container_id: int) -> dict:
        """List attachments for a work package or wiki page."""
        return await self._request(
            "GET", f"/{container_type}/{container_id}/attachments"
        )

    async def get_watchers(self, work_package_id: int) -> dict:
        """List users watching a work package."""
        return await self._request("GET", f"/work_packages/{work_package_id}/watchers")

    async def get_available_watchers(
        self,
        work_package_id: int,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """List users eligible to watch a work package (project members)."""
        return await self._get_collection(
            f"/work_packages/{work_package_id}/available_watchers",
            None,
            offset,
            page_size,
        )

    async def add_watcher(self, work_package_id: int, user_id: int) -> bool:
        """Add a user as a watcher on a work package."""
        await self._request(
            "POST",
            f"/work_packages/{work_package_id}/watchers",
            {"_links": {"user": {"href": f"/api/v3/users/{user_id}"}}},
        )
        return True

    async def remove_watcher(self, work_package_id: int, user_id: int) -> bool:
        """Remove a user from the watcher list of a work package."""
        await self._request(
            "DELETE", f"/work_packages/{work_package_id}/watchers/{user_id}"
        )
        return True

    async def get_activity(self, activity_id: int) -> dict:
        """Get a single work package activity (comment or change) by ID."""
        return await self._request("GET", f"/activities/{activity_id}")

    async def update_activity(self, activity_id: int, comment: str) -> dict:
        """Edit the comment on an activity.

        The API expects comment as a plain string (not a formattable dict),
        even though it returns comment as {"format": "markdown", "raw": "..."}.
        """
        payload = {"comment": comment}
        result = await self._request("PATCH", f"/activities/{activity_id}", payload)
        _verify_stored(result, payload, "Comment", "updated")
        return result

    async def get_available_assignees(self, work_package_id: int) -> dict:
        """List users eligible to be assigned to a work package."""
        return await self._request(
            "GET", f"/work_packages/{work_package_id}/available_assignees"
        )

    async def get_reminders(self, work_package_id: int) -> dict:
        """List reminders set on a work package for the current user."""
        return await self._request("GET", f"/work_packages/{work_package_id}/reminders")

    async def create_reminder(
        self, work_package_id: int, remind_at: str, note: str | None = None
    ) -> dict:
        """Create a reminder on a work package.

        Args:
            work_package_id: Work package ID
            remind_at: ISO 8601 datetime string (e.g. '2026-06-25T09:00:00Z')
            note: Optional reminder note
        """
        payload: dict = {"remindAt": remind_at}
        if note is not None:
            payload["note"] = note
        result = await self._request(
            "POST", f"/work_packages/{work_package_id}/reminders", payload
        )
        _verify_stored(result, payload, "Reminder", "created")
        return result

    async def get_queries(self, project_id: int | None = None) -> dict:
        """List saved queries, optionally scoped to a project."""
        filters = None
        if project_id is not None:
            filters = json.dumps(
                [{"project_id": {"operator": "=", "values": [str(project_id)]}}]
            )
        return await self._get_collection("/queries", filters)

    async def get_query(self, query_id: int) -> dict:
        """Get a saved query by ID, without the work packages that it finds."""
        return await self._request("GET", f"/queries/{query_id}?pageSize=0")

    async def get_default_query(self, project_id: int | None = None) -> dict:
        """Get the default query (global or project-scoped), without its results."""
        scope = "" if project_id is None else f"/projects/{project_id}"
        return await self._request("GET", f"{scope}/queries/default?pageSize=0")

    async def create_query(self, data: dict) -> dict:
        """Create a new saved query. `data` is the full HAL payload."""
        result = await self._request("POST", "/queries", data)
        _verify_stored(result, data, "Query", "created")
        return result

    async def update_query(self, query_id: int, data: dict) -> dict:
        """Update a saved query. `data` is the partial HAL payload."""
        result = await self._request("PATCH", f"/queries/{query_id}", data)
        _verify_stored(result, data, "Query", "updated")
        return result

    async def delete_query(self, query_id: int) -> bool:
        """Delete a saved query by ID."""
        await self._request("DELETE", f"/queries/{query_id}")
        return True

    async def star_query(self, query_id: int) -> dict:
        """Star a query (pin to top of the list)."""
        result = await self._request("PATCH", f"/queries/{query_id}/star")
        _verify_stored(result, {"starred": True}, "Query", "updated")
        return result

    async def unstar_query(self, query_id: int) -> dict:
        """Unstar a query."""
        result = await self._request("PATCH", f"/queries/{query_id}/unstar")
        _verify_stored(result, {"starred": False}, "Query", "updated")
        return result

    async def get_version(self, version_id: int) -> dict:
        """Get a single version by ID."""
        return await self._request("GET", f"/versions/{version_id}")

    async def update_version(self, version_id: int, data: dict) -> dict:
        """Update a version."""
        payload: dict = {}
        if "name" in data:
            payload["name"] = data["name"]
        if "description" in data:
            payload["description"] = {"raw": data["description"]}
        if "start_date" in data:
            payload["startDate"] = data["start_date"]
        if "due_date" in data:
            payload["endDate"] = data["due_date"]
        if "status" in data:
            payload["status"] = data["status"]
        result = await self._request("PATCH", f"/versions/{version_id}", payload)
        _verify_stored(result, payload, "Version", "updated")
        return result

    async def delete_version(self, version_id: int) -> bool:
        """Delete a version by ID. Fails if work packages are assigned."""
        await self._request("DELETE", f"/versions/{version_id}")
        return True

    async def list_custom_actions(self) -> dict:
        """List all custom actions defined in the OpenProject instance."""
        return await self._request("GET", "/custom_actions")

    async def get_custom_action(self, action_id: int) -> dict:
        """Get a single custom action by ID."""
        return await self._request("GET", f"/custom_actions/{action_id}")

    async def execute_custom_action(self, action_id: int, work_package_id: int) -> dict:
        """Execute a custom action against a work package. Auto-fetches lockVersion."""
        current = await self.get_work_package(work_package_id)
        lock_version = current.get("lockVersion", 0)
        payload = {
            "_links": {
                "workPackage": {"href": f"/api/v3/work_packages/{work_package_id}"}
            },
            "lockVersion": lock_version,
        }
        return await self._request(
            "POST", f"/custom_actions/{action_id}/execute", payload
        )

    async def create_user(self, data: dict) -> dict:
        """Create a new user (admin only).

        Some OpenProject instances require the password field; others do not
        (you'll get a 422 if yours does and you omit it). When provided, the
        password works for web login immediately. The v3 API does not support
        basic-auth with username/password — API authentication always uses tokens.
        """
        payload = {
            "login": data["login"].strip(),
            "firstName": data["first_name"],
            "lastName": data["last_name"],
            "email": data["email"].strip(),
            "status": data.get("status", "active"),
        }
        if data.get("admin") is not None:
            payload["admin"] = data["admin"]
        if data.get("password"):
            payload["password"] = data["password"]
        result = await self._request("POST", "/users", payload)
        _verify_stored(result, payload, "User", "created")
        return result

    async def update_user(self, user_id: int, data: dict) -> dict:
        """Update an existing user (admin only)."""
        payload: dict = {}
        if "first_name" in data:
            payload["firstName"] = data["first_name"]
        if "last_name" in data:
            payload["lastName"] = data["last_name"]
        if "email" in data:
            payload["email"] = data["email"].strip()
        if "status" in data:
            payload["status"] = data["status"]
        if "admin" in data:
            payload["admin"] = data["admin"]
        result = await self._request("PATCH", f"/users/{user_id}", payload)
        _verify_stored(result, payload, "User", "updated")
        return result

    async def get_principals(
        self,
        project_id: int | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """List principals (users + groups + placeholder users).

        Optionally scoped to a project's available assignees context.
        """
        filters = None
        if project_id is not None:
            filters = json.dumps(
                [{"member": {"operator": "=", "values": [str(project_id)]}}]
            )
        return await self._get_collection("/principals", filters, offset, page_size)

    async def get_principals_by_id(self, principal_ids: list[str]) -> dict:
        """Look up principals, active or locked, in one request.

        The API refuses the whole request when one ID is not visible, and leaves
        out the built-in system users.
        """
        filters = json.dumps([{"id": {"operator": "=", "values": principal_ids}}])
        return await self._get_collection("/principals", filters)

    async def get_placeholder_users(
        self,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """List placeholder users."""
        return await self._get_collection(
            "/placeholder_users", filters, offset, page_size
        )

    async def get_placeholder_user(self, placeholder_id: int) -> dict:
        """Get a single placeholder user by ID."""
        return await self._request("GET", f"/placeholder_users/{placeholder_id}")

    async def create_placeholder_user(self, name: str) -> dict:
        """Create a placeholder user. Only requires a name."""
        payload = {"name": name}
        result = await self._request("POST", "/placeholder_users", payload)
        _verify_stored(result, payload, "Placeholder user", "created")
        return result

    async def update_placeholder_user(self, placeholder_id: int, name: str) -> dict:
        """Update a placeholder user's name."""
        current = await self.get_placeholder_user(placeholder_id)
        lock_version = current.get("lockVersion", 0)
        payload = {"name": name, "lockVersion": lock_version}
        result = await self._request(
            "PATCH", f"/placeholder_users/{placeholder_id}", payload
        )
        _verify_stored(result, payload, "Placeholder user", "updated")
        return result

    async def delete_placeholder_user(self, placeholder_id: int) -> bool:
        """Delete a placeholder user (admin only)."""
        await self._request("DELETE", f"/placeholder_users/{placeholder_id}")
        return True

    async def get_my_preferences(self) -> dict:
        """Get the authenticated user's notification and UI preferences."""
        return await self._request("GET", "/users/me/preferences")

    async def update_my_preferences(self, data: dict) -> dict:
        """Update the authenticated user's preferences."""
        payload: dict = {}
        for field in (
            "timeZone",
            "warnOnLeavingUnsaved",
            "autoHidePopups",
            "pauseReminders",
        ):
            if field in data:
                payload[field] = data[field]
        if "daily_reminders" in data:
            payload["dailyReminders"] = data["daily_reminders"]
        if "immediate_reminders" in data:
            payload["immediateReminders"] = data["immediate_reminders"]
        result = await self._request("PATCH", "/users/me/preferences", payload)
        _verify_stored(result, payload, "The preferences record", "updated")
        return result

    # ── Phase F: documents ──────────────────────────────────────────────────

    async def get_documents(
        self,
        filters: str | None = None,
        offset: int | None = None,
        page_size: int | None = None,
    ) -> dict:
        """List documents. No POST endpoint exists in v3 (creation is form-only)."""
        return await self._get_collection("/documents", filters, offset, page_size)

    async def get_document(self, document_id: int) -> dict:
        """Get a document by ID."""
        return await self._request("GET", f"/documents/{document_id}")

    async def update_document(self, document_id: int, data: dict) -> dict:
        """Update a document's title or description.

        This endpoint takes only attribute names and plain text: it has no lock
        version, and it would store a Formattable object as text.
        """
        payload: dict = {}
        if "title" in data:
            payload["title"] = _remove_invisible(data["title"])
        if "description" in data:
            payload["description"] = data["description"]
        result = await self._request("PATCH", f"/documents/{document_id}", payload)
        _verify_stored(result, payload, "Document", "updated")
        if "description" in payload and result.get("contentBinary"):
            result["_notes"] = [
                "The page of this document shows the text of the collaborative "
                "editor, not this description. The next change in the editor "
                "replaces the description."
            ]
        return result

    # ── Phase F: storages ───────────────────────────────────────────────────

    async def get_storages(self) -> dict:
        """List configured file storages (OneDrive, Nextcloud, etc.)."""
        return await self._request("GET", "/storages")

    async def get_storage(self, storage_id: int) -> dict:
        """Get a single file storage by ID."""
        return await self._request("GET", f"/storages/{storage_id}")

    async def get_project_storages(self, project_id: int | None = None) -> dict:
        """List project-storage links (which storages are linked to which projects)."""
        filters = None
        if project_id is not None:
            filters = json.dumps(
                [{"projectId": {"operator": "=", "values": [str(project_id)]}}]
            )
        return await self._get_collection("/project_storages", filters)

    async def get_project_storage(self, project_storage_id: int) -> dict:
        """Get a single project-storage link by ID."""
        return await self._request("GET", f"/project_storages/{project_storage_id}")

    # ── Phase F: file links ─────────────────────────────────────────────────

    async def get_work_package_file_links(self, work_package_id: int) -> dict:
        """List file links attached to a work package."""
        return await self._get_collection(
            f"/work_packages/{work_package_id}/file_links"
        )

    async def get_file_link(self, file_link_id: int) -> dict:
        """Get a single file link by ID."""
        return await self._request("GET", f"/file_links/{file_link_id}")

    async def create_file_links(
        self, work_package_id: int, storage_id: int, files: list[dict]
    ) -> dict:
        """Create file links on a work package.

        Args:
            work_package_id: The work package ID
            storage_id: The ID of the storage that holds the files
            files: The ``originData`` of each file: ``id`` and ``name``, and
                optionally ``mimeType``, ``createdAt`` and ``lastModifiedAt``
        """
        links = {"storage": _link_to("storages", storage_id)}
        elements = [{"originData": file, "_links": links} for file in files]
        payload = {"_type": "Collection", "_embedded": {"elements": elements}}
        result = await self._request(
            "POST", f"/work_packages/{work_package_id}/file_links", payload
        )
        sent, stored = _values_by_file(files), _linked_file_data(result)
        _verify_stored(
            _linked_file_data(result),
            {name: value for name, value in sent.items() if name.startswith("id ")},
            "The list of file links",
            "saved",
        )
        old_data = [
            f"{name}: {_describe(stored.get(name))}"
            for name, value in sent.items()
            if not _is_stored(
                value,
                stored.get(name),
                "DateTime"
                if name.startswith(("createdAt ", "lastModifiedAt "))
                else None,
            )
        ]
        if old_data:
            result["_notes"] = [
                f"OpenProject shows other data than the call sent: "
                f"{'; '.join(old_data)}. A file that was linked already keeps its "
                f"link. OpenProject reads the data from the storage again when it "
                f"lists the file links for a user who can read the file there."
            ]
        return result

    async def delete_file_link(self, file_link_id: int) -> bool:
        """Delete a file link by ID."""
        await self._request("DELETE", f"/file_links/{file_link_id}")
        return True

    # ── Phase G: categories ─────────────────────────────────────────────────

    async def get_project_categories(self, project_id: int) -> dict:
        """List categories for a project."""
        return await self._request("GET", f"/projects/{project_id}/categories")

    async def get_category(self, category_id: int) -> dict:
        """Get a single category by ID."""
        return await self._request("GET", f"/categories/{category_id}")

    async def get_project_budgets(self, project_id: int) -> dict:
        """List the budgets of a project."""
        return await self._request("GET", f"/projects/{project_id}/budgets")

    async def get_budget(self, budget_id: int) -> dict:
        """Get a single budget by ID."""
        return await self._request("GET", f"/budgets/{budget_id}")

    # ── Phase G: views ──────────────────────────────────────────────────────

    async def get_views(
        self, offset: int | None = None, page_size: int | None = None
    ) -> dict:
        """List all saved views."""
        return await self._get_collection("/views", None, offset, page_size)

    async def get_view(self, view_id: int) -> dict:
        """Get a single view by ID."""
        return await self._request("GET", f"/views/{view_id}")
