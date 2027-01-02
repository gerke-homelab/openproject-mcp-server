"""A delete that runs in the background is reported as done only when it is done."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from tool_failure import failure

from src.client import OpenProjectAPIError
from src.tools.placeholder_users import delete_placeholder_user
from src.tools.projects import delete_project
from src.utils import background_delete

GONE = OpenProjectAPIError("API Error 404: not found", "", 404)
TOOLS = [
    pytest.param(delete_project, "projects", "project", id="project"),
    pytest.param(
        delete_placeholder_user,
        "placeholder_users",
        "placeholder_user",
        id="placeholder-user",
    ),
]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(background_delete, "_WAITS", (0, 0, 0))


async def _delete(tool, module, resource, reads) -> tuple[str, AsyncMock]:
    client = AsyncMock()
    read = getattr(client, f"get_{resource}")
    read.side_effect = reads
    with patch(f"src.tools.{module}.get_client", return_value=client):
        text = await tool(5)
    getattr(client, f"delete_{resource}").assert_awaited_once_with(5)
    return text, read


@pytest.mark.parametrize(("tool", "module", "resource"), TOOLS)
@pytest.mark.parametrize("reads_before", [0, 2])
async def test_a_finished_delete_is_reported_as_done(
    tool, module, resource, reads_before
):
    text, read = await _delete(tool, module, resource, [{}] * reads_before + [GONE])
    assert text.startswith("✅")
    assert "#5 is deleted." in text
    assert read.await_count == reads_before + 1


@pytest.mark.parametrize(("tool", "module", "resource"), TOOLS)
@pytest.mark.parametrize(
    ("reads", "state"),
    [
        ([{}, {}, {}], "was still there a few seconds later"),
        (
            [OpenProjectAPIError("API Error 403: no", "", 403)],
            "could not be read afterwards (API error 403)",
        ),
        ([OSError("no network")], "could not be read afterwards"),
    ],
)
async def test_an_unfinished_delete_says_how_to_check_it(
    tool, module, resource, reads, state
):
    text, _ = await _delete(tool, module, resource, reads)
    assert "is deleted" not in text.split("Check later")[0]
    assert "accepted the delete" in text
    assert state in text
    assert f"`get_{resource}(" in text
    assert f"`delete_{resource}(" in text


async def test_a_read_that_hangs_does_not_hold_the_answer(monkeypatch):
    monkeypatch.setattr(background_delete, "_MAX_SECONDS", 0.01)

    async def hang():
        await asyncio.sleep(60)

    text = await background_delete.report_background_delete(
        "Project #5", hang, "get_project(project_id=5)", "delete_project(project_id=5)"
    )
    assert "could not be read afterwards" in text


async def test_a_refused_delete_is_not_read_again():
    client = AsyncMock()
    client.delete_project.side_effect = OpenProjectAPIError("API Error 403", "", 403)
    with patch("src.tools.projects.get_client", return_value=client):
        text = await failure(delete_project(5))
    assert "Failed to delete project: API Error 403" in text
    client.get_project.assert_not_awaited()
