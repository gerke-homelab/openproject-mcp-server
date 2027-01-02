"""The live tests change data outside the test project only on request."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

LIVE_TESTS = Path(__file__).parents[1] / "integration"
MARKED_FILES = ("test_notifications.py", "test_placeholder_users.py", "test_users.py")
INSTANCE_WRITES = {
    "create_group",
    "create_placeholder_user",
    "create_user",
    "mark_all_notifications_read",
    "mark_notification_read",
    "update_my_preferences",
}


def _called(function: ast.AST) -> set[str]:
    calls = [node.func for node in ast.walk(function) if isinstance(node, ast.Call)]
    return {c.attr if isinstance(c, ast.Attribute) else ast.unparse(c) for c in calls}


def _creates_a_top_level_project(function: ast.AST) -> bool:
    calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
    return any(
        "create_project" in ast.unparse(call.func)
        and "parent_id" not in ast.unparse(call)
        for call in calls
    )


def _unmarked_writes(source: str) -> list[str]:
    tree = ast.parse(source)
    markers = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign) and "instance_writes" in ast.unparse(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    return [
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and (_called(node) & INSTANCE_WRITES or _creates_a_top_level_project(node))
        and not any(
            "instance_writes" in ast.unparse(d) or ast.unparse(d) in markers
            for d in node.decorator_list
        )
    ]


@pytest.mark.parametrize(
    "path", sorted(LIVE_TESTS.glob("*.py")), ids=lambda path: path.name
)
def test_a_live_test_that_writes_outside_the_test_project_is_marked(path):
    assert _unmarked_writes(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "body",
    [
        "await client.create_user({})",
        "await client.mark_all_notifications_read()",
        "await client.create_project({'name': 'x'})",
    ],
)
def test_the_guard_finds_an_unmarked_write(body):
    source = f"async def test_x(client):\n    {body}\n"
    assert _unmarked_writes(source) == ["test_x"]
    marked = f"@pytest.mark.instance_writes('why')\n{source}"
    assert _unmarked_writes(marked) == []


@pytest.mark.parametrize("requested", [None, "0", "1"])
def test_instance_writes_run_only_on_request(requested):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENPROJECT_")}
    env |= {"OPENPROJECT_URL": "", "OPENPROJECT_API_KEY": ""}
    if requested is not None:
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
