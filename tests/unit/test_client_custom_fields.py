"""Unit tests for custom-field writes (network-free)."""

import asyncio

import pytest

from src.client import OpenProjectClient

SCHEMA = {
    "subject": {"type": "String", "name": "Subject", "writable": True},
    "customField3": {"type": "Formattable", "name": "Notes", "writable": True},
    "customField4": {"type": "Boolean", "name": "Flag", "writable": True},
    "customField7": {"type": "Integer", "name": "Points", "writable": True},
    "customField10": {
        "type": "[]CustomOption",
        "name": "Choices",
        "writable": True,
        "location": "_links",
    },
    "customField12": {"type": "String", "name": "Ticket", "writable": True},
    "customField16": {"type": "Integer", "name": "Computed", "writable": False},
}


def _client_recording(stored=None, form_error=None):
    """Return a client and its recorded calls.

    The fake server echoes written fields, overridden by ``stored``; a stored
    value of ``...`` removes the field from the response.
    """
    c = OpenProjectClient(base_url="https://op.test", api_key="k")
    calls = []

    async def fake_request(method, endpoint, data=None):
        calls.append((method, endpoint, data))
        if endpoint.endswith("/form"):
            if form_error:
                raise form_error
            return {"_embedded": {"schema": SCHEMA}}
        if method == "GET":
            return {"lockVersion": 5, "id": 42}
        merged = {**data, "id": 42, **(stored or {})}
        return {k: v for k, v in merged.items() if v is not ...}

    c._request = fake_request  # type: ignore[assignment]
    return c, calls


def _create(c, custom_fields, **extra):
    data = {"project": 1, "subject": "s", "type": 1, "custom_fields": custom_fields}
    return asyncio.run(c.create_work_package({**data, **extra}))


def _update(c, custom_fields, **extra):
    return asyncio.run(
        c.update_work_package(42, {"custom_fields": custom_fields, **extra})
    )


def _writes(calls):
    return [call for call in calls if call[0] != "GET" and "/form" not in call[1]]


WRITERS = pytest.mark.parametrize("write", [_create, _update])


@WRITERS
def test_custom_fields_are_sent_as_top_level_keys(write):
    c, calls = _client_recording()
    write(c, {"customField12": "JIRA-123", "customField7": 42})
    payload = _writes(calls)[-1][2]
    assert payload["customField12"] == "JIRA-123"
    assert payload["customField7"] == 42


def test_update_sends_the_current_lock_version():
    c, calls = _client_recording()
    _update(c, {"customField12": "x"})
    assert calls[-1][2]["lockVersion"] == 5


def test_no_custom_fields_leaves_payload_clean():
    c, calls = _client_recording()
    asyncio.run(c.update_work_package(1, {"subject": "x"}))
    assert not any(k.startswith("customField") for k in calls[-1][2])


@WRITERS
def test_bare_string_is_wrapped_for_long_text_field(write):
    c, calls = _client_recording()
    write(c, {"customField3": "text"})
    assert _writes(calls)[-1][2]["customField3"] == {"raw": "text"}


@WRITERS
@pytest.mark.parametrize("key", ["subject", "lockVersion", "customField12\n"])
def test_key_that_is_not_a_custom_field_is_refused_before_the_write(write, key):
    c, calls = _client_recording()
    with pytest.raises(ValueError, match="customField<N>"):
        write(c, {key: "hijack"})
    assert _writes(calls) == []


@WRITERS
def test_field_missing_from_schema_is_refused_before_the_write(write):
    c, calls = _client_recording()
    with pytest.raises(ValueError) as exc:
        write(c, {"customField12": "ok", "customField99": "x"})
    message = str(exc.value)
    assert "customField99" in message
    assert "customField12 (Ticket)" in message
    assert "customField10" not in message
    assert _writes(calls) == []


@WRITERS
def test_link_type_field_is_refused_before_the_write(write):
    c, calls = _client_recording()
    with pytest.raises(ValueError, match=r"customField10 \(Choices\).*link-type"):
        write(c, {"customField10": "Option A"})
    assert _writes(calls) == []


@WRITERS
@pytest.mark.parametrize("value", [{"foo": "x"}, {}, 5, ["x"]])
def test_long_text_without_raw_is_refused_before_the_write(write, value):
    c, calls = _client_recording()
    with pytest.raises(ValueError, match=r"customField3 \(Notes\).*raw"):
        write(c, {"customField3": value})
    assert _writes(calls) == []


@WRITERS
def test_read_only_field_is_refused_before_the_write(write):
    c, calls = _client_recording()
    with pytest.raises(ValueError, match=r"customField16 \(Computed\).*read-only"):
        write(c, {"customField16": 1})
    assert _writes(calls) == []


def test_update_form_uses_the_target_type():
    c, calls = _client_recording()
    _update(c, {"customField12": "x"}, type_id=7)
    form = next(call for call in calls if call[1].endswith("/form"))
    assert form[2] == {
        "lockVersion": 5,
        "_links": {"type": {"href": "/api/v3/types/7"}},
    }


def test_update_propagates_a_schema_fetch_error_and_writes_nothing():
    c, calls = _client_recording(form_error=RuntimeError("form unavailable"))
    with pytest.raises(RuntimeError, match="form unavailable"):
        _update(c, {"customField12": "x"})
    assert _writes(calls) == []


@pytest.mark.parametrize(
    ("write", "outcome"), [(_create, "was created"), (_update, "was updated")]
)
@pytest.mark.parametrize(
    ("field", "intended", "stored"),
    [
        ("customField12", "x", None),
        ("customField12", "x", ""),
        ("customField12", "x", ...),
        ("customField3", "x", {"raw": ""}),
        ("customField3", "x", {"raw": None}),
        ("customField7", 0, None),
        ("customField4", False, ...),
        ("customField4", True, False),
    ],
)
def test_value_lost_by_the_server_raises_with_the_work_package_id(
    write, outcome, field, intended, stored
):
    c, _ = _client_recording(stored={field: stored})
    with pytest.raises(ValueError) as exc:
        write(c, {field: intended})
    assert f"#42 {outcome}" in str(exc.value)
    assert field in str(exc.value)


@WRITERS
@pytest.mark.parametrize(
    ("field", "intended", "stored"),
    [
        ("customField12", None, None),
        ("customField12", "", None),
        ("customField12", "", ...),
        ("customField3", "", {"raw": ""}),
        ("customField3", {"raw": ""}, {"raw": ""}),
        ("customField7", 0, 0),
        ("customField4", False, False),
    ],
)
def test_empty_zero_and_false_round_trip_is_a_success(write, field, intended, stored):
    c, _ = _client_recording(stored={field: stored})
    assert write(c, {field: intended})["id"] == 42


def test_create_sends_the_status():
    c, calls = _client_recording()
    _create(c, None, status_id=7)
    assert calls[-1][2]["_links"]["status"] == {"href": "/api/v3/statuses/7"}
