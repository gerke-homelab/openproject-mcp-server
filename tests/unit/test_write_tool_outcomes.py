"""A write tool reports success only when the server stored the change."""

from unittest.mock import patch

import pytest
from fake_api import REFUSAL, FakeApi
from tool_failure import failure

from src.tools import memberships, projects, relations, time_entries, work_packages
from src.utils import background_delete

RESOURCES = {
    "projects__3": {"id": 3, "name": "Parent", "active": True, "lockVersion": 1},
    "projects__5": {"id": 5, "name": "Site", "lockVersion": 1},
    "memberships__5": {"id": 5, "lockVersion": 1},
    "relations__5": {"id": 5, "type": "follows", "lockVersion": 1},
    "time_entries__5": {"id": 5, "lockVersion": 1},
    "work_packages__5": {"id": 5, "subject": "Old", "lockVersion": 1},
}


async def _call(api, module, tool, argument):
    with patch.object(module, "get_client", return_value=api.client):
        return await getattr(module, tool)(argument)


WRITES = [
    pytest.param(
        projects,
        "create_project",
        projects.CreateProjectInput(
            name="Site", identifier="site", description="D", public=False, parent_id=3
        ),
        "POST",
        id="create_project",
    ),
    pytest.param(
        projects,
        "add_subproject",
        projects.AddSubprojectInput(parent_id=3, name="Sub", identifier="sub"),
        "POST",
        id="add_subproject",
    ),
    pytest.param(
        projects,
        "update_project",
        projects.UpdateProjectInput(project_id=5, name="New", public=True),
        "PATCH",
        id="update_project",
    ),
    pytest.param(projects, "delete_project", 5, "DELETE", id="delete_project"),
    pytest.param(
        memberships,
        "create_membership",
        memberships.CreateMembershipInput(project_id=3, group_id=8, role_id=1),
        "POST",
        id="create_membership",
    ),
    pytest.param(
        memberships,
        "update_membership",
        memberships.UpdateMembershipInput(membership_id=5, role_ids=[1, 2]),
        "PATCH",
        id="update_membership",
    ),
    pytest.param(memberships, "delete_membership", 5, "DELETE", id="delete_membership"),
    pytest.param(
        relations,
        "update_work_package_relation",
        relations.UpdateRelationInput(relation_id=5, lag=2, description="D"),
        "PATCH",
        id="update_relation",
    ),
    pytest.param(
        relations, "delete_work_package_relation", 5, "DELETE", id="delete_relation"
    ),
    pytest.param(
        time_entries,
        "update_time_entry",
        time_entries.UpdateTimeEntryInput(time_entry_id=5, hours=1.5, comment="C"),
        "PATCH",
        id="update_time_entry",
    ),
    pytest.param(
        time_entries, "delete_time_entry", 5, "DELETE", id="delete_time_entry"
    ),
    pytest.param(
        work_packages,
        "update_work_package",
        work_packages.UpdateWorkPackageInput(work_package_id=5, subject="New"),
        "PATCH",
        id="update_work_package",
    ),
    pytest.param(
        work_packages, "delete_work_package", 5, "DELETE", id="delete_work_package"
    ),
]


@pytest.mark.parametrize(("module", "tool", "argument", "method"), WRITES)
async def test_stored_write_reports_success(
    monkeypatch, module, tool, argument, method
):
    monkeypatch.setattr(background_delete, "_WAITS", (0,))
    api = FakeApi(**RESOURCES)

    text = await _call(api, module, tool, argument)

    assert text.startswith("✅")
    assert [write[0] for write in api.writes] == [method]


@pytest.mark.parametrize(("module", "tool", "argument", "method"), WRITES)
async def test_refused_write_reports_the_server_error(module, tool, argument, method):
    api = FakeApi(**RESOURCES)
    api.refused_method = method

    text = await failure(_call(api, module, tool, argument))

    assert REFUSAL in text
    assert "✅" not in text


@pytest.mark.parametrize(
    ("module", "tool", "argument"),
    [
        pytest.param(
            projects,
            "update_project",
            projects.UpdateProjectInput(project_id=5),
            id="project",
        ),
        pytest.param(
            memberships,
            "update_membership",
            memberships.UpdateMembershipInput(membership_id=5),
            id="membership",
        ),
        pytest.param(
            relations,
            "update_work_package_relation",
            relations.UpdateRelationInput(relation_id=5),
            id="relation",
        ),
        pytest.param(
            time_entries,
            "update_time_entry",
            time_entries.UpdateTimeEntryInput(time_entry_id=5),
            id="time-entry",
        ),
        pytest.param(
            work_packages,
            "update_work_package",
            work_packages.UpdateWorkPackageInput(work_package_id=5),
            id="work-package",
        ),
        pytest.param(
            memberships,
            "create_membership",
            memberships.CreateMembershipInput(project_id=3, role_id=1),
            id="membership-without-principal",
        ),
        pytest.param(
            memberships,
            "create_membership",
            memberships.CreateMembershipInput(project_id=3, user_id=7),
            id="membership-without-role",
        ),
    ],
)
async def test_incomplete_input_writes_nothing(module, tool, argument):
    api = FakeApi(**RESOURCES)

    text = await failure(_call(api, module, tool, argument))

    assert "successfully" not in text
    assert api.writes == []


@pytest.mark.parametrize("parent", [{"id": 4, "active": False}, None])
async def test_subproject_needs_an_active_parent(parent):
    api = FakeApi(**({"projects__4": parent} if parent else {}))

    text = await failure(
        _call(
            api,
            projects,
            "add_subproject",
            projects.AddSubprojectInput(parent_id=4, name="Sub", identifier="sub"),
        )
    )

    assert "Parent project #4" in text
    assert api.writes == []
