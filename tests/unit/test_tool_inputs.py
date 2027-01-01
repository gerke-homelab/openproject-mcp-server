"""Every tool must reject input that it does not know."""

import pytest
from fastmcp import Client

from src.server import mcp


def _object_schemas(node):
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            yield node
        for value in node.values():
            yield from _object_schemas(value)
    elif isinstance(node, list):
        for value in node:
            yield from _object_schemas(value)


async def test_every_tool_schema_forbids_unknown_keys():
    permissive = {
        f"{tool.name}:{schema.get('title', 'arguments')}"
        for tool in await mcp.list_tools()
        for schema in _object_schemas(tool.parameters)
        if schema.get("additionalProperties") is not False
    }
    assert permissive == set()


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (
            "update_work_package",
            {"input": {"work_package_id": 1, "status_id": 13, "customField3": "x"}},
        ),
        ("delete_work_package", {"work_package_id": 1, "customField3": "x"}),
    ],
)
async def test_error_names_the_unknown_key(tool, arguments):
    async with Client(mcp) as client:
        result = await client.call_tool(tool, arguments, raise_on_error=False)
    assert result.is_error
    assert "customField3" in result.content[0].text
