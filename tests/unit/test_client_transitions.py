"""Unit tests for workflow-aware status transition validation (network-free).

_request is replaced with a recorder that simulates: get_work_package (current
status + lockVersion), the /form allowedValues, and the final PATCH. Run:
  uv run pytest test_client_transitions.py
"""

import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from src.client import OpenProjectAPIError, OpenProjectClient


def _client(current_status_id, allowed_status_ids):
    """Client whose _request simulates a WP in `current_status_id` whose form
    permits transitions to `allowed_status_ids`."""
    c = OpenProjectClient(base_url="https://op.test", api_key="k")
    calls = []

    async def fake_request(method, endpoint, data=None):
        calls.append((method, endpoint, data))
        if method == "GET" and endpoint.startswith("/work_packages/"):
            return {
                "id": 1,
                "lockVersion": 9,
                "_links": {"status": {"href": f"/api/v3/statuses/{current_status_id}"}},
            }
        if endpoint.endswith("/form"):
            return {
                "_embedded": {
                    "schema": {
                        "status": {
                            "_embedded": {
                                "allowedValues": [
                                    {"id": sid, "name": f"S{sid}"}
                                    for sid in allowed_status_ids
                                ]
                            }
                        }
                    }
                }
            }
        return {**data, "id": 1}

    c._request = fake_request  # type: ignore[assignment]
    return c, calls


def test_allowed_transition_proceeds():
    c, calls = _client(current_status_id=1, allowed_status_ids=[1, 7, 12])
    asyncio.run(c.update_work_package(1, {"status_id": 7}))
    # last call must be the PATCH (transition was permitted)
    assert calls[-1][0] == "PATCH"


def test_disallowed_transition_raises_with_options():
    c, calls = _client(current_status_id=1, allowed_status_ids=[1, 7])
    with pytest.raises(Exception) as exc:
        asyncio.run(c.update_work_package(1, {"status_id": 99}))
    msg = str(exc.value)
    assert "not allowed" in msg
    assert "S7" in msg  # lists the valid options
    # never reached the PATCH
    assert not any(call[0] == "PATCH" for call in calls)


def test_same_status_skips_form_check():
    # setting status to the current value shouldn't trigger a /form lookup
    c, calls = _client(current_status_id=7, allowed_status_ids=[1, 7, 12])
    asyncio.run(c.update_work_package(1, {"status_id": 7}))
    assert not any(call[1].endswith("/form") for call in calls)
    assert calls[-1][0] == "PATCH"


def test_validate_flag_false_skips_check():
    # opt-out: no /form lookup, PATCH proceeds even to an "unlisted" status
    c, calls = _client(current_status_id=1, allowed_status_ids=[1])
    asyncio.run(
        c.update_work_package(1, {"status_id": 99, "validate_status_transition": False})
    )
    assert not any(call[1].endswith("/form") for call in calls)
    assert calls[-1][0] == "PATCH"


def _blocked_client(blockers, total=None):
    """Client for WP 1, whose form omits the closed status 12, as OpenProject
    does while an open work package blocks it."""
    c, calls = _client(current_status_id=7, allowed_status_ids=[7])
    inner = c._request

    async def fake_request(method, endpoint, data=None):
        if endpoint == "/statuses":
            calls.append((method, endpoint, data))
            return {
                "_embedded": {
                    "elements": [
                        {"id": 9, "name": "In testing", "isClosed": False},
                        {"id": 12, "name": "Closed", "isClosed": True},
                    ]
                }
            }
        if endpoint.startswith("/work_packages?"):
            calls.append((method, endpoint, data))
            if isinstance(blockers, Exception):
                raise blockers
            return {
                "total": len(blockers) if total is None else total,
                "_embedded": {
                    "elements": [{"id": i, "subject": f"WP {i}"} for i in blockers]
                },
            }
        return await inner(method, endpoint, data)

    c._request = fake_request  # type: ignore[assignment]
    return c, calls


def _blocker_queries(calls):
    return [
        json.loads(parse_qs(urlsplit(endpoint).query)["filters"][0])
        for _, endpoint, _ in calls
        if endpoint.startswith("/work_packages?")
    ]


def _refusal(client, status_id=12):
    with pytest.raises(Exception) as exc:
        asyncio.run(client.update_work_package(1, {"status_id": status_id}))
    return str(exc.value)


def test_close_while_blocked_names_the_open_blockers():
    c, calls = _blocked_client(blockers=[5, 6])
    msg = _refusal(c)
    assert "blocked by" in msg
    assert "#5 (WP 5)" in msg and "#6 (WP 6)" in msg
    assert "Closed" in msg
    assert "validate_status_transition" in msg
    assert "by the workflow" not in msg
    assert _blocker_queries(calls) == [
        [
            {"blocks": {"operator": "=", "values": ["1"]}},
            {"status": {"operator": "o", "values": []}},
        ]
    ]
    assert not any(call[0] == "PATCH" for call in calls)


def test_only_the_printed_fields_of_the_blockers_are_read():
    c, calls = _blocked_client(blockers=[5])
    _refusal(c)
    query = next(e for _, e, _ in calls if e.startswith("/work_packages?"))
    assert parse_qs(urlsplit(query).query)["select"] == [
        "total,count,pageSize,offset,elements/id,elements/subject"
    ]


def test_blockers_are_named_when_the_server_refuses_select():
    c, _ = _blocked_client(blockers=[5])
    inner = c._request

    async def refuse_select(method, endpoint, data=None):
        if "select=" in endpoint:
            raise OpenProjectAPIError("API Error 400", "", 400)
        return await inner(method, endpoint, data)

    c._request = refuse_select  # type: ignore[assignment]
    assert "#5 (WP 5)" in _refusal(c)


def test_blockers_beyond_the_first_page_are_counted():
    c, _ = _blocked_client(blockers=[5, 6], total=30)
    assert "and 28 more" in _refusal(c)


def test_close_without_a_visible_blocker_mentions_a_hidden_one():
    c, _ = _blocked_client(blockers=[])
    msg = _refusal(c)
    assert "by the workflow" in msg
    assert "cannot see" in msg


def test_open_target_status_is_not_attributed_to_blockers():
    c, calls = _blocked_client(blockers=[5])
    msg = _refusal(c, status_id=9)
    assert "block" not in msg
    assert _blocker_queries(calls) == []


def test_failed_blocker_lookup_still_reports_the_refusal():
    c, _ = _blocked_client(blockers=Exception("boom"))
    msg = _refusal(c)
    assert "not allowed" in msg
    assert "boom" not in msg
