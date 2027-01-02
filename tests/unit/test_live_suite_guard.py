"""The live tests change data outside the test project only on request."""

import ast
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

LIVE_TESTS = Path(__file__).parents[1] / "integration"
MARKED_FILES = ("test_notifications.py", "test_placeholder_users.py", "test_users.py")
WRITE = re.compile(
    r"(add|assign|create|delete|execute|mark|remove|set|star|unassign|unstar|update"
    r"|upload)_\w+"
)
STAYS_IN_TEST_PROJECT = re.compile(
    r"\w+_(activity|attachment|comment|cost_entry|custom_action|file_links?|membership"
    r"|news|query|relation|reminder|time_entry|version|watcher|work_package"
    r"|work_package_parent)|(update|delete)_project"
)
Function = ast.FunctionDef | ast.AsyncFunctionDef


def _calls(nodes: list[Function]) -> Iterator[tuple[str, ast.Call]]:
    """Return each call with the name of its method, function or called tool.

    A call of an own helper or of a fixture is left out: its body is in ``nodes``.
    """
    own = {n.name for node in nodes for n in ast.walk(node) if isinstance(n, Function)}
    own |= {n.arg for node in nodes for n in ast.walk(node) if isinstance(n, ast.arg)}
    for node in nodes:
        for call in ast.walk(node):
            if not isinstance(call, ast.Call):
                continue
            name = ast.unparse(call.func).rpartition(".")[2]
            if name == "call_tool" and call.args:
                yield ast.unparse(call.args[0]).strip("'"), call
            elif not (isinstance(call.func, ast.Name) and name in own):
                yield name, call


def _has_parent(call: ast.Call) -> bool:
    given = [
        (key.value, value)
        for node in ast.walk(call)
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values, strict=True)
        if isinstance(key, ast.Constant)
    ]
    given += [(k.arg, k.value) for k in ast.walk(call) if isinstance(k, ast.keyword)]
    return any(
        name == "parent_id" and ast.unparse(value) != "None" for name, value in given
    )


def _writes_outside(name: str, call: ast.Call) -> bool:
    if name == "_request":
        method, path = (ast.unparse(argument) for argument in call.args[:2])
        stays = path.endswith("/form'") or "/projects/{project_id}/" in path
        return method != "'GET'" and not stays
    if name == "create_project":
        return not _has_parent(call)
    return bool(WRITE.fullmatch(name) and not STAYS_IN_TEST_PROJECT.fullmatch(name))


def _with_helpers(test: Function, helpers: dict[str, Function]) -> list[Function]:
    """Return a test, and the helpers and fixtures of the suite that it uses."""
    found = [test]
    for function in found:
        names = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
        names |= {n.arg for n in ast.walk(function) if isinstance(n, ast.arg)}
        found += [f for n, f in helpers.items() if n in names and f not in found]
    return found


def _is_marked(decorators: list[ast.expr], markers: set[str]) -> bool:
    shown = [ast.unparse(decorator) for decorator in decorators]
    return any("instance_writes" in text or text in markers for text in shown)


def _unmarked_writes(source: str, conftest: str = "") -> list[str]:
    body = ast.parse(source).body
    shared = ast.parse(conftest).body
    markers = {
        ast.unparse(node.targets[0])
        for node in body
        if isinstance(node, ast.Assign) and "instance_writes" in ast.unparse(node.value)
    }
    classes = [node for node in body if isinstance(node, ast.ClassDef)]
    unmarked = [c for c in classes if not _is_marked(c.decorator_list, markers)]
    functions = [n for n in body if isinstance(n, Function)]
    functions += [n for c in unmarked for n in c.body if isinstance(n, Function)]
    helpers = {
        n.name: n
        for n in [*shared, *functions]
        if isinstance(n, Function) and not n.name.startswith("test_")
    }
    return [
        test.name
        for test in functions
        if test.name.startswith("test_")
        and not _is_marked(test.decorator_list, markers)
        and any(
            _writes_outside(name, call)
            for name, call in _calls(_with_helpers(test, helpers))
        )
    ]


@pytest.mark.parametrize(
    "path", sorted(LIVE_TESTS.glob("test_*.py")), ids=lambda path: path.name
)
def test_a_live_test_that_writes_outside_the_test_project_is_marked(path):
    conftest = (LIVE_TESTS / "conftest.py").read_text(encoding="utf-8")
    assert _unmarked_writes(path.read_text(encoding="utf-8"), conftest) == []


@pytest.mark.parametrize(
    "call",
    [
        "client.create_user({})",
        "client.update_user(5, {})",
        "client.delete_placeholder_user(5)",
        "client.mark_all_notifications_read()",
        "client.update_my_preferences({})",
        "client.create_something_new({})",
        "client.create_project({'name': 'x'})",
        "client.create_project({'name': 'parent_id'})",
        "client.create_project({'name': 'x', 'parent_id': None})",
        "create_project(CreateProjectInput(name='x', parent_id=None))",
        "client._request('DELETE', '/users/5')",
        "call_tool('mark_all_notifications_read')",
    ],
)
def test_the_guard_finds_an_unmarked_write(call):
    test = f"async def test_x(client):\n    await {call}\n"
    in_class = "class TestX:\n" + "".join(f"    {line}\n" for line in test.splitlines())
    by_helper = (
        f"async def helper(client):\n    await {call}\n"
        "async def test_x(client):\n    await helper(client)\n"
    )
    by_fixture = f"async def made(client):\n    await {call}\nasync def test_x(made):\n    pass\n"
    mark = "@pytest.mark.instance_writes('why')\n"
    for source in (test, in_class, by_helper, by_fixture):
        assert _unmarked_writes(source) == ["test_x"], source
    for source in (test, in_class):
        assert _unmarked_writes(mark + source) == []
    assert _unmarked_writes(mark + by_helper) == ["test_x"]


@pytest.mark.parametrize(
    "call",
    [
        "client.create_project({'name': 'x', 'parent_id': project_id})",
        "create_project(CreateProjectInput(name='x', parent_id=project_id))",
        "client.create_work_package({'project': project_id})",
        "client._request('GET', '/spec.json')",
        "client._request('POST', f'/work_packages/{wp_id}/form', {})",
        "client._request('POST', f'/projects/{project_id}/work_packages', {})",
        "call_tool('list_users')",
    ],
)
def test_the_guard_accepts_work_in_the_test_project(call):
    assert _unmarked_writes(f"async def test_x(client):\n    await {call}\n") == []


@pytest.mark.parametrize("requested", ["", "0", "1"])
def test_instance_writes_run_only_on_request(requested):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENPROJECT_")}
    env |= {"OPENPROJECT_URL": "", "OPENPROJECT_API_KEY": ""}
    env["OPENPROJECT_TEST_INSTANCE_WRITES"] = requested
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *("-m", "instance_writes", "-rs", "-q", "-p", "no:cacheprovider"),
            *(str(LIVE_TESTS / name) for name in MARKED_FILES),
        ],
        env=env,
        cwd=LIVE_TESTS.parents[1],
        capture_output=True,
        text=True,
        timeout=60,
    )
    skipped_by_marker = run.stdout.count("Set OPENPROJECT_TEST_INSTANCE_WRITES=1")
    if requested == "1":
        assert skipped_by_marker == 0
        assert "must be set to run integration tests" in run.stdout
    else:
        assert skipped_by_marker > 0
        assert "must be set to run integration tests" not in run.stdout
