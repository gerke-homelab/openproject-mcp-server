"""Unit tests for the work-package filter of list_time_entries."""

import json
from unittest.mock import AsyncMock

from live_shapes import time_entry

from src import server
from src.tools.time_entries import list_time_entries


async def test_work_package_id_filters_on_the_entity(monkeypatch):
    op_client = AsyncMock()
    op_client.get_time_entries.return_value = {"_embedded": {"elements": []}}
    monkeypatch.setattr(server, "_client", op_client)

    await list_time_entries(work_package_id=42)

    filters = json.loads(op_client.get_time_entries.await_args.args[0])
    assert filters == [
        {"entity_type": {"operator": "=", "values": ["WorkPackage"]}},
        {"entity_id": {"operator": "=", "values": ["42"]}},
    ]


async def test_filters_apply_to_the_page_and_to_the_total_hours(monkeypatch):
    first, second = time_entry(1, "PT1H"), time_entry(2, "PT2H")
    op_client = AsyncMock()
    op_client.get_time_entries.side_effect = [
        {"total": 2, "_embedded": {"elements": [first]}},
        {"total": 2, "_embedded": {"elements": [first, second]}},
    ]
    monkeypatch.setattr(server, "_client", op_client)

    result = await list_time_entries(
        work_package_id=42, from_date="2026-01-01", page_size=1
    )

    page, everything = op_client.get_time_entries.await_args_list
    assert page.args == everything.args
    assert "entity_id" in page.args[0]
    assert "spent_on" in page.args[0]
    assert "**Total Hours**: 3 (all 2 matching entries)" in result
