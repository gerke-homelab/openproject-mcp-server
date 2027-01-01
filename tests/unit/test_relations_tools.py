#!/usr/bin/env python3
"""Unit tests for relations tools."""

import os
import sys
from unittest.mock import AsyncMock, patch

os.environ.setdefault("OPENPROJECT_URL", "http://test.example.com")
os.environ.setdefault("OPENPROJECT_API_KEY", "test-key")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from live_shapes import collection, relation

from src.tools.relations import (
    CreateRelationInput,
    UpdateRelationInput,
    create_work_package_relation,
    delete_work_package_relation,
    get_work_package_relation,
    list_work_package_relations,
    update_work_package_relation,
)


async def test_list_relations_empty():
    with patch("src.tools.relations.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.list_work_package_relations = AsyncMock(
            return_value={"_embedded": {"elements": []}}
        )
        mock_get_client.return_value = mock_client
        result = await list_work_package_relations(10)
        assert "Work package #10 has no relations." in result, (
            f"Expected no-relations message, got: {result}"
        )
        print("✅ test_list_relations_empty passed")


async def test_list_states_each_relation_from_the_queried_side():
    with patch("src.tools.relations.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.list_work_package_relations = AsyncMock(
            return_value=collection(
                relation(71, "blocks", "blocked", (10, "Mine"), (11, "Downstream")),
                relation(72, "blocks", "blocked", (12, "Gate"), (10, "Mine")),
                relation(
                    73, "follows", "precedes", (10, "Mine"), (13, "Before"), lag=2
                ),
                relation(74, "follows", "precedes", (14, "After"), (10, "Mine")),
                relation(75, "includes", "partof", (15, "Whole"), (10, "Mine")),
                relation(76, "requires", "required", (16, "User"), (10, "Mine")),
                relation(77, "relates", "relates", (17, "Peer"), (10, "Mine")),
            )
        )
        mock_get_client.return_value = mock_client
        result = await list_work_package_relations(10)

    lines = [line for line in result.splitlines() if line.startswith("- ")]
    assert lines == [
        "- blocks #11: Downstream (relation #71)",
        "- blocked by #12: Gate (relation #72)",
        "- follows #13: Before (relation #73, lag 2 days)",
        "- precedes #14: After (relation #74)",
        "- part of #15: Whole (relation #75)",
        "- required by #16: User (relation #76)",
        "- relates to #17: Peer (relation #77)",
    ]


async def test_create_pairs_ids_and_subjects_from_the_response():
    stored = relation(77, "follows", "precedes", (11, "WP B"), (10, "WP A"))
    with patch("src.tools.relations.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.create_work_package_relation = AsyncMock(return_value=stored)
        mock_get_client.return_value = mock_client
        result = await create_work_package_relation(
            CreateRelationInput(from_id=10, to_id=11, type="precedes")
        )
    assert "**ID**: #77" in result
    assert "**Type**: follows" in result
    assert "**From**: #11: WP B" in result
    assert "**To**: #10: WP A" in result
    assert "**Meaning**: #11 follows #10" in result


async def test_get_and_update_show_both_ends():
    stored = relation(77, "blocks", "blocked", (10, "WP A"), (11, "WP B"))
    with patch("src.tools.relations.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_work_package_relation = AsyncMock(return_value=stored)
        mock_client.update_work_package_relation = AsyncMock(return_value=stored)
        mock_get_client.return_value = mock_client
        results = [
            await get_work_package_relation(77),
            await update_work_package_relation(
                UpdateRelationInput(relation_id=77, description="x")
            ),
        ]
    for result in results:
        assert "**From**: #10: WP A" in result
        assert "**To**: #11: WP B" in result


async def test_delete_relation():
    with patch("src.tools.relations.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.delete_work_package_relation = AsyncMock(return_value=True)
        mock_get_client.return_value = mock_client
        result = await delete_work_package_relation(77)
        assert "✅" in result, f"Expected success emoji, got: {result}"
        assert "deleted" in result.lower(), (
            f"Expected 'deleted' in result, got: {result}"
        )
        print("✅ test_delete_relation passed")
