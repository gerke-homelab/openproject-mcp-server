"""Each client write sends the right request body to the right endpoint."""

import pytest
from fake_api import REFUSAL, FakeApi


def _href(path):
    return {"href": f"/api/v3/{path}"}


CREATES = [
    pytest.param(
        "create_project",
        (
            {
                "name": "Site",
                "identifier": "site",
                "description": "Text",
                "public": False,
                "parent_id": 3,
            },
        ),
        "/projects",
        {
            "name": "Site",
            "identifier": "site",
            "description": {"raw": "Text"},
            "public": False,
            "_links": {"parent": _href("projects/3")},
        },
        id="project",
    ),
    pytest.param(
        "create_membership",
        ({"project_id": 3, "user_id": 7, "role_ids": [1, 2]},),
        "/memberships",
        {
            "_links": {
                "project": _href("projects/3"),
                "principal": _href("users/7"),
                "roles": [_href("roles/1"), _href("roles/2")],
            }
        },
        id="user-membership",
    ),
    pytest.param(
        "create_membership",
        (
            {
                "project_id": 3,
                "group_id": 8,
                "role_id": 1,
            },
        ),
        "/memberships",
        {
            "_links": {
                "project": _href("projects/3"),
                "principal": _href("groups/8"),
                "roles": [_href("roles/1")],
            },
        },
        id="group-membership",
    ),
    pytest.param(
        "create_time_entry",
        (
            {
                "work_package_id": 5,
                "hours": 2.5,
                "spent_on": "2030-01-15",
                "comment": "Work",
                "activity_id": 1,
            },
        ),
        "/time_entries",
        {
            "hours": "PT2.5H",
            "spentOn": "2030-01-15",
            "comment": {"raw": "Work"},
            "_links": {
                "workPackage": _href("work_packages/5"),
                "activity": _href("time_entries/activities/1"),
            },
        },
        id="time-entry",
    ),
    pytest.param(
        "create_version",
        (
            3,
            {
                "name": "1.0",
                "description": "Text",
                "start_date": "2030-01-01",
                "status": "open",
            },
        ),
        "/versions",
        {
            "name": "1.0",
            "description": {"raw": "Text"},
            "startDate": "2030-01-01",
            "status": "open",
            "_links": {"definingProject": _href("projects/3")},
        },
        id="version",
    ),
    pytest.param(
        "create_work_package_relation",
        ({"from_id": 5, "to_id": 6, "type": "follows", "lag": 2, "description": "D"},),
        "/work_packages/5/relations",
        {
            "type": "follows",
            "lag": 2,
            "description": "D",
            "_links": {"to": _href("work_packages/6")},
        },
        id="relation",
    ),
    pytest.param(
        "add_work_package_comment",
        (5, "Private", True),
        "/work_packages/5/activities",
        {"comment": {"format": "markdown", "raw": "Private"}, "internal": True},
        id="internal-comment",
    ),
]


@pytest.mark.parametrize(("method", "args", "endpoint", "body"), CREATES)
async def test_create_sends_every_given_value(method, args, endpoint, body):
    api = FakeApi()

    await getattr(api.client, method)(*args)

    assert api.writes == [("POST", endpoint, body)]


UPDATES = [
    pytest.param(
        "update_project",
        "projects__5",
        {
            "name": "New",
            "identifier": "new",
            "description": "Text",
            "public": True,
            "parent_id": 3,
        },
        {
            "name": "New",
            "identifier": "new",
            "description": {"raw": "Text"},
            "public": True,
            "_links": {"parent": _href("projects/3")},
            "lockVersion": 42,
        },
        id="project",
    ),
    pytest.param(
        "update_membership",
        "memberships__5",
        {"role_ids": [1, 2]},
        {
            "_links": {"roles": [_href("roles/1"), _href("roles/2")]},
        },
        id="membership",
    ),
    pytest.param(
        "update_time_entry",
        "time_entries__5",
        {
            "hours": "1.5",
            "spent_on": "2030-01-15",
            "comment": "Work",
            "activity_id": 2,
        },
        {
            "hours": "PT1.5H",
            "spentOn": "2030-01-15",
            "comment": {"raw": "Work"},
            "_links": {"activity": _href("time_entries/activities/2")},
        },
        id="time-entry",
    ),
    pytest.param(
        "update_work_package_relation",
        "relations__5",
        {"lag": 3, "description": "D"},
        {"lag": 3, "description": "D", "lockVersion": 42},
        id="relation",
    ),
    pytest.param(
        "update_user",
        "users__5",
        {"first_name": "A", "last_name": "B", "email": "a@example.com"},
        {"firstName": "A", "lastName": "B", "email": "a@example.com"},
        id="user",
    ),
    pytest.param(
        "update_version",
        "versions__5",
        {"name": "2.0", "due_date": "2030-02-01", "status": "closed"},
        {"name": "2.0", "endDate": "2030-02-01", "status": "closed"},
        id="version",
    ),
]


@pytest.mark.parametrize(("method", "resource", "data", "body"), UPDATES)
async def test_update_sends_the_changes_and_only_a_lock_version_that_it_read(
    method, resource, data, body
):
    api = FakeApi(**{resource: {"id": 5, "type": "follows", "lockVersion": 42}})

    await getattr(api.client, method)(5, data)

    endpoint = f"/{resource.replace('__', '/')}"
    assert api.writes == [("PATCH", endpoint, body)]


async def test_work_package_update_sends_only_the_changed_fields():
    api = FakeApi(
        work_packages__5={"id": 5, "lockVersion": 42, "subject": "Old", "_links": {}}
    )

    await api.client.update_work_package(
        5, {"subject": "New", "priority_id": 8, "parent_id": 9, "dueDate": "2030-02-01"}
    )

    patches = [body for method, _, body in api.writes if method == "PATCH"]
    assert patches == [
        {
            "lockVersion": 42,
            "subject": "New",
            "dueDate": "2030-02-01",
            "_links": {
                "priority": _href("priorities/8"),
                "parent": _href("work_packages/9"),
            },
        }
    ]


async def test_work_package_update_can_remove_the_parent():
    api = FakeApi(work_packages__5={"id": 5, "lockVersion": 42, "_links": {}})

    await api.client.update_work_package(5, {"parent_id": None})

    patches = [body for method, _, body in api.writes if method == "PATCH"]
    assert patches == [{"lockVersion": 42, "_links": {"parent": {"href": None}}}]


DELETES = [
    ("delete_project", "/projects/5"),
    ("delete_membership", "/memberships/5"),
    ("delete_time_entry", "/time_entries/5"),
    ("delete_version", "/versions/5"),
    ("delete_work_package", "/work_packages/5"),
    ("delete_work_package_relation", "/relations/5"),
    ("delete_news", "/news/5"),
    ("delete_placeholder_user", "/placeholder_users/5"),
    ("delete_file_link", "/file_links/5"),
]


@pytest.mark.parametrize(("method", "endpoint"), DELETES)
async def test_delete_targets_only_the_named_resource(method, endpoint):
    api = FakeApi()

    assert await getattr(api.client, method)(5) is True
    assert api.writes == [("DELETE", endpoint, None)]


@pytest.mark.parametrize(("method", "endpoint"), DELETES)
async def test_refused_delete_raises(method, endpoint):
    api = FakeApi()
    api.refused_method = "DELETE"

    with pytest.raises(Exception, match=REFUSAL):
        await getattr(api.client, method)(5)


async def test_document_is_sent_as_plain_text_without_a_lock_version():
    api = FakeApi(documents__7={"title": "t"})
    await api.client.update_document(7, {"title": "n", "description": "d"})
    assert api.writes == [("PATCH", "/documents/7", {"title": "n", "description": "d"})]
