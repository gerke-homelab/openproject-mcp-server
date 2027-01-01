"""Unit tests for clearing work package fields with null (network-free)."""

import pytest

from src.client import OpenProjectClient

SCHEMA = {
    "customField3": {"type": "Formattable", "name": "Notes"},
    "customField8": {"type": "Integer", "name": "Points"},
    "customField12": {"type": "String", "name": "Ticket"},
}


async def _sent_payload(
    operation: str, data: dict, response: dict | None = None
) -> dict:
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    sent: list[dict] = []

    async def fake_request(method, endpoint, payload=None):
        if endpoint.endswith("/form"):
            return {"_embedded": {"schema": SCHEMA}}
        if method == "GET":
            return {"id": 1, "lockVersion": 5}
        sent.append(payload)
        return {**payload, "id": 1} | (response or {})

    client._request = fake_request  # type: ignore[method-assign]
    if operation == "create":
        await client.create_work_package(data)
    else:
        await client.update_work_package(1, data)
    assert len(sent) == 1
    return sent[0]


LINKS = [
    ("create", "assignee_id", "assignee", "/api/v3/users/7"),
    ("create", "version_id", "version", "/api/v3/versions/7"),
    ("update", "assignee_id", "assignee", "/api/v3/users/7"),
    ("update", "version_id", "version", "/api/v3/versions/7"),
    ("update", "parent_id", "parent", "/api/v3/work_packages/7"),
]


@pytest.mark.parametrize(("operation", "key", "link", "href"), LINKS)
async def test_null_id_sends_null_href(operation, key, link, href):
    payload = await _sent_payload(operation, {key: None})
    assert payload["_links"] == {link: {"href": None}}


@pytest.mark.parametrize(("operation", "key", "link", "href"), LINKS)
async def test_id_sends_resource_href(operation, key, link, href):
    payload = await _sent_payload(operation, {key: 7})
    assert payload["_links"] == {link: {"href": href}}


async def test_update_omits_fields_that_are_not_given():
    payload = await _sent_payload("update", {"subject": "new"})
    assert payload == {"lockVersion": 5, "subject": "new"}


async def test_update_sends_null_scalars():
    payload = await _sent_payload(
        "update",
        {
            "description": None,
            "startDate": None,
            "dueDate": None,
            "percentage_done": None,
        },
    )
    assert payload == {
        "lockVersion": 5,
        "description": {"raw": None},
        "startDate": None,
        "dueDate": None,
        "percentageDone": None,
    }


@pytest.mark.parametrize(
    ("data", "response", "named"),
    [
        ({"description": None}, {"description": {"raw": "kept"}}, "description"),
        ({"startDate": None}, {"startDate": "2026-03-02"}, "stored '2026-03-02'"),
        ({"dueDate": None}, {"dueDate": "2026-03-06"}, "stored '2026-03-06'"),
        (
            {"percentage_done": None},
            {"percentageDone": 0},
            "percentageDone: asked for nothing, stored 0",
        ),
        (
            {"assignee_id": None},
            {"_links": {"assignee": {"href": "/api/v3/users/7", "title": "Ann"}}},
            "assignee: asked for nothing, stored 'Ann' (id 7)",
        ),
        (
            {"version_id": None},
            {"_links": {"version": {"href": "/api/v3/versions/7"}}},
            "version: asked for nothing, stored id 7",
        ),
        (
            {"parent_id": None},
            {"_links": {"parent": {"href": "/api/v3/work_packages/7"}}},
            "parent: asked for nothing, stored id 7",
        ),
        (
            {"custom_fields": {"customField12": None}},
            {"customField12": "kept"},
            "customField12: asked for nothing, stored 'kept'",
        ),
        (
            {"custom_fields": {"customField3": {"format": "markdown", "raw": None}}},
            {"customField3": {"format": "markdown", "raw": "kept", "html": ""}},
            "customField3: asked for nothing, stored 'kept'",
        ),
        (
            {"custom_fields": {"customField8": None}},
            {"customField8": 0},
            "customField8: asked for nothing, stored 0",
        ),
    ],
)
async def test_update_raises_when_a_null_field_keeps_its_value(data, response, named):
    with pytest.raises(ValueError, match="Work package #1 was updated") as exc:
        await _sent_payload("update", data, response)
    assert named in str(exc.value)
    assert "The other values were saved" in str(exc.value)


async def test_update_error_names_only_the_fields_that_kept_a_value():
    with pytest.raises(ValueError) as exc:
        await _sent_payload(
            "update",
            {"startDate": None, "dueDate": None, "subject": "new"},
            {"startDate": "2026-03-02", "dueDate": None, "subject": "new"},
        )
    assert "startDate:" in str(exc.value)
    assert "dueDate:" not in str(exc.value)
    assert "subject:" not in str(exc.value)


async def test_update_accepts_every_empty_form_of_a_cleared_field():
    await _sent_payload(
        "update",
        {
            "description": None,
            "startDate": None,
            "version_id": None,
            "custom_fields": {
                "customField3": {"format": "markdown", "raw": None},
                "customField12": None,
            },
        },
        {
            "description": {"format": "markdown", "raw": "", "html": ""},
            "startDate": None,
            "customField3": {"format": "markdown", "raw": None, "html": ""},
            "customField12": "",
            "_links": {"version": {"href": None}},
        },
    )
