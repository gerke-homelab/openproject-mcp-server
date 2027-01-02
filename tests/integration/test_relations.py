"""Integration tests: work package relations."""

import json
from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
import pytest_asyncio

from src.client import OpenProjectClient
from src.tools.relations import (
    CreateRelationInput,
    create_work_package_relation,
    get_work_package_relation,
    list_work_package_relations,
)
from src.tools.work_packages import get_work_package

pytestmark = pytest.mark.integration


async def test_relation_lifecycle(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    a = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-relation-A",
            "type": wp_type_id,
        }
    )
    b = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-relation-B",
            "type": wp_type_id,
        }
    )
    a_id, b_id = a["id"], b["id"]

    try:
        relation = await client.create_work_package_relation(
            {"from_id": a_id, "to_id": b_id, "type": "relates"}
        )
        r_id = relation.get("id")
        assert r_id, f"No id in created relation: {relation}"

        # get
        fetched = await client.get_work_package_relation(r_id)
        assert fetched["id"] == r_id

        # list (filtered to WP A)
        filters = json.dumps([{"involved": {"operator": "=", "values": [str(a_id)]}}])
        result = await client.list_work_package_relations(filters)
        ids = [e["id"] for e in result.get("_embedded", {}).get("elements", [])]
        assert r_id in ids, f"Relation {r_id} not found in list: {ids}"

        # update (change description)
        updated = await client.update_work_package_relation(
            r_id, {"description": "test relation"}
        )
        assert updated.get("id") == r_id

        with pytest.raises(ValueError, match="lag"):
            await client.update_work_package_relation(r_id, {"lag": 2})

        # delete
        ok = await client.delete_work_package_relation(r_id)
        assert ok
    finally:
        for wp_id in [a_id, b_id]:
            try:
                await client.delete_work_package(wp_id)
            except Exception:
                pass


@pytest_asyncio.fixture
async def three_wps(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> AsyncIterator[dict[str, int]]:
    ids: dict[str, int] = {}
    try:
        for name in ("gated", "blocker", "successor"):
            wp = await client.create_work_package(
                {
                    "project": project_id,
                    "subject": f"integration-test-{name}",
                    "type": wp_type_id,
                }
            )
            ids[name] = wp["id"]
        yield ids
    finally:
        for wp_id in ids.values():
            await client.delete_work_package(wp_id)


async def test_relations_read_correctly_from_both_ends(
    client: OpenProjectClient, three_wps: dict[str, int]
) -> None:
    gated, blocker, successor = three_wps.values()

    blocks = await create_work_package_relation(
        CreateRelationInput(from_id=blocker, to_id=gated, type="blocks")
    )
    assert f"**From**: #{blocker}: integration-test-blocker" in blocks
    assert f"**To**: #{gated}: integration-test-gated" in blocks

    precedes = await create_work_package_relation(
        CreateRelationInput(from_id=gated, to_id=successor, type="precedes")
    )
    assert "**Type**: follows" in precedes
    assert f"**From**: #{successor}: integration-test-successor" in precedes
    assert f"**To**: #{gated}: integration-test-gated" in precedes

    expected = {
        gated: [
            f"- blocked by #{blocker}: integration-test-blocker",
            f"- precedes #{successor}: integration-test-successor",
        ],
        blocker: [f"- blocks #{gated}: integration-test-gated"],
        successor: [f"- follows #{gated}: integration-test-gated"],
    }
    for wp_id, lines in expected.items():
        for output in (
            await list_work_package_relations(wp_id),
            await get_work_package(wp_id),
        ):
            for line in lines:
                assert line in output
            assert output.count("(relation #") == len(lines)

    filters = json.dumps([{"involved": {"operator": "=", "values": [str(blocker)]}}])
    stored = await client.list_work_package_relations(filters)
    relation_id = stored["_embedded"]["elements"][0]["id"]
    shown = await get_work_package_relation(relation_id)
    assert f"**Meaning**: #{blocker} blocks #{gated}" in shown


async def test_relations_are_read_over_more_than_one_page(
    client: OpenProjectClient,
    three_wps: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated, blocker, successor = three_wps.values()
    for other in (blocker, successor):
        await client.create_work_package_relation(
            {"from_id": other, "to_id": gated, "type": "blocks"}
        )
    monkeypatch.setattr("src.client._PAGE_SIZE", 1)
    for output in (
        await list_work_package_relations(gated),
        await get_work_package(gated),
    ):
        assert f"- blocked by #{blocker}:" in output
        assert f"- blocked by #{successor}:" in output
        assert "Incomplete list" not in output


@pytest.mark.parametrize(
    ("relation_type", "stored"),
    [
        ("blocked by", "blocks"),
        ("blocked", "blocks"),
        ("duplicated", "duplicates"),
        ("required", "requires"),
    ],
)
async def test_reverse_relation_is_stored_and_printed_in_the_requested_direction(
    client: OpenProjectClient,
    project_id: int,
    wp_type_id: int,
    fresh_wp: int,
    relation_type: str,
    stored: str,
) -> None:
    blocker = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-blocker",
            "type": wp_type_id,
        }
    )
    try:
        with patch("src.tools.relations.get_client", return_value=client):
            text = await create_work_package_relation(
                CreateRelationInput(
                    from_id=fresh_wp, to_id=blocker["id"], type=relation_type
                )
            )
        assert f"**Type**: {stored}" in text
        assert f"**From**: #{blocker['id']}: integration-test-blocker" in text
        assert f"**To**: #{fresh_wp}:" in text
    finally:
        await client.delete_work_package(blocker["id"])
