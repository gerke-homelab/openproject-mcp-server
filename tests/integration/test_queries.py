"""Integration tests: saved queries."""

import uuid
from unittest.mock import patch

import pytest
from fastmcp.exceptions import ToolError

from src.client import OpenProjectClient
from src.tools.queries import create_query, update_query
from tests.integration.conftest import extract_elements

pytestmark = pytest.mark.integration


async def test_list_queries(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_queries(project_id)
    assert isinstance(extract_elements(result), list)


async def test_get_default_query(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_default_query(project_id)
    assert result["_embedded"]["results"]["pageSize"] == 0


async def test_query_lifecycle(client: OpenProjectClient, project_id: int) -> None:
    payload = {
        "name": "integration-test-query",
        "_links": {"project": {"href": f"/api/v3/projects/{project_id}"}},
    }
    result = await client.create_query(payload)
    q_id = result.get("id")
    assert q_id, f"No id in created query: {result}"

    try:
        fetched = await client.get_query(q_id)
        assert fetched["id"] == q_id
        assert fetched["_embedded"]["results"]["pageSize"] == 0

        updated = await client.update_query(
            q_id, {"name": "integration-test-query-updated"}
        )
        assert updated.get("name") == "integration-test-query-updated"

        starred = await client.star_query(q_id)
        assert starred is not None

        unstarred = await client.unstar_query(q_id)
        assert unstarred is not None
    finally:
        await client.delete_query(q_id)


async def test_sort_and_columns_are_stored_or_reported(
    client: OpenProjectClient, project_id: int
) -> None:
    name = f"integration-test-sort-{uuid.uuid4().hex}"
    try:
        with patch("src.tools.queries.get_client", return_value=client):
            with pytest.raises(ToolError, match="Nothing was written"):
                await create_query(name, project_id, sort_by="updatedAt-DESC")
            with pytest.raises(
                ToolError, match=r"was created, but.*sortBy: asked for id parent-asc"
            ):
                await create_query(name, project_id, sort_by="parent-asc")
            stored = await create_query(
                name, project_id, ["id", "due_date"], "updated_at-desc"
            )
            assert "✅" in stored
            query_id = next(
                q["id"]
                for q in extract_elements(await client.get_queries(project_id))
                if q["name"] == name
            )
            with pytest.raises(ToolError, match="Nothing was written"):
                await update_query(query_id, name=name, column_names=[])
    finally:
        for query in extract_elements(await client.get_queries(project_id)):
            if query["name"] == name:
                await client.delete_query(query["id"])


@pytest.mark.parametrize("name", ["cf_2", "done_ratio", "updated_on", "assigned_to"])
async def test_internal_column_name_raises_no_alarm(
    client: OpenProjectClient, project_id: int, name: str
) -> None:
    query = await client.create_query(
        {
            "name": f"integration-test-alias-{uuid.uuid4().hex}",
            "_links": {
                "project": {"href": f"/api/v3/projects/{project_id}"},
                "columns": [{"href": f"/api/v3/queries/columns/{name}"}],
                "sortBy": [{"href": f"/api/v3/queries/sort_bys/{name}-desc"}],
            },
        }
    )
    await client.delete_query(query["id"])
