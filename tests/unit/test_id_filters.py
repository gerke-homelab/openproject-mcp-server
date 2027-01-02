"""Unit tests for the multi-value ID filters of the work-package tools."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client
from tool_failure import failure

from src import server
from src.utils import dates
from src.utils.id_filters import id_filter, parse_ids

TOOL_PARAMS = [
    ("list_work_packages", "priority_ids", "priority"),
    ("list_work_packages", "type_ids", "type"),
    ("list_work_packages", "status_ids", "status"),
    ("list_work_packages", "version_ids", "version"),
    ("list_overdue_work_packages", "priority_ids", "priority"),
    ("list_overdue_work_packages", "type_ids", "type"),
    ("list_work_packages_due_soon", "priority_ids", "priority"),
    ("list_unassigned_work_packages", "priority_ids", "priority"),
    ("list_unassigned_work_packages", "type_ids", "type"),
    ("list_work_packages_created_recently", "type_ids", "type"),
    ("list_high_priority_work_packages", "type_ids", "type"),
]

REFUSED = [
    "",
    "foo",
    "1,foo",
    "1.5",
    "-1",
    "0",
    "4,",
    ",",
    " , ",
    "   ",
    "[]",
    "[4,",
    "[[1]]",
    '["a"]',
    "{}",
    "²",
    0,
    -3,
    1.5,
    True,
    [],
    [0],
    [-1],
    [True],
    [None],
    [[1, 2]],
    ["foo"],
    {"id": 1},
]


@pytest.fixture
def op_client(monkeypatch):
    mock = AsyncMock()
    mock.get_work_packages.return_value = {"_embedded": {"elements": []}, "total": 0}
    mock.get_priorities.return_value = {
        "_embedded": {
            "elements": [
                {"id": 8, "position": 2, "isDefault": True, "isActive": True},
                {"id": 9, "position": 3, "isDefault": False, "isActive": True},
            ]
        }
    }
    monkeypatch.setattr(server, "_client", mock)
    return mock


async def _call(tool: str, arguments: dict) -> str:
    async with Client(server.mcp) as mcp_client:
        return (await mcp_client.call_tool(tool, arguments)).content[0].text


def _sent_filters(op_client) -> list[dict]:
    return json.loads(op_client.get_work_packages.await_args.kwargs["filters"])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([5], ["5"]),
        ([4, 7], ["4", "7"]),
        (5, ["5"]),
        ("5", ["5"]),
        ("4,7", ["4", "7"]),
        (" 4 , 7 ", ["4", "7"]),
        ("[5]", ["5"]),
        ("[4, 7]", ["4", "7"]),
        (" [4,7] ", ["4", "7"]),
    ],
)
def test_parse_ids_accepts_every_documented_shape(value, expected):
    assert parse_ids("type_ids", value) == expected


@pytest.mark.parametrize("value", REFUSED)
def test_parse_ids_refuses_anything_else(value):
    with pytest.raises(ValueError, match=r"^type_ids must be a list of integers"):
        parse_ids("type_ids", value)


def test_refusal_names_the_parameter_the_shapes_and_the_value():
    with pytest.raises(ValueError) as exc:
        parse_ids("type_ids", "foo")
    assert str(exc.value) == (
        "type_ids must be a list of integers (e.g. [1, 2]) or a comma-separated "
        'string of IDs (e.g. "1,2"). Got: "foo".'
    )


def test_none_means_no_filter():
    assert id_filter("type", "type_ids", None) == []


@pytest.mark.parametrize(("tool", "param", "field"), TOOL_PARAMS)
@pytest.mark.parametrize("value", [[4, 7], "4,7", "[4,7]"])
async def test_tool_sends_the_ids_it_received(op_client, tool, param, field, value):
    await _call(tool, {param: value})

    assert {field: {"operator": "=", "values": ["4", "7"]}} in _sent_filters(op_client)


@pytest.mark.parametrize(("tool", "param", "field"), TOOL_PARAMS)
async def test_tool_accepts_one_integer(op_client, tool, param, field):
    await _call(tool, {param: 5})

    assert {field: {"operator": "=", "values": ["5"]}} in _sent_filters(op_client)


@pytest.mark.parametrize(("tool", "param", "field"), TOOL_PARAMS)
@pytest.mark.parametrize("value", ["foo", "", [], ",", 0, [[1]], ["a"], True])
async def test_tool_refuses_unusable_ids_before_any_request(
    op_client, tool, param, field, value
):
    result = await failure(_call(tool, {param: value}))

    assert f"{param} must be a list of integers" in result
    assert f"Got: {json.dumps(value)}." in result
    assert op_client.mock_calls == []


@pytest.mark.parametrize(("tool", "param", "field"), TOOL_PARAMS)
async def test_null_sends_the_same_filters_as_an_omitted_value(
    op_client, monkeypatch, tool, param, field
):
    noon = datetime(2026, 1, 14, 12, tzinfo=UTC)
    monkeypatch.setattr(dates, "now", lambda: noon)
    await _call(tool, {})
    omitted = _sent_filters(op_client)
    await _call(tool, {param: None})

    assert _sent_filters(op_client) == omitted


async def test_client_sees_the_shape_and_the_text_of_each_id_parameter():
    async with Client(server.mcp) as mcp_client:
        tools = await mcp_client.list_tools()
    found = {
        (tool.name, param): schema
        for tool in tools
        for param, schema in tool.inputSchema["properties"].items()
        if param.endswith("_ids")
    }

    assert set(found) == {(tool, param) for tool, param, _ in TOOL_PARAMS}
    for (_, param), schema in found.items():
        noun = param.removesuffix("_ids").capitalize()
        assert schema["description"].startswith(f'{noun} IDs: [1, 2] or "1,2"')
        assert schema["anyOf"] == [
            {"items": {"type": "integer"}, "type": "array"},
            {"type": "integer"},
            {"type": "string"},
            {"type": "null"},
        ]


@pytest.mark.parametrize(("tool", "param", "field"), TOOL_PARAMS)
async def test_describe_tool_shows_the_accepted_shape(tool, param, field):
    text = await _call("describe_tool", {"tool_names": [tool]})

    assert f'{param}: {field.capitalize()} IDs: [1, 2] or "1,2"' in text


async def test_list_capabilities_has_no_filler():
    text = await _call("list_capabilities", {})

    assert "CRITICAL" not in text
    assert "- **list_work_packages** — List work packages" in text
