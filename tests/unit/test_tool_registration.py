"""Each public function in src/tools is a tool that list_capabilities shows."""

import ast
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

LIST_TOOL_FUNCTIONS = """
import asyncio, json
from src.server import mcp
from src.tool_registry import all_tools
shown = all_tools()
tools = [tool for tool in asyncio.run(mcp.list_tools()) if tool.name in shown]
print(json.dumps([f"{tool.fn.__module__}.{tool.fn.__name__}" for tool in tools]))
"""


def _functions(
    nodes: Iterable[ast.AST],
) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Yield the functions of a module, also those in an if or try block."""
    for node in nodes:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node
        elif not isinstance(node, ast.ClassDef):
            yield from _functions(ast.iter_child_nodes(node))


def _module_name(path: Path, root: Path) -> str:
    """Return the name that Python gives the module, which has no ``__init__``."""
    parts = path.relative_to(root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _public_functions(root: Path) -> dict[str, str]:
    """Return the file and line of each public function in src/tools, by full name."""
    functions = {
        f"{_module_name(path, root)}.{node.name}": (
            f"{path.relative_to(root).as_posix()}:{node.lineno}"
        )
        for path in sorted((root / "src" / "tools").rglob("*.py"))
        for node in _functions([ast.parse(path.read_text(encoding="utf-8"))])
        if not node.name.startswith("_")
    }
    assert functions, f"No tool function found in {root / 'src' / 'tools'}"
    return functions


def _tool_functions(root: Path) -> set[str]:
    """Import the server in a new interpreter and return the functions of its tools.

    A tool that is not in the registry of ``tracked_tool`` is left out, because
    ``list_capabilities`` does not show it.

    In this process, each test that imports a tool module registers its tools.
    """
    result = subprocess.run(
        [sys.executable, "-c", LIST_TOOL_FUNCTIONS],
        cwd=root,
        env={
            **os.environ,
            "OPENPROJECT_MCP_INCLUDE_TAGS": "",
            "OPENPROJECT_MCP_EXCLUDE_TAGS": "",
            "PYTHONPATH": str(root),
            "PYTHONUTF8": "1",
        },
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0 and result.stdout, (
        f"The import of src.server failed:\n{result.stderr}"
    )
    return set(json.loads(result.stdout.splitlines()[-1]))


def functions_without_a_tool(root: Path) -> list[str]:
    tool_functions = _tool_functions(root)
    return [
        f"{place} {name.rpartition('.')[2]}"
        for name, place in _public_functions(root).items()
        if name not in tool_functions
    ]


def test_each_public_function_in_src_tools_is_a_tool_that_is_shown():
    without_tool = functions_without_a_tool(ROOT)
    assert not without_tool, (
        "The server has no tool for these functions, or list_capabilities does not "
        "show it. Decorate each tool with @tracked_tool(tags=...), not with "
        "@mcp.tool, and add its module to the import block in src/server.py. If "
        "there is another decorator below @tracked_tool, it must use "
        "functools.wraps, or the tool gets the name of the wrapper. If a function "
        "is a helper, start its name with an underscore or move it to src/utils:\n"
        + "\n".join(without_tool)
    )


TOOL = '''
from src.server import mcp
from src.tool_registry import tracked_tool


@{decorator}(tags={{"read", "{name}"}})
async def {name}() -> str:
    """Probe."""
    return ""
'''

OTHER_FUNCTIONS = '''
def _without_wraps(function):
    async def wrapper() -> str:
        """Probe."""
        return await function()

    return wrapper


@tracked_tool(tags={"read"})
@_without_wraps
async def decorated_without_wraps() -> str:
    return ""


async def not_decorated() -> str:
    return ""


if True:

    @tracked_tool(tags={"read"})
    async def shown_from_an_if_block() -> str:
        """Probe."""
        return ""

    async def not_decorated_in_an_if_block() -> str:
        return ""
'''


def test_function_without_a_tool_that_is_shown_is_found(tmp_path):
    shutil.copytree(ROOT / "src", tmp_path / "src")
    tools = tmp_path / "src" / "tools"
    (tools / "new_module.py").write_text(
        TOOL.format(name="in_a_module_that_is_not_imported", decorator="tracked_tool"),
        encoding="utf-8",
    )
    package = tools / "new_package"
    package.mkdir()
    (package / "__init__.py").write_text(
        TOOL.format(name="shown_from_a_package", decorator="tracked_tool"),
        encoding="utf-8",
    )
    with (tools / "wiki.py").open("a", encoding="utf-8") as wiki:
        wiki.write("\nimport src.tools.new_package\n")
        wiki.write(TOOL.format(name="shown", decorator="tracked_tool"))
        wiki.write(TOOL.format(name="plain_mcp_tool", decorator="mcp.tool"))
        wiki.write(OTHER_FUNCTIONS)

    found = [line.rpartition(" ")[2] for line in functions_without_a_tool(tmp_path)]

    assert found == [
        "in_a_module_that_is_not_imported",
        "plain_mcp_tool",
        "decorated_without_wraps",
        "not_decorated",
        "not_decorated_in_an_if_block",
    ]


def test_folder_without_tools_is_an_error(tmp_path):
    with pytest.raises(AssertionError, match="No tool function found"):
        _public_functions(tmp_path)
