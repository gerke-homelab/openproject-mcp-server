"""GitHub Actions access: chosen workflows read as one bot, everything else is refused."""

import pytest
from fastmcp import Client
from remote_harness import (
    GITHUB_KEYS_FROM_ENVIRONMENT,
    GITHUB_WORKFLOW,
    START,
    RemoteServer,
    ask,
    whoami,
)

from src.github_actions import GITHUB_ISSUER


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    server = RemoteServer(
        tmp_path_factory.mktemp("github"), GITHUB_KEYS_FROM_ENVIRONMENT + START
    )
    try:
        server.start()
        server.wait_until_ready()
        yield server
    finally:
        server.stop()


def job_token(server, **changes):
    claims = {
        "iss": GITHUB_ISSUER,
        "aud": server.url,
        "sub": "repo:octo/repo:ref:refs/heads/main",
        "repository_owner_id": "1001",
        "repository_id": "2001",
        "workflow_ref": GITHUB_WORKFLOW,
        "event_name": "schedule",
    } | changes
    return server.idp.sign({k: v for k, v in claims.items() if v is not None})


async def test_an_allowed_job_reads_as_the_bot(server):
    async with Client(f"{server.url}/mcp", auth=job_token(server)) as client:
        assert await whoami(client) == "github-bot"


async def test_an_allowed_job_has_no_write_tool(server):
    async with Client(f"{server.url}/mcp", auth=job_token(server)) as client:
        tools = await client.list_tools()
        server.openproject.callers.clear()
        refused = await ask(
            client, "delete_work_package", {"work_package_id": 1}, fails=True
        )
    names = {tool.name for tool in tools}
    assert "list_work_packages" in names
    assert not names & {"create_work_package", "delete_work_package", "add_watcher"}
    assert "deleted" not in refused
    assert server.openproject.callers == []


@pytest.mark.parametrize(
    "change",
    [
        {"repository_owner_id": "9"},
        {"repository_id": "9"},
        {"repository_id": None},
        {"workflow_ref": GITHUB_WORKFLOW.replace("agent", "other")},
        {"workflow_ref": GITHUB_WORKFLOW.replace("heads/main", "heads/topic")},
        {"workflow_ref": None, "job_workflow_ref": GITHUB_WORKFLOW},
        {"aud": "https://github.com/octo"},
        {"iss": "https://token.example.com"},
        {"exp": 1},
        {"event_name": None},
        {"event_name": "pull_request"},
        {"event_name": "pull_request_target"},
        {"event_name": "pull_request_review"},
        {"event_name": "pull_request_review_comment"},
        {"event_name": "workflow_run"},
    ],
    ids=str,
)
def test_any_other_job_is_refused(server, change):
    assert server.post(job_token(server)).status_code == 200
    assert server.post(job_token(server, **change)).status_code == 401
