"""A parameter must not do a write whose own tool the tag filter hides."""

import json
import os
import subprocess
import sys

import pytest

from src.tool_registry import all_tools

PROBE = """
import asyncio, json
from fastmcp import Client
from src.client import OpenProjectError
from src.server import allows_tool, mcp
from src.tool_registry import all_tools

CREATE = {"project_id": 1, "subject": "s", "type_id": 1}
CALLS = {
    "parent_id": ("create_work_package", {**CREATE, "parent_id": 7}),
    "relations": (
        "create_work_package",
        {**CREATE, "relations": [{"type": "blocks", "to_id": 7}]},
    ),
    "comment": (
        "update_work_package",
        {"work_package_id": 1, "subject": "s", "comment": "c"},
    ),
}

class NoClient:
    def __getattr__(self, name):
        raise OpenProjectError("reached the client")

async def main():
    import src.tools.work_packages as module
    module.get_client = NoClient
    answers = {}
    failed = []
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
        offered = json.dumps(
            [tools[n].inputSchema for n in {n for n, _ in CALLS.values()} & set(tools)]
        )
        for field, (name, fields) in CALLS.items():
            if name in tools:
                result = await client.call_tool(
                    name, {"input": fields}, raise_on_error=False
                )
                answers[field] = result.content[0].text
                if result.is_error:
                    failed.append(field)
    print(json.dumps({
        "active": sorted(tools),
        "allowed": sorted(n for n, t in all_tools().items() if allows_tool(t.tags)),
        "offered": [f for f in CALLS if f'"{f}": ' in offered],
        "answers": answers,
        "failed": failed,
    }))

asyncio.run(main())
"""

OWN_TOOL = {
    "parent_id": "set_work_package_parent",
    "relations": "create_work_package_relation",
    "comment": "add_work_package_comment",
}


def _probe(include="", exclude=""):
    filters = {
        "OPENPROJECT_MCP_INCLUDE_TAGS": include,
        "OPENPROJECT_MCP_EXCLUDE_TAGS": exclude,
    }
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        env={**os.environ, **filters},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


@pytest.mark.parametrize(
    ("filters", "offered"),
    [
        ({}, ["parent_id", "relations", "comment"]),
        ({"exclude": "hierarchy-write"}, ["relations", "comment"]),
        ({"exclude": "relations"}, ["parent_id", "comment"]),
        ({"exclude": "activities-write"}, ["parent_id", "relations"]),
        ({"exclude": "create_work_package_relation"}, ["parent_id", "comment"]),
        ({"include": "work-packages"}, []),
        (
            {"include": "work-packages,hierarchy,relations", "exclude": "relations"},
            ["parent_id"],
        ),
    ],
)
def test_parameter_exists_only_if_its_own_tool_is_active(filters, offered):
    result = _probe(**filters)
    assert result["allowed"] == result["active"]
    assert result["offered"] == offered
    assert result["failed"] == list(result["answers"])
    for field, answer in result["answers"].items():
        if field in offered:
            assert "reached the client" in answer
        else:
            assert "reached the client" not in answer
            assert f"hides {OWN_TOOL[field]}" in answer


def test_own_tool_of_each_parameter_carries_the_tags_that_are_checked():
    from src.tools.work_packages import OWN_TOOLS

    assert set(OWN_TOOLS) == set(OWN_TOOL)
    for field, (name, tags) in OWN_TOOLS.items():
        assert name == OWN_TOOL[field]
        assert all_tools()[name].tags == tags
