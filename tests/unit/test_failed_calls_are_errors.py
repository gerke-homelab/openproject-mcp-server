"""Each tool marks a failed call as an error, which MCP sends as ``isError``."""

from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from src.client import (
    OpenProjectAPIError,
    OpenProjectError,
    UnconfirmedWriteError,
    ValueNotStoredError,
)
from src.server import mcp
from src.tool_registry import all_tools
from src.utils.tool_errors import tool_errors

WITHOUT_REQUEST = {"describe_tool", "list_capabilities"}

ARGUMENTS: dict[str, dict[str, Any]] = {
    "create_membership": {"project_id": 1, "user_id": 1, "role_ids": [1]},
    "update_document": {"document_id": 1, "description": "d"},
    "update_membership": {"membership_id": 1, "role_ids": [1]},
    "update_my_preferences": {"time_zone": "Etc/UTC"},
    "update_news": {"news_id": 1, "title": "t"},
    "update_project": {"project_id": 1, "name": "n"},
    "update_query": {"query_id": 1, "name": "n"},
    "update_time_entry": {"time_entry_id": 1, "hours": 1},
    "update_work_package": {"work_package_id": 1, "subject": "s"},
    "update_work_package_relation": {"relation_id": 1, "description": "d"},
}

TEXT_BY_NAME = {
    "filename": "a.txt",
    "file_content_base64": "YQ==",
    "remind_at": "2030-01-01T09:00:00Z",
}


def _example(schema: dict, definitions: dict, name: str = "") -> Any:
    """Return the smallest value that a JSON schema accepts."""
    if "$ref" in schema:
        return _example(definitions[schema["$ref"].rpartition("/")[2]], definitions)
    if "anyOf" in schema:
        return _example(schema["anyOf"][0], definitions, name)
    if "const" in schema or "enum" in schema:
        return schema.get("const") or schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        return {
            field: _example(schema["properties"][field], definitions, field)
            for field in schema.get("required", [])
        }
    if kind == "array":
        return [_example(schema["items"], definitions)]
    if kind == "string":
        is_date = schema.get("format") == "date" or "date" in name or "_on" in name
        return TEXT_BY_NAME.get(name, "2030-01-07" if is_date else "text")
    return {"integer": 1, "number": 1, "boolean": True}[kind]


def _arguments(name: str, schema: dict) -> dict[str, Any]:
    arguments: dict[str, Any] = _example(schema, schema.get("$defs", {}))
    if name in ARGUMENTS:
        return {"input": ARGUMENTS[name]} if "input" in arguments else ARGUMENTS[name]
    return arguments


class RefusingClient:
    """An OpenProject client whose every request is refused."""

    def __getattr__(self, name: str) -> Any:
        async def refuse(*args: Any, **kwargs: Any) -> None:
            raise OpenProjectAPIError("API Error 401: no such key", "", 401)

        return refuse


@pytest.mark.parametrize("name", sorted(set(all_tools()) - WITHOUT_REQUEST))
async def test_refused_request_is_an_error_result(name, monkeypatch):
    async with Client(mcp) as client:
        tool: Any = await mcp.get_tool(name)
        monkeypatch.setattr(f"{tool.fn.__module__}.get_client", RefusingClient)
        result = await client.call_tool(
            name, _arguments(name, tool.parameters), raise_on_error=False
        )
    text = result.content[0].text
    assert "API Error 401: no such key" in text
    assert result.is_error
    assert "❌ Error" not in text


REPORT = {"project_id": 1, "from_date": "2030-01-08", "to_date": "2030-01-07"}


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("list_work_packages", {"percentage_done_min": -1}, "percentage_done_min must"),
        (
            "list_work_packages",
            {"percentage_done_max": 101},
            "percentage_done_max must",
        ),
        ("search_work_packages", {"query": " "}, "Search query cannot be empty"),
        ("list_overdue_work_packages", {"page_size": 0}, "page_size must be"),
        ("list_work_packages_due_soon", {"days": 0}, "days must be at least 1"),
        ("list_work_packages_due_soon", {"days": 366}, "days cannot exceed 365"),
        ("list_work_packages_due_soon", {"page_size": 101}, "page_size must be"),
        ("list_unassigned_work_packages", {"page_size": 0}, "page_size must be"),
        ("list_work_packages_created_recently", {"days": 0}, "days must be at least"),
        ("list_work_packages_created_recently", {"days": 366}, "days cannot exceed"),
        ("list_work_packages_created_recently", {"page_size": 0}, "page_size must be"),
        ("list_high_priority_work_packages", {"page_size": 0}, "page_size must be"),
        ("list_work_packages_nearly_complete", {"min_percentage": 0}, "min_percentage"),
        ("list_work_packages_nearly_complete", {"page_size": 0}, "page_size must be"),
        ("generate_weekly_report", {"input": REPORT}, "from_date must be before"),
        ("get_report_data", {"input": REPORT}, "from_date must be before"),
    ],
)
async def test_refused_argument_is_an_error_result(
    name, arguments, message, monkeypatch
):
    async with Client(mcp) as client:
        tool: Any = await mcp.get_tool(name)
        monkeypatch.setattr(f"{tool.fn.__module__}.get_client", RefusingClient)
        result = await client.call_tool(name, arguments, raise_on_error=False)
    assert message in result.content[0].text
    assert result.is_error


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ValueError("bad"), "Failed to add it: bad"),
        (OpenProjectError("Timeout"), "Failed to add it: Timeout"),
        (UnconfirmedWriteError("No answer."), "Tried to add it. No answer."),
        (ValueNotStoredError("It was created, but.", {}), "It was created, but."),
        (ToolError("Nothing to add"), "Nothing to add"),
    ],
)
def test_error_says_what_was_tried_and_keeps_its_cause(error, message):
    with pytest.raises(ToolError) as caught, tool_errors("add it"):
        raise error
    assert str(caught.value) == message
    assert error in (caught.value, caught.value.__cause__)


def test_defect_in_a_tool_goes_to_the_log_and_not_to_the_caller(caplog):
    with pytest.raises(ToolError) as caught, tool_errors("add it"):
        {}["internal detail"]
    text = str(caught.value)
    assert text.startswith("Tried to add it, and stopped at an unexpected KeyError.")
    assert "before you repeat it" in text
    assert "internal detail" not in text
    assert "KeyError: 'internal detail'" in caplog.text


async def test_exception_outside_the_tool_does_not_show_its_text():
    tool = await mcp.get_tool("list_capabilities")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("internal detail")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(tool), "run", fail)
        async with Client(mcp) as client:
            result = await client.call_tool("list_capabilities", raise_on_error=False)
    assert result.is_error
    assert "list_capabilities" in result.content[0].text
    assert "internal detail" not in result.content[0].text
