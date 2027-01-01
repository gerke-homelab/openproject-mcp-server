"""Integration tests: work package parent-child hierarchy."""

from unittest.mock import patch

import pytest

from src.client import OpenProjectClient
from src.tools.hierarchy import remove_work_package_parent, set_work_package_parent

pytestmark = pytest.mark.integration


async def test_set_and_remove_parent(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    parent = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-parent",
            "type": wp_type_id,
        }
    )
    child = await client.create_work_package(
        {"project": project_id, "subject": "integration-test-child", "type": wp_type_id}
    )
    parent_id, child_id = parent["id"], child["id"]

    try:
        with patch("src.tools.hierarchy.get_client", return_value=client):
            text = await set_work_package_parent(child_id, parent_id)
        assert "is now child of" in text, text
        child_after_set = await client.get_work_package(child_id)
        assert child_after_set["_links"]["parent"]["href"].endswith(f"/{parent_id}")

        # List children of parent
        children = await client.list_work_package_children(parent_id)
        child_ids = [c["id"] for c in children.get("_embedded", {}).get("elements", [])]
        assert child_id in child_ids, (
            f"Child {child_id} not in parent {parent_id} children: {child_ids}"
        )

        with patch("src.tools.hierarchy.get_client", return_value=client):
            text = await remove_work_package_parent(child_id)
        assert "Removed parent" in text, text
        child_after_remove = await client.get_work_package(child_id)
        assert child_after_remove["_links"]["parent"]["href"] is None
    finally:
        for wp_id in [child_id, parent_id]:
            try:
                await client.delete_work_package(wp_id)
            except Exception:
                pass
