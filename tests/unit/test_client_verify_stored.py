"""Writes must report each value that OpenProject did not store (network-free)."""

import importlib
import re
from unittest.mock import patch

import pytest
from tool_failure import failure

from src.client import OpenProjectClient, ValueNotStoredError
from src.tools.hierarchy import remove_work_package_parent, set_work_package_parent
from src.tools.watchers import update_activity
from src.tools.work_packages import (
    add_work_package_comment,
    assign_work_package,
    unassign_work_package,
)

SCHEMA = {
    "type": {"_embedded": {"allowedValues": [{"id": 1, "name": "Task"}]}},
    "status": {
        "_embedded": {
            "allowedValues": [{"id": 1, "name": "New"}, {"id": 7, "name": "Open"}]
        }
    },
    "priority": {"_embedded": {"allowedValues": [{"id": 8, "name": "Normal"}]}},
    "customField1": {"type": "String", "name": "Value"},
}


def _client(stored=None, schema=None):
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    calls = []

    async def fake_request(method, endpoint, data=None):
        calls.append((method, endpoint, data))
        if endpoint.endswith("/form"):
            return {"_embedded": {"schema": SCHEMA if schema is None else schema}}
        if method == "GET":
            return {"id": 42, "lockVersion": 5}
        response = {**data, "id": 42, **(stored or {})}
        links = {**data.get("_links", {}), **(stored or {}).get("_links", {})}
        return {k: v for k, v in response.items() if v is not ...} | {"_links": links}

    client._request = fake_request  # type: ignore[method-assign]
    return client, calls


NEW = {"project": 1, "subject": "s", "type": 1}


@pytest.mark.parametrize(
    ("field", "value", "allowed"),
    [
        ("type", 99999, "Task (id 1)"),
        ("status_id", 2, "New (id 1), Open (id 7)"),
        ("priority_id", 99999, "Normal (id 8)"),
    ],
)
async def test_create_refuses_a_link_that_the_form_does_not_allow(
    field, value, allowed
):
    client, calls = _client()
    with pytest.raises(ValueError, match=f"Nothing was written.*{re.escape(allowed)}"):
        await client.create_work_package({**NEW, field: value})
    assert [endpoint for _, endpoint, _ in calls] == ["/work_packages/form"]


async def test_create_accepts_links_that_the_form_allows():
    client, calls = _client()
    await client.create_work_package({**NEW, "status_id": 7, "priority_id": 8})
    assert len(calls) == 2


async def test_create_refuses_two_dates_for_a_milestone():
    client, calls = _client(schema={"date": {"type": "Date"}})
    with pytest.raises(ValueError, match="milestone has one date"):
        await client.create_work_package(
            {**NEW, "startDate": "2027-02-01", "dueDate": "2027-02-03"}
        )
    assert len(calls) == 1


MILESTONE = {"startDate": ..., "dueDate": ..., "date": "2027-02-01"}


async def test_milestone_date_satisfies_start_and_due_date():
    client, _ = _client(stored=MILESTONE)
    await client.create_work_package(
        {**NEW, "startDate": "2027-02-01", "dueDate": "2027-02-01"}
    )


async def test_milestone_date_that_differs_is_reported():
    client, _ = _client(stored=MILESTONE)
    with pytest.raises(ValueNotStoredError, match="dueDate: asked for '2027-02-03'"):
        await client.update_work_package(42, {"dueDate": "2027-02-03"})


@pytest.mark.parametrize(
    ("data", "stored", "message"),
    [
        (
            {"startDate": "2027-04-01"},
            {"startDate": "2027-03-01"},
            "startDate: asked for '2027-04-01', stored '2027-03-01'",
        ),
        (
            {"percentage_done": 40},
            {"percentageDone": 100},
            "percentageDone: asked for 40, stored 100",
        ),
        ({"subject": "new"}, {"subject": "old"}, "asked for 'new', stored 'old'"),
        ({"subject": "a  b"}, {"subject": "a b"}, "asked for 'a  b', stored 'a b'"),
        (
            {"description": "new"},
            {"description": {"raw": "old"}},
            "description: asked for 'new', stored 'old'",
        ),
        (
            {"description": "text"},
            {"description": {"raw": ""}},
            "description: asked for 'text', stored nothing",
        ),
        (
            {"priority_id": 9},
            {
                "_links": {
                    "priority": {"href": "/api/v3/priorities/8", "title": "Normal"}
                }
            },
            "priority: asked for id 9, stored 'Normal' (id 8)",
        ),
        (
            {"custom_fields": {"customField1": "new"}},
            {"customField1": "old"},
            "customField1: asked for 'new', stored 'old'",
        ),
    ],
)
async def test_update_reports_field_sent_value_and_stored_value(data, stored, message):
    client, _ = _client(stored=stored)
    with pytest.raises(ValueNotStoredError) as exc:
        await client.update_work_package(42, data)
    assert "Work package #42 was updated" in str(exc.value)
    assert message in str(exc.value)


async def test_create_reports_a_value_that_the_server_replaced():
    client, _ = _client(stored={"startDate": "2027-02-08"})
    with pytest.raises(ValueNotStoredError, match="Work package #42 was created"):
        await client.create_work_package({**NEW, "startDate": "2027-02-06"})


async def test_values_that_the_caller_did_not_send_are_not_compared():
    client, _ = _client(stored={"percentageDone": 100, "startDate": "2027-01-01"})
    await client.update_work_package(42, {"subject": "new"})


async def _update_custom_field(field_type, sent, stored):
    client, calls = _client(
        stored={"customField1": stored},
        schema={"customField1": {"type": field_type, "name": "Value"}},
    )
    await client.update_work_package(42, {"custom_fields": {"customField1": sent}})
    return calls[-1][2]["customField1"]


@pytest.mark.parametrize(
    ("field_type", "sent", "stored"),
    [
        ("Float", 5, 5.0),
        ("Float", "2.50", 2.5),
        ("Integer", " 42 ", 42),
        ("Boolean", False, False),
        ("Float", "3.14159265358979323846", 3.141592653589793),
        ("Float", 12345678901234567890, 1.2345678901234567e19),
        ("Integer", "042", 42),
        ("Integer", "1_000", 1000),
        ("Integer", 9007199254740993, 9007199254740993),
        ("String", "a\r\nb  c ", "a\r\nb  c "),
        ("String", "1e-05", "1e-05"),
        ("Date", "2027-02-01T10:00:00Z", "2027-02-01"),
        ("Date", "20270201", "2027-02-01"),
        ("Date", "2027-W05-1", "2027-02-01"),
        ("Date", "2027-032", "2027-02-01"),
        ("Link", "example.com", "http://example.com"),
        ("Link", "HTTPS://Example.com/A", "https://Example.com/A"),
        ("Link", "example.com/?u=http://B", "http://example.com/?u=http://B"),
        ("Link", "mailto:A@b.c", "mailto:A@b.c"),
        ("Formattable", "\n a\r\nb \n", {"raw": "\n a\r\nb \n"}),
        ("Formattable", " \n ", {"raw": " \n "}),
        ("Formattable", "", {"raw": None}),
        ("String", "  ", "  "),
        ("Date", "  ", None),
        ("Integer", "  ", None),
        ("Float", "  ", None),
        ("Link", "  ", None),
    ],
)
async def test_value_that_the_server_only_reformats_is_a_success(
    field_type, sent, stored
):
    await _update_custom_field(field_type, sent, stored)


@pytest.mark.parametrize(
    ("field_type", "sent", "stored"),
    [
        ("Float", 5, 5.1),
        ("Integer", "0x1F", 0),
        ("Integer", 9007199254740993, 9007199254740992),
        ("Boolean", True, False),
        ("String", "1", "1.0"),
        ("String", "one\ntwo", "one two"),
        ("String", "one  two", "one two"),
        ("String", "one ", "one"),
        ("Formattable", "new", {"raw": "old"}),
        ("Formattable", None, {"raw": " \n "}),
        ("Formattable", " \n ", {"raw": ""}),
        ("String", None, "  "),
        ("String", "  ", None),
        ("Formattable", "a\nb", {"raw": "a b"}),
        ("Date", "20270201", "2027-02-02"),
        ("Link", "https://example.com/a", "https://example.com/b"),
        ("Link", "https://example.com/A", "https://example.com/a"),
        ("Link", "https://example.com/?q=A", "https://example.com/?q=a"),
        ("Link", "https://example.com/#A", "https://example.com/#a"),
        ("Link", "https://A@example.com/", "https://a@example.com/"),
        ("Link", "https://example.com/", "http://example.com/"),
    ],
)
async def test_value_that_the_server_changed_is_reported(field_type, sent, stored):
    with pytest.raises(ValueNotStoredError, match="customField1"):
        await _update_custom_field(field_type, sent, stored)


@pytest.mark.parametrize(
    ("value", "text"), [(5, "5"), (True, "true"), (1e-05, "1e-05"), (1e16, "1e+16")]
)
async def test_number_for_a_text_field_is_sent_as_text(value, text):
    assert await _update_custom_field("String", value, text) == text


@pytest.mark.parametrize(
    ("field_type", "value"),
    [
        ("Boolean", "no"),
        ("Boolean", "true"),
        ("Boolean", 1),
        ("String", ["a"]),
        ("String", {"raw": "a"}),
    ],
)
async def test_value_of_the_wrong_type_is_refused_before_the_write(field_type, value):
    with pytest.raises(ValueError, match=r"Nothing was written.*customField1"):
        await _update_custom_field(field_type, value, value)


async def test_error_tells_the_caller_not_to_repeat_the_call():
    client, _ = _client(stored={"subject": "old"})
    with pytest.raises(ValueNotStoredError, match="Do not repeat the call") as exc:
        await client.update_work_package(42, {"subject": "new"})
    assert "dates" not in str(exc.value)


async def test_error_about_a_date_explains_derived_dates():
    client, _ = _client(stored={"startDate": "2027-03-01"})
    with pytest.raises(ValueNotStoredError, match="automatically scheduled"):
        await client.update_work_package(42, {"startDate": "2027-04-01"})


async def test_group_as_assignee_is_compared_by_id():
    client, _ = _client(stored={"_links": {"assignee": {"href": "/api/v3/groups/7"}}})
    await client.update_work_package(42, {"assignee_id": 7})


@pytest.mark.parametrize(
    ("tool", "arguments", "link"),
    [
        (assign_work_package, (42, 7), None),
        (unassign_work_package, (42,), "/api/v3/users/7"),
        (set_work_package_parent, (42, 7), None),
        (remove_work_package_parent, (42,), "/api/v3/work_packages/7"),
    ],
)
async def test_single_field_tools_say_that_the_write_happened(tool, arguments, link):
    client, _ = _client(
        stored={"_links": {"assignee": {"href": link}, "parent": {"href": link}}}
    )
    module = importlib.import_module(tool.__module__)
    with patch.object(module, "get_client", return_value=client):
        text = await failure(tool(*arguments))
    assert "Work package #42 was updated" in text
    assert "Do not repeat the call" in text
    assert "Failed to" not in text


@pytest.mark.parametrize(
    ("tool", "outcome"),
    [(add_work_package_comment, "created"), (update_activity, "updated")],
)
async def test_comment_tools_report_a_text_that_was_not_stored(tool, outcome):
    client, _ = _client(stored={"comment": {"raw": "old"}})
    module = importlib.import_module(tool.__module__)
    with patch.object(module, "get_client", return_value=client):
        text = await failure(tool(42, "new"))
    assert f"Comment #42 was {outcome}" in text
    assert "comment: asked for 'new', stored 'old'" in text
    assert "Failed to" not in text


@pytest.mark.parametrize(
    ("internal", "visibility"), [(False, "not internal"), (True, "internal")]
)
async def test_added_comment_is_proven_without_repeating_its_text(internal, visibility):
    client, _ = _client(stored={"internal": internal})
    with patch("src.tools.work_packages.get_client", return_value=client):
        text = await add_work_package_comment(5, "A long report", internal)
    assert text == (
        "✅ Comment added to work package #5: "
        f"activity #42, {visibility}, text stored as sent."
    )


@pytest.mark.parametrize("stored", [{"internal": False}, {"internal": ...}])
async def test_internal_comment_that_is_stored_as_public_is_reported(stored):
    client, _ = _client(stored=stored)
    with patch("src.tools.work_packages.get_client", return_value=client):
        text = await failure(add_work_package_comment(5, "Private", internal=True))
    assert "Comment #42 was created" in text
    assert "internal: asked for True, stored" in text
    assert "Failed to" not in text


def _query(sort_by="updatedAt-desc", columns=("id",)):
    return {
        "_links": {
            "sortBy": [{"href": f"/api/v3/queries/sort_bys/{sort_by}"}],
            "columns": [{"href": f"/api/v3/queries/columns/{c}"} for c in columns],
        }
    }


@pytest.mark.parametrize(
    "stored",
    [{"_links": {"sortBy": []}}, _query("id-asc"), _query(columns=("id", "type"))],
)
async def test_query_reports_sort_and_columns_that_were_not_stored(stored):
    client, _ = _client(stored=stored)
    with pytest.raises(ValueNotStoredError, match="Query #42 was created") as exc:
        await client.create_query({"name": "q", **_query()})
    assert "Do not repeat the call" in str(exc.value)
    assert "dates" not in str(exc.value)
    with pytest.raises(ValueNotStoredError, match="Query #42 was updated"):
        await client.update_query(42, _query())


@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ("due_date", "dueDate"),
        ("updated_at", "updatedAt"),
        ("updated_on", "updatedAt"),
        ("created_on", "createdAt"),
        ("done_ratio", "percentageDone"),
        ("assigned_to", "assignee"),
        ("estimated_hours", "estimatedTime"),
        ("spent_hours", "spentTime"),
        ("cf_2", "customField2"),
    ],
)
async def test_query_accepts_the_api_name_of_a_column(sent, stored):
    client, _ = _client(stored=_query(f"{stored}-desc", (stored,)))
    await client.create_query(_query(f"{sent}-desc", (sent,)))


async def test_query_reports_another_custom_field():
    client, _ = _client(stored=_query("customField3-desc"))
    with pytest.raises(ValueNotStoredError, match="sortBy"):
        await client.create_query(_query("cf_2-desc"))
