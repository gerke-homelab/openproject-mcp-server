"""Unit tests for the priorities that count as high."""

import json
from unittest.mock import AsyncMock

import pytest
from tool_failure import failure

from src import server
from src.tools.work_packages import list_high_priority_work_packages


def _priority(id_, name, position, default=False, active=True):
    return {
        "id": id_,
        "name": name,
        "position": position,
        "isDefault": default,
        "isActive": active,
    }


LOW = _priority(7, "Low", 1)
NORMAL = _priority(8, "Normal", 2, default=True)
HIGH = _priority(9, "High", 3)
RETIRED = _priority(3, "Retired", 4, active=False)
IMMEDIATE = _priority(10, "Immediate", 5)


@pytest.fixture
def op_client(monkeypatch):
    mock = AsyncMock()
    mock.get_work_packages.return_value = {
        "_embedded": {"elements": [{"id": 1, "subject": "Urgent"}]},
        "total": 1,
    }
    monkeypatch.setattr(server, "_client", mock)
    return mock


def _set_priorities(op_client, *priorities):
    op_client.get_priorities.return_value = {"_embedded": {"elements": [*priorities]}}


async def test_selects_the_active_priorities_above_the_default(op_client):
    _set_priorities(op_client, IMMEDIATE, LOW, RETIRED, NORMAL, HIGH)

    result = await list_high_priority_work_packages()

    filters = json.loads(op_client.get_work_packages.await_args.kwargs["filters"])
    priority = next(f["priority"] for f in filters if "priority" in f)
    assert priority["operator"] == "="
    assert sorted(priority["values"]) == ["10", "9"]
    assert "High (ID 9)" in result
    assert "Immediate (ID 10)" in result
    assert "Urgent" in result


@pytest.mark.parametrize(
    "priorities",
    [
        [],
        [LOW, HIGH],
        [LOW, _priority(8, "Normal", 9, default=True)],
        [NORMAL, RETIRED],
    ],
    ids=["no-priorities", "no-default", "default-is-highest", "only-inactive-above"],
)
async def test_points_to_priority_ids_when_no_priority_counts_as_high(
    op_client, priorities
):
    _set_priorities(op_client, *priorities)

    result = await failure(list_high_priority_work_packages())

    assert "list_work_packages with priority_ids" in result
    op_client.get_work_packages.assert_not_awaited()
