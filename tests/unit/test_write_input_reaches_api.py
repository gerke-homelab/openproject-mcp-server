"""Write tools must send each accepted field, or refuse it before the write.

These tests use the real client below the tool and fake only the HTTP layer, so
that a key-name mismatch between a tool and the client is visible.
"""

import importlib
from unittest.mock import patch

import pytest
from pydantic import ValidationError
from tool_failure import failure

from src.client import OpenProjectClient
from src.tools.memberships import (
    CreateMembershipInput,
    UpdateMembershipInput,
    create_membership,
    update_membership,
)
from src.tools.projects import (
    AddSubprojectInput,
    CreateProjectInput,
    UpdateProjectInput,
    add_subproject,
    create_project,
    get_project,
    get_subprojects,
    list_projects,
    update_project,
)
from src.tools.relations import (
    CreateRelationInput,
    UpdateRelationInput,
    create_work_package_relation,
    update_work_package_relation,
)
from src.tools.users import (
    UpdateMyPreferencesInput,
    get_my_preferences,
    update_my_preferences,
)
from src.tools.versions import CreateVersionInput, create_version
from src.tools.work_packages import (
    CreateWorkPackageInput,
    UpdateWorkPackageInput,
    create_work_package,
    update_work_package,
)


async def _run(tool, argument, response=None, *, fails=False, **options):
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    calls = []

    async def fake_request(method, endpoint, data=None):
        calls.append((method, endpoint, data))
        return {"id": 42, **(response or {})}

    client._request = fake_request  # type: ignore[assignment]
    module = importlib.import_module(tool.__module__)
    with patch.object(module, "get_client", return_value=client):
        call = tool(argument, **options)
        text = await (failure(call) if fails else call)
    writes = [c for c in calls if c[0] != "GET" and not c[1].endswith("/form")]
    return text, writes


def _links(**paths):
    return {name: {"href": f"/api/v3/{path}"} for name, path in paths.items()}


def _stored_work_package(**paths):
    return {
        "subject": "s",
        "_links": _links(project="projects/1", type="types/1", **paths),
    }


async def test_create_work_package_sends_the_status():
    _, writes = await _run(
        create_work_package,
        CreateWorkPackageInput(project_id=1, subject="s", type_id=1, status_id=7),
        _stored_work_package(status="statuses/7"),
    )
    assert writes[0][2]["_links"]["status"] == {"href": "/api/v3/statuses/7"}


async def test_create_work_package_sends_an_empty_description():
    _, writes = await _run(
        create_work_package,
        CreateWorkPackageInput(project_id=1, subject="s", type_id=1, description=""),
        {**_stored_work_package(), "description": {"raw": ""}},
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
    text, writes = await _run(tool, argument, schema, fails=True)
    assert len(writes) == 1
    assert f"Work package #42 {outcome}" in text
    assert "Failed to" not in text
    assert "✅" not in text


async def test_create_version_sends_the_due_date():
    _, writes = await _run(
        create_version,
        CreateVersionInput(project_id=1, name="v", due_date="2027-02-09"),
        {
            "name": "v",
            "endDate": "2027-02-09",
            "_links": _links(definingProject="projects/1"),
        },
    )
    assert writes[0][2]["endDate"] == "2027-02-09"


@pytest.mark.parametrize(
    ("tool", "argument", "stored"),
    [
        (
            create_membership,
            CreateMembershipInput(
                project_id=1, user_id=2, role_id=3, notification_message="hi"
            ),
            {
                "_links": {
                    **_links(project="projects/1", principal="users/2"),
                    "roles": [{"href": "/api/v3/roles/3"}],
                }
            },
        ),
        (
            update_membership,
            UpdateMembershipInput(membership_id=1, notification_message="hi"),
            {},
        ),
    ],
)
async def test_membership_notification_is_sent_as_meta(tool, argument, stored):
    _, writes = await _run(tool, argument, stored)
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
        fails=True,
    )
    assert "lag" in text
    assert "✅" not in text
    assert writes == []


async def test_update_relation_refuses_lag_that_the_type_does_not_support():
    text, writes = await _run(
        update_work_package_relation,
        UpdateRelationInput(relation_id=1, lag=2),
        {"type": "relates"},
        fails=True,
    )
    assert "lag" in text
    assert "✅" not in text
    assert writes == []


@pytest.mark.parametrize("relation_type", ["follows", "precedes"])
async def test_lag_is_sent_for_scheduling_relations(relation_type):
    _, created = await _run(
        create_work_package_relation,
        CreateRelationInput(from_id=1, to_id=2, type=relation_type, lag=2),
        {"type": relation_type, "lag": 2, "_links": _links(to="work_packages/2")},
    )
    _, updated = await _run(
        update_work_package_relation,
        UpdateRelationInput(relation_id=1, lag=3),
        {"type": relation_type, "lag": 3},
    )
    assert created[0][2]["lag"] == 2
    assert updated[0][2]["lag"] == 3


@pytest.mark.parametrize("field", ["wants_newsletters", "comment_sort_descending"])
def test_preferences_do_not_offer_a_field_that_the_api_does_not_store(field):
    assert field not in UpdateMyPreferencesInput.model_fields


PROJECT_WRITES = [
    (create_project, CreateProjectInput, {"name": "p", "identifier": "p"}),
    (update_project, UpdateProjectInput, {"project_id": 42}),
]


@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_WRITES)
async def test_project_status_is_sent_as_a_link(tool, model, required):
    argument = model(**required, status="at_risk", status_explanation="late")
    link = {"href": "/api/v3/project_statuses/at_risk", "title": "At risk"}
    text, writes = await _run(
        tool,
        argument,
        {
            "name": "p",
            "identifier": "p",
            "statusExplanation": {"raw": "late"},
            "_links": {"status": link},
        },
    )
    payload = writes[0][2]
    assert payload["_links"]["status"] == {"href": link["href"]}
    assert payload["statusExplanation"] == {"raw": "late"}
    assert "status" not in payload
    assert "✅" in text
    assert "**Status**: At risk" in text


@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_WRITES)
def test_unknown_project_status_is_refused_with_the_valid_values(tool, model, required):
    with pytest.raises(ValidationError) as error:
        model(**required, status="active")
    for status in (
        "on_track",
        "at_risk",
        "off_track",
        "not_started",
        "finished",
        "discontinued",
    ):
        assert status in str(error.value)


async def test_null_clears_the_optional_fields_of_a_project():
    text, writes = await _run(
        update_project,
        UpdateProjectInput(
            project_id=42,
            status=None,
            status_explanation=None,
            description=None,
            parent_id=None,
        ),
        {"_links": {"status": {"href": None}, "parent": {"href": None}}},
    )
    assert writes[0][2] == {
        "lockVersion": 0,
        "description": {"raw": None},
        "statusExplanation": {"raw": None},
        "_links": {"status": {"href": None}, "parent": {"href": None}},
    }
    assert "✅" in text


@pytest.mark.parametrize("field", ["name", "identifier", "public"])
def test_null_is_refused_for_a_project_field_that_cannot_be_cleared(field):
    with pytest.raises(ValidationError, match=f"{field} cannot be null"):
        UpdateProjectInput(project_id=42, **{field: None})


def test_update_project_schema_does_not_offer_null_as_a_default():
    for name, prop in UpdateProjectInput.model_json_schema()["properties"].items():
        assert prop.get("default", ...) is not None, name


@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_WRITES)
async def test_project_value_that_is_not_stored_is_an_error(tool, model, required):
    text, writes = await _run(
        tool,
        model(**required, status="finished", public=True),
        {
            "name": "p",
            "identifier": "p",
            "public": False,
            "_links": {"status": {"href": None}},
        },
        fails=True,
    )
    assert len(writes) == 1
    assert "Project #42 was" in text
    assert "status: asked for id finished, stored nothing" in text
    assert "public: asked for True, stored False" in text
    assert "Failed to" not in text
    assert "✅" not in text


@pytest.mark.parametrize(
    ("link", "shown"),
    [
        (
            {"href": "/api/v3/project_statuses/on_track", "title": "On track"},
            "On track",
        ),
        ({"href": None}, "not set"),
        (None, "not visible to this user"),
    ],
)
async def test_read_tools_show_the_project_status(link, shown):
    project = {
        "id": 42,
        "name": "p",
        "active": True,
        "statusExplanation": {"raw": "all good"},
        "_links": {"status": link} if link else {},
    }
    listing = {"_embedded": {"elements": [project]}}
    detail, _ = await _run(get_project, 42, project)
    children, _ = await _run(get_subprojects, 42, listing)
    flat, _ = await _run(list_projects, True, listing)
    with_tree, _ = await _run(list_projects, True, listing, show_hierarchy=True)
    assert f"**Status**: {shown}" in detail
    assert "all good" in detail
    for text in (children, flat, with_tree):
        assert f"Status: {shown}" in text
        assert "Active: Yes" in text
    assert "**Active**: Yes" in detail


async def test_pause_reminders_is_sent_as_an_object():
    stored = {"enabled": True, "firstDay": "2035-01-01", "lastDay": "2035-01-02"}
    text, writes = await _run(
        update_my_preferences,
        UpdateMyPreferencesInput(
            pause_reminders={
                "enabled": True,
                "first_day": "2035-01-01",
                "last_day": "2035-01-02",
            }
        ),
        {"pauseReminders": stored},
    )
    assert writes[0][2] == {"pauseReminders": stored}
    assert "Paused from 2035-01-01 to 2035-01-02" in text


@pytest.mark.parametrize(
    "days",
    [
        {},
        {"firstDay": None, "lastDay": None},
        {"firstDay": "2035-01-01", "lastDay": "2035-01-02"},
    ],
)
async def test_end_of_the_reminder_pause_needs_no_dates(days):
    text, writes = await _run(
        update_my_preferences,
        UpdateMyPreferencesInput(pause_reminders={"enabled": False}),
        {"pauseReminders": {"enabled": False, **days}},
    )
    assert writes[0][2] == {"pauseReminders": {"enabled": False}}
    assert "✅" in text
    assert "Paused" not in text


@pytest.mark.parametrize(
    "pause",
    [
        True,
        {"enabled": True},
        {"enabled": True, "first_day": "2035-01-01"},
        {"enabled": False, "first_day": "2035-01-01"},
        {"enabled": False, "last_day": "2035-01-01"},
        {"enabled": True, "first_day": "2035-01-02", "last_day": "2035-01-01"},
        {"enabled": True, "first_day": "soon", "last_day": "later"},
    ],
)
def test_invalid_reminder_pause_is_refused(pause):
    with pytest.raises(ValidationError):
        UpdateMyPreferencesInput(pause_reminders=pause)


@pytest.mark.parametrize(
    ("pause", "shown"),
    [
        ({"enabled": False}, False),
        ({"enabled": True, "firstDay": "2035-01-01", "lastDay": "2035-01-02"}, True),
    ],
)
async def test_read_tool_shows_only_an_enabled_reminder_pause(pause, shown):
    client = OpenProjectClient(base_url="https://op.test", api_key="k")

    async def fake_request(method, endpoint, data=None):
        return {"pauseReminders": pause}

    client._request = fake_request  # type: ignore[assignment]
    with patch("src.tools.users.get_client", return_value=client):
        text = await get_my_preferences()
    assert ("Paused from 2035-01-01 to 2035-01-02" in text) is shown
    assert ("Paused" in text) is shown


@pytest.mark.parametrize(
    ("fields", "sent"),
    [
        ({"time_zone": "Europe/Berlin"}, {"timeZone": "Europe/Berlin"}),
        ({"warn_on_leaving_unsaved": False}, {"warnOnLeavingUnsaved": False}),
        ({"auto_hide_popups": False}, {"autoHidePopups": False}),
    ],
)
async def test_preference_is_sent_under_its_api_name(fields, sent):
    text, writes = await _run(
        update_my_preferences, UpdateMyPreferencesInput(**fields), sent
    )
    assert writes == [("PATCH", "/users/me/preferences", sent)]
    assert "✅" in text


@pytest.mark.parametrize(
    "stored",
    [
        {"enabled": False, "firstDay": "2035-01-01", "lastDay": "2035-01-02"},
        {"enabled": True, "firstDay": "2035-01-01", "lastDay": "2035-01-03"},
        {"enabled": True, "firstDay": "2035-01-01"},
    ],
)
async def test_reminder_pause_that_is_not_stored_is_an_error(stored):
    pause = {"enabled": True, "first_day": "2035-01-01", "last_day": "2035-01-02"}
    text, _ = await _run(
        update_my_preferences,
        UpdateMyPreferencesInput(pause_reminders=pause),
        {"pauseReminders": stored},
        fails=True,
    )
    assert "pauseReminders: asked for" in text
    assert "✅" not in text


async def test_preference_that_is_not_stored_is_an_error():
    text, _ = await _run(
        update_my_preferences,
        UpdateMyPreferencesInput(auto_hide_popups=True),
        {"id": None, "autoHidePopups": False},
        fails=True,
    )
    assert "autoHidePopups: asked for True, stored False" in text
    assert "#None" not in text
    assert "Failed to" not in text
    assert "✅" not in text


async def test_empty_preferences_update_is_refused_before_the_write():
    text, writes = await _run(
        update_my_preferences, UpdateMyPreferencesInput(), fails=True
    )
    assert "No fields provided" in text
    assert writes == []


def test_empty_time_zone_is_refused():
    with pytest.raises(ValidationError):
        UpdateMyPreferencesInput(time_zone="")


PROJECT_INPUTS = [
    (create_project, CreateProjectInput, {"name": "p", "identifier": "p"}),
    (add_subproject, AddSubprojectInput, {"name": "p", "identifier": "p"}),
    (update_project, UpdateProjectInput, {"project_id": 42}),
]


@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_INPUTS)
async def test_project_parent_is_sent_as_a_project_link(tool, model, required):
    stored = {"active": True, "name": "p", "identifier": "p"}
    _, writes = await _run(
        tool,
        model(**required, parent_id=7),
        {**stored, "_links": _links(parent="projects/7")},
    )
    assert writes[0][2]["_links"]["parent"] == {"href": "/api/v3/projects/7"}


async def test_subproject_value_that_is_not_stored_is_an_error():
    text, writes = await _run(
        add_subproject,
        AddSubprojectInput(parent_id=7, name="p", identifier="p", public=True),
        {"active": True, "name": "p", "identifier": "p", "public": False},
        fails=True,
    )
    assert len(writes) == 1
    assert "Project #42 was created" in text
    assert "public: asked for True, stored False" in text
    assert "Failed to" not in text


@pytest.mark.parametrize(
    ("stored", "success"), [("late\n\n *why* ", True), ("old text", False)]
)
@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_WRITES)
async def test_status_explanation_is_compared_by_its_raw_text(
    tool, model, required, stored, success
):
    explanation = {"format": "markdown", "raw": stored, "html": "<p>x</p>"}
    text, _ = await _run(
        tool,
        model(**required, status_explanation="late\n\n *why* "),
        {"name": "p", "identifier": "p", "statusExplanation": explanation},
        fails=not success,
    )
    assert ("✅" in text) is success
    assert ("statusExplanation: asked for" in text) is not success


@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_WRITES)
async def test_project_name_is_sent_as_the_api_stores_it(tool, model, required):
    text, writes = await _run(
        tool,
        model(**{**required, "name": "  my \t project "}),
        {"name": "my project", "identifier": "p"},
    )
    assert writes[0][2]["name"] == "my project"
    assert "✅" in text


@pytest.mark.parametrize("identifier", ["a\u200bb", "a b", "a\n", "a.b", "\u00e9"])
@pytest.mark.parametrize(("tool", "model", "required"), PROJECT_INPUTS)
def test_invalid_project_identifier_is_refused(tool, model, required, identifier):
    fields = {"parent_id": 7, **required, "identifier": identifier}
    with pytest.raises(ValidationError, match="identifier"):
        model(**fields)


@pytest.mark.parametrize("identifier", ["my-project_1", "PROJ_1"])
def test_classic_and_semantic_project_identifiers_are_accepted(identifier):
    assert UpdateProjectInput(project_id=1, identifier=identifier)
