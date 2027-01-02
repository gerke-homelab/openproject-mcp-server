"""Write tools accept OpenProject's spelling of a value, and report a lost value.

The answers have the form that OpenProject's API representers produce.
"""

import importlib
from unittest.mock import AsyncMock, patch

import pytest
from fake_api import FakeApi
from pydantic import ValidationError
from tool_failure import failure

from src.client import OpenProjectClient, ValueNotStoredError
from src.tools.attachments import UploadAttachmentInput, upload_attachment
from src.tools.documents import UpdateDocumentInput, update_document
from src.tools.memberships import (
    CreateMembershipInput,
    UpdateMembershipInput,
    create_membership,
    update_membership,
)
from src.tools.news import CreateNewsInput, UpdateNewsInput, create_news, update_news
from src.tools.placeholder_users import (
    create_placeholder_user,
    update_placeholder_user,
)
from src.tools.projects import (
    AddSubprojectInput,
    CreateProjectInput,
    UpdateProjectInput,
    add_subproject,
    create_project,
    update_project,
)
from src.tools.queries import star_query, unstar_query
from src.tools.relations import (
    CreateRelationInput,
    UpdateRelationInput,
    create_work_package_relation,
    update_work_package_relation,
)
from src.tools.reminders import create_reminder
from src.tools.storages import CreateFileLinksInput, create_file_links
from src.tools.time_entries import (
    CreateTimeEntryInput,
    UpdateTimeEntryInput,
    create_time_entry,
    update_time_entry,
)
from src.tools.users import (
    CreateUserInput,
    UpdateMyPreferencesInput,
    UpdateUserInput,
    create_user,
    update_my_preferences,
    update_user,
)
from src.tools.versions import (
    CreateVersionInput,
    UpdateVersionInput,
    create_version,
    update_version,
)


def _client(answer):
    client = OpenProjectClient(base_url="https://op.test", api_key="k")

    async def fake_request(method, endpoint, data=None):
        if method == "GET":
            return {"id": 42, "lockVersion": 5, "type": "follows", "active": True}
        return answer

    client._request = fake_request  # type: ignore[method-assign]
    return client


async def _run(tool, arguments, answer):
    module = importlib.import_module(tool.__module__)
    with patch.object(module, "get_client", return_value=_client(answer)):
        return await tool(*arguments)


def _link(path):
    return {"href": f"/api/v3/{path}", "title": "Title"}


def _text(raw):
    return {"format": "markdown", "raw": raw, "html": f"<p>{raw}</p>"}


WRITES = [
    (
        create_version,
        [
            CreateVersionInput(
                project_id=1,
                name="v1",
                description="d",
                start_date="2027-02-01",
                due_date="2027-02-09",
                status="open",
            )
        ],
        {
            "name": "v1",
            "description": _text("d"),
            "startDate": "2027-02-01",
            "endDate": "2027-02-09",
            "status": "open",
            "_links": {"definingProject": _link("projects/1")},
        },
        "Version #42 was created",
    ),
    (
        update_version,
        [UpdateVersionInput(version_id=42, due_date="2027-02-09", status="closed")],
        {"endDate": "2027-02-09", "status": "closed"},
        "Version #42 was updated",
    ),
    (
        create_project,
        [CreateProjectInput(name=" My  site ", identifier="site", parent_id=3)],
        {
            "name": "My site",
            "identifier": "site",
            "_links": {"parent": _link("projects/3")},
        },
        "Project #42 was created",
    ),
    (
        add_subproject,
        [AddSubprojectInput(parent_id=3, name="Site", identifier="site")],
        {
            "name": "Site",
            "identifier": "site",
            "_links": {"parent": _link("projects/3")},
        },
        "Project #42 was created",
    ),
    (
        update_project,
        [UpdateProjectInput(project_id=42, name="My  site", public=True)],
        {"name": "My site", "public": True},
        "Project #42 was updated",
    ),
    (
        create_membership,
        [
            CreateMembershipInput(
                project_id=1, group_id=2, role_ids=[4, 3], notification_message="hi"
            )
        ],
        {
            "_links": {
                "project": _link("projects/1"),
                "principal": _link("groups/2"),
                "roles": [_link("roles/3"), _link("roles/4")],
            }
        },
        "Membership #42 was created",
    ),
    (
        update_membership,
        [UpdateMembershipInput(membership_id=42, role_id=3)],
        {"_links": {"roles": [_link("roles/3")]}},
        "Membership #42 was updated",
    ),
    (
        create_work_package_relation,
        [CreateRelationInput(from_id=1, to_id=2, type="follows", lag=3)],
        {
            "type": "follows",
            "lag": 3,
            "_links": {"to": _link("work_packages/2")},
        },
        "Relation #42 was created",
    ),
    (
        update_work_package_relation,
        [UpdateRelationInput(relation_id=42, lag=2, description="d")],
        {"lag": 2, "description": "d"},
        "Relation #42 was updated",
    ),
    (
        create_news,
        [CreateNewsInput(project_id=1, title="t", summary="s", description="d")],
        {
            "title": "t",
            "summary": "s",
            "description": _text("d"),
            "_links": {"project": _link("projects/1")},
        },
        "News entry #42 was created",
    ),
    (
        update_news,
        [UpdateNewsInput(news_id=42, summary="s")],
        {"summary": "s"},
        "News entry #42 was updated",
    ),
    (
        create_time_entry,
        [
            CreateTimeEntryInput(
                work_package_id=5,
                hours=26.5,
                spent_on="2027-02-01",
                activity_id=3,
                comment="c",
            )
        ],
        {
            "hours": "P1DT2H30M",
            "spentOn": "2027-02-01",
            "comment": _text("c"),
            "_links": {
                "workPackage": _link("work_packages/5"),
                "activity": _link("time_entries/activities/3"),
            },
        },
        "Time entry #42 was created",
    ),
    (
        update_time_entry,
        [UpdateTimeEntryInput(time_entry_id=42, hours=2.3)],
        {"hours": "PT2H17M59S"},
        "Time entry #42 was updated",
    ),
    (
        create_user,
        [
            CreateUserInput(
                login="x ", first_name="X", last_name="Y", email=" x@y.z", password="p"
            )
        ],
        {
            "login": "x",
            "firstName": "X",
            "lastName": "Y",
            "email": "x@y.z",
            "status": "active",
        },
        "User #42 was created",
    ),
    (
        update_user,
        [UpdateUserInput(user_id=42, status="locked", email="x@y.z ")],
        {"status": "locked", "email": "x@y.z"},
        "User #42 was updated",
    ),
    (
        update_my_preferences,
        [UpdateMyPreferencesInput(time_zone="Europe/Berlin", auto_hide_popups=False)],
        {"id": None, "timeZone": "Europe/Berlin", "autoHidePopups": False},
        "The preferences record was updated",
    ),
    (
        create_placeholder_user,
        ["Designer"],
        {"name": "Designer"},
        "Placeholder user #42 was created",
    ),
    (
        update_placeholder_user,
        [42, "Designer"],
        {"name": "Designer"},
        "Placeholder user #42 was updated",
    ),
    (
        update_document,
        [UpdateDocumentInput(document_id=42, title="t", description="d")],
        {"title": "t", "description": _text("d")},
        "Document #42 was updated",
    ),
    (
        create_reminder,
        [5, "2027-02-01T10:00:00+01:00", "n"],
        {"remindAt": "2027-02-01T09:00:00.000Z", "note": "n"},
        "Reminder #42 was created",
    ),
    (star_query, [42], {"starred": True}, "Query #42 was updated"),
    (unstar_query, [42], {"starred": False}, "Query #42 was updated"),
]


def _without(answer, name):
    links = {k: v for k, v in answer.get("_links", {}).items() if k != name}
    return {k: v for k, v in answer.items() if k != name} | {"_links": links}


@pytest.mark.parametrize(("tool", "arguments", "answer", "outcome"), WRITES)
async def test_stored_values_are_a_success(tool, arguments, answer, outcome):
    text = await _run(tool, arguments, {"id": 42, **answer})
    assert "✅" in text
    assert "not store" not in text
    assert "roles that were not sent" not in text


@pytest.mark.parametrize(("tool", "arguments", "answer", "outcome"), WRITES)
async def test_each_lost_value_is_reported(tool, arguments, answer, outcome):
    for name in {*answer, *answer.get("_links", {})} - {"id", "_links"}:
        text = await failure(
            _run(tool, arguments, {"id": 42, **_without(answer, name)})
        )
        assert f"{outcome}, but OpenProject did not store every value" in text
        assert f"{name}: asked for" in text
        assert "✅" not in text
        assert "Failed to" not in text


async def test_admin_flag_that_is_not_stored_is_reported():
    change = [UpdateUserInput(user_id=42, admin=True)]
    text = await failure(_run(update_user, change, {"id": 42, "admin": False}))
    assert "User #42 was updated, but OpenProject did not store every value" in text
    assert "admin: asked for True, stored False" in text


NEW_USER = {"login": "x", "first_name": "X", "last_name": "Y", "email": "x@y.z"}
STORED_USER = {
    "login": "x",
    "firstName": "X",
    "lastName": "Y",
    "email": "x@y.z",
    "status": "active",
}
NEW_PROJECT = {"name": "P", "identifier": "p", "description": "d", "parent_id": 3}
STORED_PROJECT = {
    "name": "P",
    "identifier": "p",
    "_links": {"parent": _link("projects/3")},
}


@pytest.mark.parametrize(
    ("tool", "change", "answer", "name"),
    [
        (create_user, CreateUserInput(**NEW_USER, admin=False), STORED_USER, "admin"),
        (update_user, UpdateUserInput(user_id=42, admin=False), {}, "admin"),
        (
            create_project,
            CreateProjectInput(**NEW_PROJECT),
            STORED_PROJECT,
            "description",
        ),
        (
            create_project,
            CreateProjectInput(
                **NEW_PROJECT, status="finished", status_explanation="e"
            ),
            STORED_PROJECT,
            "description, statusExplanation, status",
        ),
        (
            update_project,
            UpdateProjectInput(project_id=42, status=None),
            {},
            "status",
        ),
        (
            add_subproject,
            AddSubprojectInput(**NEW_PROJECT),
            STORED_PROJECT,
            "description",
        ),
        (
            update_project,
            UpdateProjectInput(project_id=42, description="d"),
            {},
            "description",
        ),
    ],
)
async def test_field_that_the_user_cannot_see_is_unknown(tool, change, answer, name):
    text = await _run(tool, [change], {"id": 42, **answer})
    assert "✅" in text
    assert f"{name} could not be checked, because OpenProject does not show it" in text
    assert "**Admin**" not in text
    assert "**Status**: not set" not in text


async def test_new_user_without_an_admin_value_gets_no_note_about_it():
    text = await _run(
        create_user, [CreateUserInput(**NEW_USER)], {"id": 42, **STORED_USER}
    )
    assert "✅" in text
    assert "admin" not in text


@pytest.mark.parametrize(
    ("tool", "change"),
    [
        (create_user, CreateUserInput(**NEW_USER)),
        (update_user, UpdateUserInput(user_id=403, status="active")),
    ],
)
async def test_lost_value_of_user_403_is_not_a_missing_permission(tool, change):
    text = await failure(
        _run(tool, [change], {"id": 403, **STORED_USER, "status": "registered"})
    )
    assert "User #403 was" in text
    assert "status: asked for 'active', stored 'registered'" in text
    assert "administrator privileges" not in text


async def test_error_names_also_the_values_that_could_not_be_checked():
    change = [UpdateUserInput(user_id=42, status="locked", admin=False)]
    text = await failure(_run(update_user, change, {"id": 42, "status": "active"}))
    assert "status: asked for 'locked', stored 'active'" in text
    assert "admin could not be checked" in text


async def test_password_is_not_in_the_error():
    with pytest.raises(ValueNotStoredError) as error:
        await _client({"id": 42}).create_user(
            {
                "login": "x",
                "first_name": "X",
                "last_name": "Y",
                "email": "x@y.z",
                "password": "hunter2",
            }
        )
    assert "login" in str(error.value)
    assert "password" not in str(error.value)


@pytest.mark.parametrize(
    ("hours", "stored", "is_same"),
    [
        ("2.5", "PT2H30M", True),
        ("0.25", "PT15M", True),
        ("193", "P8DT1H", True),
        ("2.5", "PT2H", False),
        ("2.5", "PT2H30M5S", False),
        ("2.5", "150", False),
    ],
)
async def test_hours_are_compared_as_a_duration(hours, stored, is_same):
    update = _client({"id": 42, "hours": stored}).update_time_entry(
        42, {"hours": hours}
    )
    if is_same:
        await update
    else:
        with pytest.raises(ValueNotStoredError, match="hours: asked for"):
            await update


@pytest.mark.parametrize(
    "remind_at",
    [
        "2027-02-01T09:00:00Z",
        "2027-02-01T10:00:00.25+01:00",
        "2027-02-01T09:00",
        "20270201T090000Z",
    ],
)
async def test_reminder_time_is_compared_as_a_moment(remind_at):
    answer = {"id": 42, "remindAt": "2027-02-01T09:00:00.000Z"}
    await _client(answer).create_reminder(5, remind_at)


@pytest.mark.parametrize("stored", ["2027-02-01T10:00:00.000Z", "tomorrow"])
async def test_other_reminder_time_is_reported(stored):
    with pytest.raises(ValueNotStoredError, match="remindAt: asked for"):
        await _client({"id": 42, "remindAt": stored}).create_reminder(
            5, "2027-02-01T09:00:00Z"
        )


async def test_blank_news_description_is_sent_as_openproject_stores_it():
    answer = {"id": 42, "description": {"raw": ""}}
    await _client(answer).create_news({"description": " \n"})
    await _client(answer).update_news(42, {"description": " \n"})
    with pytest.raises(ValueNotStoredError, match="description: asked for ' d '"):
        await _client(answer).update_news(42, {"description": " d "})


async def test_invisible_characters_are_removed_as_openproject_does():
    api = FakeApi(projects__5={"lockVersion": 1}, documents__7={"title": "t"})
    await api.client.create_project({"name": "a  b", "identifier": "\u200bsi\x00te"})
    await api.client.update_project(5, {"identifier": "\u200bsi\x00te"})
    await api.client.update_document(7, {"title": "My\u200d title"})
    project, changed_project, document = [data for _, _, data in api.writes]
    assert project == {"name": "a b", "identifier": "site"}
    assert changed_project["identifier"] == "site"
    assert document == {"title": "My title"}


async def test_login_and_email_lose_only_the_spaces_at_the_ends():
    api = FakeApi()
    await api.client.create_user(
        {**NEW_USER, "login": " a\tb ", "email": "x\u200b@y.z "}
    )
    user = api.writes[0][2]
    assert (user["login"], user["email"]) == ("a\tb", "x\u200b@y.z")


@pytest.mark.parametrize(
    ("change", "answer", "is_note_expected"),
    [
        ({"description": "d"}, {"contentBinary": "AAE="}, True),
        ({"description": "d"}, {"contentBinary": None}, False),
        ({"description": "d"}, {}, False),
        ({"title": "t"}, {"contentBinary": "AAE="}, False),
    ],
)
async def test_description_that_the_page_does_not_show_gets_a_note(
    change, answer, is_note_expected
):
    change_of_7 = UpdateDocumentInput(document_id=7, **change)
    text = await _run(
        update_document,
        [change_of_7],
        {"id": 7, "title": "t", "description": _text("d"), **answer},
    )
    assert "✅" in text
    assert ("collaborative editor, not this description" in text) is is_note_expected


@pytest.mark.parametrize("time_zone", ["", " "])
def test_empty_time_zone_is_refused_with_what_to_send(time_zone):
    with pytest.raises(ValidationError, match=r"Send an IANA name.*or omit it"):
        UpdateMyPreferencesInput(time_zone=time_zone)


async def test_date_is_compared_as_a_day():
    answer = {"id": 42, "endDate": "2027-02-09", "spentOn": "2027-02-09"}
    await _client(answer).update_version(42, {"due_date": "20270209"})
    await _client(answer).update_time_entry(42, {"spent_on": "20270209"})


async def test_hint_about_scheduling_is_only_for_work_packages():
    change = [UpdateVersionInput(version_id=42, start_date="2027-02-09")]
    text = await failure(
        _run(update_version, change, {"id": 42, "startDate": "2027-02-08"})
    )
    assert "startDate: asked for '2027-02-09', stored '2027-02-08'" in text
    assert "scheduled" not in text


async def test_file_that_is_cut_is_reported():
    client = _client({})
    client._upload_request = AsyncMock(return_value={"id": 7, "fileSize": 3})
    with patch("src.tools.attachments.get_client", return_value=client):
        text = await failure(
            upload_attachment(
                UploadAttachmentInput(
                    container_type="work_packages",
                    container_id=5,
                    file_content_base64="aGVsbG8=",
                    filename="a.txt",
                )
            )
        )
    assert "Attachment #7 was uploaded, but OpenProject did not store every" in text
    assert "fileSize: asked for 5, stored 3" in text
    assert "Delete the attachment and upload it again." in text
    assert "Do not repeat the call" not in text


def _relation(relation_type, from_id, to_id):
    return {
        "id": 42,
        "type": relation_type,
        "_links": {
            "from": _link(f"work_packages/{from_id}"),
            "to": _link(f"work_packages/{to_id}"),
        },
    }


REVERSED = [
    ("precedes", "follows"),
    ("blocked", "blocks"),
    ("duplicated", "duplicates"),
    ("partof", "includes"),
    ("required", "requires"),
]


@pytest.mark.parametrize(("sent", "stored"), REVERSED)
async def test_relation_that_openproject_turns_around_is_stored(sent, stored):
    relation = {"from_id": 1, "to_id": 2, "type": sent}
    await _client(_relation(stored, 2, 1)).create_work_package_relation(relation)


@pytest.mark.parametrize(("sent", "stored"), REVERSED)
async def test_lost_relation_type_is_reported_in_the_sent_direction(sent, stored):
    relation = {"from_id": 1, "to_id": 2, "type": sent}
    message = f"type: asked for '{sent}', stored '{stored}'"
    with pytest.raises(ValueNotStoredError, match=message):
        await _client(_relation(stored, 1, 2)).create_work_package_relation(relation)


async def test_other_target_of_a_reversed_relation_is_reported_as_the_target():
    relation = {"from_id": 1, "to_id": 2, "type": "precedes"}
    with pytest.raises(ValueNotStoredError, match=r"to: asked for id 2, stored .*id 9"):
        await _client(_relation("follows", 9, 1)).create_work_package_relation(relation)


UPDATE = (update_membership, UpdateMembershipInput(membership_id=42, role_ids=[4, 3]))
CREATE = (
    create_membership,
    CreateMembershipInput(project_id=1, group_id=2, role_ids=[4, 3]),
)


async def _set_roles(write, *stored):
    links = {
        "project": _link("projects/1"),
        "principal": _link("groups/2"),
        "roles": [_link(f"roles/{role}") for role in stored],
    }
    tool, change = write
    return await _run(tool, [change], {"id": 42, "_links": links})


@pytest.mark.parametrize("write", [CREATE, UPDATE])
async def test_role_that_is_missing_is_reported(write):
    text = await failure(_set_roles(write, 3, 5))
    assert "but OpenProject did not store every value" in text
    assert "roles: asked for id 4, id 3, stored 'Title' (id 3), 'Title' (id 5)" in text


@pytest.mark.parametrize("write", [CREATE, UPDATE])
async def test_role_that_was_not_sent_is_a_note(write):
    text = await _set_roles(write, 3, 4, 5)
    assert "✅" in text
    assert "not store" not in text
    assert "roles that were not sent, for example from a group: 'Title' (id 5)" in text


def _files_answer(*origin_data):
    return {
        "_type": "Collection",
        "_embedded": {"elements": [{"id": 9, "originData": o} for o in origin_data]},
    }


FILE = {
    "originId": "5503",
    "name": "logo.png",
    "mimeType": "image/png",
    "createdAt": "2026-12-19T09:42:10Z",
    "lastModifiedAt": "2026-12-20T15:00:13.987+01:00",
}
STORED_FILE = {
    "id": "5503",
    "name": "logo.png",
    "mimeType": "image/png",
    "createdAt": "2026-12-19T09:42:10.000Z",
    "lastModifiedAt": "2026-12-20T14:00:13.987Z",
    "createdByName": None,
}


def _links(*files):
    return [CreateFileLinksInput(work_package_id=5, storage_id=1, files=[*files])]


async def test_file_data_is_sent_where_openproject_reads_it():
    client = _client(None)
    client._request = AsyncMock(return_value=_files_answer(STORED_FILE))
    with patch("src.tools.storages.get_client", return_value=client):
        text = await create_file_links(*_links(FILE))
    assert text == "✅ Work package #5 has links to 1 file(s) of this call."
    (method, endpoint, payload), _ = client._request.call_args
    assert (method, endpoint) == ("POST", "/work_packages/5/file_links")
    origin_data = {k: v for k, v in FILE.items() if k != "originId"}
    assert payload["_embedded"]["elements"] == [
        {
            "originData": {"id": "5503", **origin_data},
            "_links": {"storage": {"href": "/api/v3/storages/1"}},
        }
    ]


async def test_old_data_of_a_file_that_was_linked_already_is_a_note():
    stored = _files_answer(
        STORED_FILE, {"id": "404", "name": "old.txt", "mimeType": None}
    )
    text = await _run(
        create_file_links,
        _links(FILE, {"originId": "404", "name": "new.txt"}),
        stored,
    )
    assert text.startswith("✅ Work package #5 has links to 2 file(s) of this call.")
    assert "other data than the call sent: name of file 404: 'old.txt'." in text
    assert "reads the data from the storage again" in text
    assert "5503" not in text
    assert "delete" not in text


async def test_file_that_was_not_linked_is_reported():
    text = await failure(
        _run(
            create_file_links,
            _links(FILE, {"originId": "404", "name": "new.txt"}),
            _files_answer(STORED_FILE),
        )
    )
    assert "id of file 404: asked for '404', stored nothing" in text
    assert "link only the files that are missing" in text
    assert "5503" not in text


async def test_answer_without_the_files_is_not_a_failed_write():
    text = await failure(_run(create_file_links, _links(FILE), {"_type": "Collection"}))
    assert "The list of file links was saved, but OpenProject did not store" in text
    assert "id of file 5503: asked for '5503', stored nothing" in text
    assert "Failed to" not in text


@pytest.mark.parametrize(
    "file",
    [{"name": "a.txt"}, {"originId": "1"}, {**FILE, "fileSize": 5}],
)
def test_file_data_that_openproject_refuses_or_drops_is_refused(file):
    with pytest.raises(ValidationError):
        _links(file)
