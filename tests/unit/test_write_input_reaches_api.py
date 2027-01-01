"""Write tools must send each accepted field, or refuse it before the write.

These tests use the real client below the tool and fake only the HTTP layer, so
that a key-name mismatch between a tool and the client is visible.
"""

import importlib
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from src.client import OpenProjectClient
from src.tools.memberships import (
    CreateMembershipInput,
    UpdateMembershipInput,
    create_membership,
    update_membership,
)
from src.tools.relations import (
    CreateRelationInput,
    UpdateRelationInput,
    create_work_package_relation,
    update_work_package_relation,
)
from src.tools.users import UpdateMyPreferencesInput
from src.tools.versions import CreateVersionInput, create_version
from src.tools.work_packages import (
    CreateWorkPackageInput,
    UpdateWorkPackageInput,
    create_work_package,
    update_work_package,
)


async def _run(tool, argument, response=None):
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    calls = []

    async def fake_request(method, endpoint, data=None):
        calls.append((method, endpoint, data))
        return {"id": 42, **(response or {})}

    client._request = fake_request  # type: ignore[assignment]
    module = importlib.import_module(tool.__module__)
    with patch.object(module, "get_client", return_value=client):
        text = await tool(argument)
    writes = [c for c in calls if c[0] != "GET" and not c[1].endswith("/form")]
    return text, writes


async def test_create_work_package_sends_the_status():
    _, writes = await _run(
        create_work_package,
        CreateWorkPackageInput(project_id=1, subject="s", type_id=1, status_id=7),
    )
    assert writes[0][2]["_links"]["status"] == {"href": "/api/v3/statuses/7"}


async def test_create_work_package_sends_an_empty_description():
    _, writes = await _run(
        create_work_package,
        CreateWorkPackageInput(project_id=1, subject="s", type_id=1, description=""),
    )
    assert writes[0][2]["description"] == {"raw": ""}


@pytest.mark.parametrize(
    ("tool", "argument", "outcome"),
    [
        (
            create_work_package,
            CreateWorkPackageInput(
                project_id=1, subject="s", type_id=1, custom_fields={"customField2": 1}
            ),
            "was created",
        ),
        (
            update_work_package,
            UpdateWorkPackageInput(
                work_package_id=42, custom_fields={"customField2": 1}
            ),
            "was updated",
        ),
    ],
)
async def test_lost_value_error_says_that_the_write_happened(tool, argument, outcome):
    schema = {"_embedded": {"schema": {"customField2": {"name": "Points"}}}}
    text, writes = await _run(tool, argument, schema)
    assert len(writes) == 1
    assert f"Work package #42 {outcome}" in text
    assert "Failed to" not in text
    assert "✅" not in text


async def test_create_version_sends_the_due_date():
    _, writes = await _run(
        create_version,
        CreateVersionInput(project_id=1, name="v", due_date="2027-02-09"),
    )
    assert writes[0][2]["endDate"] == "2027-02-09"


@pytest.mark.parametrize(
    ("tool", "argument"),
    [
        (
            create_membership,
            CreateMembershipInput(
                project_id=1, user_id=2, role_id=3, notification_message="hi"
            ),
        ),
        (
            update_membership,
            UpdateMembershipInput(membership_id=1, notification_message="hi"),
        ),
    ],
)
async def test_membership_notification_is_sent_as_meta(tool, argument):
    _, writes = await _run(tool, argument)
    assert writes[0][2]["_meta"] == {"notificationMessage": {"raw": "hi"}}
    assert "notificationMessage" not in writes[0][2]


async def test_membership_update_sends_an_empty_role_list():
    _, writes = await _run(
        update_membership,
        UpdateMembershipInput(membership_id=1, role_ids=[], notification_message="hi"),
    )
    assert writes[0][2]["_links"]["roles"] == []


@pytest.mark.parametrize(
    ("model", "fields"),
    [
        (CreateMembershipInput, {"project_id": 1, "user_id": 2, "group_id": 3}),
        (CreateMembershipInput, {"project_id": 1, "role_id": 2, "role_ids": [3]}),
        (UpdateMembershipInput, {"membership_id": 1, "role_id": 2, "role_ids": [3]}),
    ],
)
def test_membership_refuses_two_alternatives_of_one_field(model, fields):
    with pytest.raises(ValidationError, match="not both"):
        model(**fields)


async def test_create_relation_refuses_lag_that_the_type_does_not_support():
    text, writes = await _run(
        create_work_package_relation,
        CreateRelationInput(from_id=1, to_id=2, type="relates", lag=2),
    )
    assert "lag" in text
    assert "✅" not in text
    assert writes == []


async def test_update_relation_refuses_lag_that_the_type_does_not_support():
    text, writes = await _run(
        update_work_package_relation,
        UpdateRelationInput(relation_id=1, lag=2),
        {"type": "relates"},
    )
    assert "lag" in text
    assert "✅" not in text
    assert writes == []


@pytest.mark.parametrize("relation_type", ["follows", "precedes"])
async def test_lag_is_sent_for_scheduling_relations(relation_type):
    _, created = await _run(
        create_work_package_relation,
        CreateRelationInput(from_id=1, to_id=2, type=relation_type, lag=2),
    )
    _, updated = await _run(
        update_work_package_relation,
        UpdateRelationInput(relation_id=1, lag=3),
        {"type": relation_type},
    )
    assert created[0][2]["lag"] == 2
    assert updated[0][2]["lag"] == 3


def test_preferences_do_not_offer_a_field_that_the_api_lacks():
    assert "wants_newsletters" not in UpdateMyPreferencesInput.model_fields
