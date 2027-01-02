"""Unit tests for the error that a refused work-package query returns."""

import inspect
import json
from typing import get_args, get_origin, get_type_hints

import pytest

from src.client import OpenProjectAPIError, OpenProjectClient
from tests.unit.test_client_retry import _FakeResponse, _FakeSession, _patch

INVALID_QUERY = "urn:openproject-org:api:v3:errors:InvalidQuery"
TYPE_MESSAGE = "Type filter has invalid values."
TYPE_FILTER = json.dumps([{"type": {"operator": "=", "values": ["999"]}}])
USER_FILTER = json.dumps([{"user": {"operator": "=", "values": ["999"]}}])


def _client():
    return OpenProjectClient(base_url="https://op.test", api_key="k")


def _error(identifier, message, **extra):
    return {
        "_type": "Error",
        "errorIdentifier": identifier,
        "message": message,
        **extra,
    }


async def _refusal(monkeypatch, status, body, query) -> str:
    _patch(monkeypatch, _FakeSession([_FakeResponse(status, body)]), [])
    with pytest.raises(Exception) as exc:
        await query(_client())
    return str(exc.value)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, _error(INVALID_QUERY, TYPE_MESSAGE)),
        (
            422,
            _error(
                "urn:openproject-org:api:v3:errors:MultipleErrors",
                "Multiple field constraints have been violated.",
                _embedded={"errors": [_error(INVALID_QUERY, TYPE_MESSAGE)]},
            ),
        ),
    ],
)
async def test_refused_query_reports_message_filters_and_shape(
    monkeypatch, status, body
):
    message = await _refusal(
        monkeypatch, status, body, lambda c: c.get_work_packages(filters=TYPE_FILTER)
    )

    assert f"API Error {status}" in message
    assert TYPE_MESSAGE in message
    assert f"Filters sent: {TYPE_FILTER}" in message
    assert "Parameters that end in _ids take a list of integers" in message
    assert "YYYY-MM-DD" in message


async def test_refused_children_query_reports_the_filters(monkeypatch):
    message = await _refusal(
        monkeypatch,
        400,
        _error(INVALID_QUERY, "Parent filter has invalid values."),
        lambda c: c.list_work_package_children(42),
    )

    assert "Parent filter has invalid values." in message
    assert 'Filters sent: [{"parent": {"operator": "=", "values": ["42"]}}]' in message


async def test_refused_time_entry_query_reports_the_filters_and_the_shape(monkeypatch):
    message = await _refusal(
        monkeypatch,
        400,
        _error(INVALID_QUERY, "Filters User filter has invalid values."),
        lambda c: c.get_time_entries(filters=USER_FILTER),
    )

    assert "Filters User filter has invalid values." in message
    assert f"Filters sent: {USER_FILTER}" in message
    assert "YYYY-MM-DD" in message


async def test_errors_not_about_the_query_have_no_filter_hint(monkeypatch):
    message = await _refusal(
        monkeypatch,
        404,
        _error("urn:openproject-org:api:v3:errors:NotFound", "Not found."),
        lambda c: c.get_work_packages(project_id=9, filters=TYPE_FILTER),
    )

    assert "Not found." in message
    assert "Filters sent" not in message


def _sample_arguments(method) -> dict:
    samples = {int: 1, str: TYPE_FILTER, bool: True, list: ["1"], dict: {}}
    arguments = {}
    for name, hint in get_type_hints(method).items():
        kinds = [get_origin(k) or k for k in (get_args(hint) or (hint,))]
        if get_origin(hint) in (list, dict):
            kinds = [get_origin(hint)]
        if name != "return" and kinds[0] in samples:
            arguments[name] = samples[kinds[0]]
    return arguments


async def _filtered_requests() -> dict[str, str]:
    """Call each client method and return the error of each refused filter query."""
    errors = {}
    for name, method in inspect.getmembers(
        OpenProjectClient, inspect.iscoroutinefunction
    ):
        if name.startswith("_"):
            continue
        client = _client()
        refused = []

        async def refuse(http_method, endpoint, data=None, refused=refused):
            if "filters=" not in endpoint:
                return {}
            refused.append(endpoint)
            body = json.dumps(_error(INVALID_QUERY, TYPE_MESSAGE))
            raise OpenProjectAPIError("API Error 400", body)

        client._request = refuse
        error = ""
        try:
            await method(client, **_sample_arguments(method))
        except Exception as e:
            error = str(e)
        if refused:
            errors[name] = error
    return errors


async def test_every_filtered_request_reports_the_filters_it_sent():
    errors = await _filtered_requests()

    assert {
        "get_news",
        "get_notifications",
        "get_queries",
        "get_project_storages",
        "get_work_packages",
        "get_memberships",
    } <= set(errors)
    assert [name for name, e in errors.items() if "Filters sent: [" not in e] == []
