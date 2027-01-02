"""Integration tests: users and roles."""

import asyncio
import uuid

import pytest

from src.client import OpenProjectAPIError, OpenProjectClient
from tests.integration.conftest import extract_elements

pytestmark = pytest.mark.integration


async def test_list_users(client: OpenProjectClient) -> None:
    result = await client.get_users()
    users = extract_elements(result)
    assert users, "Expected at least one user"
    assert all("id" in u for u in users)


async def test_get_current_user(
    client: OpenProjectClient, current_user_id: int
) -> None:
    result = await client.get_user(current_user_id)
    assert result["id"] == current_user_id
    assert result.get("name"), "Expected user name"


async def test_list_roles(client: OpenProjectClient) -> None:
    result = await client.get_roles()
    roles = result.get("_embedded", {}).get("elements", [])
    assert roles, "Expected at least one role"
    assert all("id" in r and "name" in r for r in roles)


async def test_get_role(client: OpenProjectClient) -> None:
    result = await client.get_roles()
    roles = result.get("_embedded", {}).get("elements", [])
    assert roles
    role_id = roles[0]["id"]
    fetched = await client.get_role(role_id)
    assert fetched["id"] == role_id


async def test_list_project_members(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_memberships(project_id=project_id)
    assert isinstance(extract_elements(result), list)


async def test_list_user_projects(
    client: OpenProjectClient, current_user_id: int
) -> None:
    result = await client.get_memberships(user_id=current_user_id)
    assert isinstance(extract_elements(result), list)


async def test_list_principals(client: OpenProjectClient) -> None:
    result = await client.get_principals()
    principals = extract_elements(result)
    assert principals, "Expected at least one principal"
    assert all("id" in p and "name" in p for p in principals)


async def test_list_principals_project_scoped(
    client: OpenProjectClient, project_id: int
) -> None:
    result = await client.get_principals(project_id)
    assert isinstance(extract_elements(result), list)


async def _delete_user(client: OpenProjectClient, user_id: int) -> None:
    """Delete a user, which OpenProject does in a background job."""
    await client._request("DELETE", f"/users/{user_id}")
    for _ in range(20):
        try:
            await client.get_user(user_id)
        except OpenProjectAPIError as e:
            if e.status == 404:
                return
            raise
        await asyncio.sleep(0.5)
    pytest.fail(f"User {user_id} still exists 10 s after the delete")


@pytest.mark.instance_writes("Creates a user and deletes it")
async def test_create_and_update_user(client: OpenProjectClient) -> None:
    login = f"mcp-test-user-{uuid.uuid4().hex[:8]}"
    created = await client.create_user(
        {
            "login": login,
            "first_name": "Delete Me",
            "last_name": "MCP Integration Test",
            "email": f"{login}@example.invalid",
            "password": f"Aa1!{uuid.uuid4().hex}",
        }
    )
    uid = created["id"]
    try:
        assert created.get("status") == "active"
        assert "Delete Me" in created.get("name", "")

        updated = await client.update_user(uid, {"first_name": "Updated"})
        assert updated.get("id") == uid

        locked = await client.update_user(uid, {"status": "locked"})
        assert locked.get("status") == "locked"
    finally:
        await _delete_user(client, uid)


async def test_list_user_projects_tool_names_each_project(
    client: OpenProjectClient, project_id: int
) -> None:
    from src.tools.users import list_user_projects

    result = await client.get_memberships(project_id=project_id)
    membership = result["_embedded"]["elements"][0]["_links"]
    user_id = int(membership["principal"]["href"].rsplit("/", 1)[-1])
    shown = await list_user_projects(user_id)
    assert f"**{membership['project']['title']}** (ID: {project_id})" in shown
    assert membership["roles"][0]["title"] in shown


async def test_one_request_names_active_and_locked_users(
    client: OpenProjectClient,
) -> None:
    users = (await client.get_users())["_embedded"]["elements"]
    if not any(u["status"] == "locked" for u in users):
        pytest.skip("No locked user on this instance")
    found = await client.get_principals_by_id([str(u["id"]) for u in users])
    names = {p["id"]: p["name"] for p in found["_embedded"]["elements"]}
    assert names == {u["id"]: u["name"] for u in users}
