"""Integration tests: projects."""

import asyncio
import re
import uuid
from unittest.mock import patch

import pytest

from src.client import OpenProjectAPIError, OpenProjectClient
from src.tools.projects import (
    CreateProjectInput,
    UpdateProjectInput,
    create_project,
    delete_project,
    get_project,
    update_project,
)
from tests.integration.conftest import extract_elements

pytestmark = pytest.mark.integration


async def test_list_projects(client: OpenProjectClient) -> None:
    result = await client.get_projects()
    projects = extract_elements(result)
    assert projects, "Expected at least one project"
    assert all("id" in p and "name" in p for p in projects)


async def test_get_project(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_project(project_id)
    assert result["id"] == project_id
    assert result.get("name"), "Expected project name"


async def test_get_subprojects(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_subprojects(project_id)
    # May be empty — just assert shape
    assert isinstance(extract_elements(result), list)


async def _delete_and_wait(client: OpenProjectClient, project_id: int) -> None:
    await client.delete_project(project_id)
    await _wait_until_gone(client, project_id)


async def _wait_until_gone(client: OpenProjectClient, project_id: int) -> None:
    """Fail if the background job of a delete leaves the project behind."""
    for _ in range(40):
        try:
            await client.get_project(project_id)
        except OpenProjectAPIError as e:
            if e.status == 404:
                return
            raise
        await asyncio.sleep(0.5)
    pytest.fail(f"Project {project_id} still exists 20 s after the delete")


async def test_create_update_delete_project(
    client: OpenProjectClient, project_id: int
) -> None:
    result = await client.create_project(
        {
            "name": "integration-test-project",
            "identifier": "integration-test-project",
            "parent_id": project_id,
        }
    )
    new_id = result.get("id")
    assert new_id, f"No id in created project: {result}"

    try:
        updated = await client.update_project(
            new_id, {"name": "integration-test-project-updated"}
        )
        assert updated.get("name") == "integration-test-project-updated"
    finally:
        await _delete_and_wait(client, new_id)


async def test_project_fields_are_stored_and_cleared(
    client: OpenProjectClient, project_id: int
) -> None:
    identifier = f"mcp-test-{uuid.uuid4().hex[:8]}"
    with patch("src.tools.projects.get_client", return_value=client):
        created = await create_project(
            CreateProjectInput(
                name=identifier,
                identifier=identifier,
                description="text",
                public=False,
                status="at_risk",
                status_explanation="late",
                parent_id=project_id,
            )
        )
        match = re.search(r"#(\d+)", created)
        assert match, created
        new_id = int(match.group(1))
        try:
            assert "✅" in created
            stored = await client.get_project(new_id)
            assert stored["_links"]["status"]["href"].endswith("/at_risk")
            assert stored["_links"]["parent"]["href"].endswith(f"/{project_id}")
            assert stored["statusExplanation"]["raw"] == "late"
            assert "**Status**: At risk" in await get_project(new_id)

            for status in (
                "on_track",
                "off_track",
                "not_started",
                "finished",
                "discontinued",
            ):
                updated = await update_project(
                    UpdateProjectInput(project_id=new_id, status=status)
                )
                assert "✅" in updated, updated
                stored = await client.get_project(new_id)
                assert stored["_links"]["status"]["href"].endswith(f"/{status}")

            updated = await update_project(
                UpdateProjectInput(
                    project_id=new_id,
                    name=f"{identifier}-2",
                    identifier=f"{identifier}-2",
                    description=None,
                    status=None,
                    status_explanation=None,
                )
            )
            assert "✅" in updated, updated
            stored = await client.get_project(new_id)
            assert stored["name"] == stored["identifier"] == f"{identifier}-2"
            assert stored["_links"]["status"]["href"] is None
            assert not stored["statusExplanation"]["raw"]
            assert not stored["description"]["raw"]
            assert "**Status**: not set" in await get_project(new_id)
        finally:
            await _delete_and_wait(client, new_id)


async def test_project_moves_between_parents(
    client: OpenProjectClient, project_id: int
) -> None:
    prefix = f"mcp-test-{uuid.uuid4().hex[:8]}"
    created: list[int] = []

    async def create(suffix: str, parent_id: int) -> int:
        name = f"{prefix}-{suffix}"
        project = await client.create_project(
            {"name": name, "identifier": name, "parent_id": parent_id}
        )
        created.append(project["id"])
        return int(project["id"])

    try:
        old_parent = await create("old", project_id)
        new_parent = await create("new", project_id)
        child = await create("child", old_parent)
        with patch("src.tools.projects.get_client", return_value=client):
            updated = await update_project(
                UpdateProjectInput(project_id=child, parent_id=new_parent)
            )
        assert "✅" in updated, updated
        stored = await client.get_project(child)
        assert stored["_links"]["parent"]["href"].endswith(f"/{new_parent}")
    finally:
        for created_id in reversed(created):
            await _delete_and_wait(client, created_id)


async def test_the_delete_tool_reports_the_end_of_the_background_job(
    client: OpenProjectClient, project_id: int
) -> None:
    name = f"mcp-test-{uuid.uuid4().hex[:8]}"
    project = await client.create_project(
        {"name": name, "identifier": name, "parent_id": project_id}
    )
    with patch("src.tools.projects.get_client", return_value=client):
        text = await delete_project(project["id"])
    if f"Project #{project['id']} is deleted." in text:
        with pytest.raises(OpenProjectAPIError, match="404"):
            await client.get_project(project["id"])
    else:
        assert "accepted the delete" in text
        await _wait_until_gone(client, project["id"])
