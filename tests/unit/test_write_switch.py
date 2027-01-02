"""Write tools exist only if the operator turned them on."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]

PROBE = """
import asyncio, json
from fastmcp import Client
from src.server import allows_tool, mcp
from src.tool_registry import all_tools

class NoClient:
    def __getattr__(self, name):
        raise RuntimeError("reached the client")

async def main():
    import src.tools.work_packages as module
    module.get_client = NoClient
    async with Client(mcp) as client:
        active = sorted(tool.name for tool in await client.list_tools())
        call = await client.call_tool(
            "delete_work_package", {"work_package_id": 1}, raise_on_error=False
        )
        texts = {}
        if "describe_tool" in active:
            overview = await client.call_tool("list_capabilities")
            texts["overview"] = overview.content[0].text
            for name in ("create_version", "create_user"):
                detail = await client.call_tool("describe_tool", {"tool_names": [name]})
                texts[name] = detail.content[0].text
    print(json.dumps({
        "tags": {name: sorted(tool.tags) for name, tool in all_tools().items()},
        "active": active,
        "allowed": sorted(n for n, t in all_tools().items() if allows_tool(t.tags)),
        "refused": call.is_error and "Unknown tool" in call.content[0].text,
        **texts,
    }))

asyncio.run(main())
"""


@pytest.fixture(autouse=True)
def _directory_without_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _start(switch: str | None, **settings: str) -> subprocess.CompletedProcess[str]:
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("OPENPROJECT_MCP_")
    } | {"PYTHONPATH": str(REPO)}
    if switch is not None:
        env["OPENPROJECT_MCP_ENABLE_WRITE"] = switch
    return subprocess.run(
        [sys.executable, "-c", PROBE],
        env={**env, **{f"OPENPROJECT_MCP_{k}": v for k, v in settings.items()}},
        capture_output=True,
        text=True,
    )


def _probe(switch: str | None, **settings: str) -> dict:
    result = _start(switch, **settings)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def _names(result: dict, access: str) -> list[str]:
    return sorted(name for name, tags in result["tags"].items() if access in tags)


@pytest.mark.parametrize("switch", [None, "", "false", "0", "No", "off"])
def test_server_offers_only_read_tools_by_default(switch):
    result = _probe(switch)
    assert result["active"] == result["allowed"] == _names(result, "read")
    assert result["refused"]
    assert "**Read-only:**" in result["overview"]
    for text in (result["overview"], result["create_version"]):
        assert "set OPENPROJECT_MCP_ENABLE_WRITE=true" in text


@pytest.mark.parametrize("switch", ["true", "1", "Yes", " on "])
def test_switch_offers_all_tools(switch):
    result = _probe(switch)
    assert result["active"] == result["allowed"] == sorted(result["tags"])
    assert "**Read-only:**" not in result["overview"]
    assert "**Status:** active" in result["create_version"]


@pytest.mark.parametrize(
    "include", ["write", "versions-write", "create_version", "versions,admin"]
)
def test_tag_filter_does_not_turn_writes_on(include):
    result = _probe(None, INCLUDE_TAGS=include)
    assert result["active"] == result["allowed"]
    assert not set(result["active"]) & set(_names(result, "write"))


def test_own_exclude_list_does_not_turn_writes_on():
    result = _probe(None, EXCLUDE_TAGS="versions")
    assert result["active"] == result["allowed"]
    assert result["active"] == sorted(
        name
        for name, tags in result["tags"].items()
        if "read" in tags and "versions" not in tags
    )


def test_tag_filter_narrows_the_writes_that_are_on():
    result = _probe("true", INCLUDE_TAGS="versions-write")
    assert result["active"] == ["create_version", "delete_version", "update_version"]


@pytest.mark.parametrize(
    "switch, reasons",
    [(None, ["write access is off", "filtered out"]), ("true", ["filtered out"])],
)
def test_status_names_each_reason_that_hides_a_tool(switch, reasons):
    result = _probe(switch, EXCLUDE_TAGS="admin")
    status = next(
        line
        for line in result["create_user"].splitlines()
        if line.startswith("**Status:**")
    )
    assert status.startswith("**Status:** inactive (")
    assert [
        r for r in ("write access is off", "filtered out") if r in status
    ] == reasons


def test_unclear_value_stops_the_start():
    result = _start("maybe")
    assert result.returncode != 0
    assert (
        "OPENPROJECT_MCP_ENABLE_WRITE must be true or false, not 'maybe'"
        in result.stderr.splitlines()[-1]
    )
