"""Unit tests for the error that a refused work-package query returns."""

import json

import pytest

from src.client import OpenProjectClient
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
