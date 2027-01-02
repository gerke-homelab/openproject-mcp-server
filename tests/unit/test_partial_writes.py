"""After the first write, no fault may look like a failure of the whole call.

A local HTTP server plays OpenProject and the real client talks to it. The
refusals have the form that OpenProject gives to a user without the right.
"""

import asyncio
import re
from unittest.mock import patch

import pytest
from aiohttp import web

from src.client import OpenProjectClient
from src.time_limit import SETTING, time_limit
from src.tools.work_packages import (
    CreateWorkPackageInput,
    UpdateWorkPackageInput,
    create_work_package,
    update_work_package,
)


def _refusal(status, name, message):
    return status, {
        "_type": "Error",
        "errorIdentifier": f"urn:openproject-org:api:v3:errors:{name}",
        "message": message,
    }


NO_RIGHT_TO_RELATE = _refusal(
    422,
    "PropertyConstraintViolation",
    "Work package cannot be added because you do not have edit permissions for "
    "the selected work package.",
)
NO_RIGHT_TO_SET_PARENT = _refusal(
    422,
    "PropertyIsReadOnly",
    "Parent was attempted to be written but is not writable.",
)
NO_RIGHT_TO_COMMENT = _refusal(
    403, "MissingPermission", "You are not authorized to access this resource."
)
HANG, DROP = "hang", "drop"
FAULTS = {
    "no right to relate": NO_RIGHT_TO_RELATE,
    "no right to comment": NO_RIGHT_TO_COMMENT,
    "key revoked": (401, {}),
    "not found": (404, {}),
    "conflict": (409, {}),
    "rate limit": (429, {}),
    "server error": (500, {}),
    "bad gateway": (502, "<html>"),
    "unavailable": (503, {}),
    "redirect": (302, {}),
    "hang": HANG,
    "dropped connection": DROP,
    "html page": (201, "<html>sign in</html>"),
    "empty body": (201, ""),
    "null": (201, None),
    "list": (201, [1]),
    "other object": (201, {"a": 1}),
    "embedded null": (201, {"id": 5, "_embedded": None}),
    "embedded list": (201, {"id": 5, "_embedded": [1]}),
    "end null": (201, {"id": 5, "_embedded": {"from": None}}),
}


class Server:
    """Creates and updates work package #42; ``faults`` maps a step to an answer.

    A number as the answer is a delay before the normal answer.
    """

    def __init__(self, seconds=10.0, **faults):
        self.seconds = seconds
        self.faults = faults
        self.steps = []

    def _step(self, request):
        path = request.path.removeprefix("/api/v3/work_packages")
        for end in ("form", "relations", "activities"):
            if path.endswith(f"/{end}"):
                return end
        return {"POST": "create", "PATCH": "update"}.get(request.method, "read")

    async def _answer(self, request):
        step = self._step(request)
        self.steps.append(step)
        body = await request.json() if request.can_read_body else {}
        fault = self.faults.get(step)
        if fault == HANG:
            await asyncio.sleep(30)
        if isinstance(fault, float):
            await asyncio.sleep(fault)
        if fault == DROP:
            request.transport.abort()
        if isinstance(fault, tuple):
            status, content = fault
            headers = {"Location": "/login", "Retry-After": "3600"}
            if isinstance(content, str):
                return web.Response(status=status, text=content, headers=headers)
            return web.json_response(content, status=status, headers=headers)
        if step == "read" and "filters" in request.query:
            found = [
                {"id": int(i), "_links": {"addRelation": {"href": "x"}}}
                for i in re.findall(r'"(\d+)"', request.query["filters"])
            ]
            return web.json_response({"_embedded": {"elements": found}})
        if step == "form":
            return web.json_response({"_embedded": {"schema": {}}})
        if step == "activities":
            return web.json_response({"id": 9, "comment": body["comment"]})
        return web.json_response({"id": 42, "lockVersion": 1, **body})

    async def run(self, tool, argument):
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self._answer)
        runner = web.AppRunner(app, shutdown_timeout=0.01)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        client = OpenProjectClient(base_url=f"http://127.0.0.1:{port}", api_key="k")
        try:
            with (
                patch("src.tools.work_packages.get_client", return_value=client),
                time_limit(self.seconds),
            ):
                return await tool(argument)
        finally:
            await runner.cleanup()


SHORT_LIMIT = 2.0


@pytest.fixture(autouse=True)
def short_minimum(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "MIN_WRITE_TIME", 0.1)


RELATIONS = [{"type": "follows", "to_id": 12}, {"type": "blocks", "to_id": 13}]


def _update_with_comment():
    return UpdateWorkPackageInput(work_package_id=42, subject="new", comment="Done")


def _create(**fields):
    return CreateWorkPackageInput(project_id=1, subject="new", type_id=1, **fields)


@pytest.mark.parametrize("fault", FAULTS)
async def test_fault_after_the_create_gives_the_id_and_forbids_a_repeat(fault):
    limit = {"seconds": SHORT_LIMIT} if fault == "hang" else {}
    server = Server(relations=FAULTS[fault], **limit)
    text = await server.run(create_work_package, _create(relations=RELATIONS))
    assert server.steps.count("create") == 1
    first_line = text.splitlines()[0]
    assert "Work package #42 was created" in first_line
    assert "Do not repeat create_work_package" in first_line
    assert "✅" not in text


@pytest.mark.parametrize("fault", FAULTS)
async def test_fault_after_the_update_says_that_the_update_is_done(fault):
    limit = {"seconds": SHORT_LIMIT} if fault == "hang" else {}
    server = Server(activities=FAULTS[fault], **limit)
    text = await server.run(update_work_package, _update_with_comment())
    assert server.steps.count("update") == 1
    first_line = text.splitlines()[0]
    assert "Work package #42" in first_line
    assert "updated" in first_line
    assert "Failed to update" not in text
    assert "**Comment**: added" not in text


async def test_user_without_the_right_to_set_a_parent_gets_no_work_package():
    server = Server(create=NO_RIGHT_TO_SET_PARENT)
    text = await server.run(
        create_work_package, _create(parent_id=7, relations=RELATIONS)
    )
    assert server.steps == ["read", "form", "create"]
    assert "Failed to create work package" in text
    assert "Parent was attempted to be written but is not writable" in text
    assert "No relation was created" in text


async def test_user_without_the_right_to_relate_is_told_the_reason():
    server = Server(relations=NO_RIGHT_TO_RELATE)
    text = await server.run(create_work_package, _create(relations=RELATIONS))
    assert server.steps.count("relations") == len(RELATIONS)
    assert text.count("do not have edit permissions") == len(RELATIONS)


async def test_user_without_the_right_to_update_posts_no_comment():
    server = Server(update=NO_RIGHT_TO_COMMENT)
    text = await server.run(update_work_package, _update_with_comment())
    assert "activities" not in server.steps
    assert "The comment was not added" in text


async def test_time_limit_that_cuts_a_relation_names_what_is_stored_and_what_is_not():
    server = Server(seconds=SHORT_LIMIT, relations=HANG)
    text = await server.run(create_work_package, _create(relations=RELATIONS))
    first, *_, second = [line for line in text.splitlines() if "❌" in line][1:]
    assert "Work package #42 was created" in text.splitlines()[0]
    assert "Tried to create relation '#42 follows #12'" in first
    assert "result is unknown" in first
    assert "Not sent: #42 blocks #13" in second
    assert SETTING in text
    assert server.steps.count("relations") == 1


async def test_relation_without_time_for_an_answer_is_not_sent(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "MIN_WRITE_TIME", 2.0)
    server = Server(seconds=3.0, create=1.2)
    text = await server.run(create_work_package, _create(relations=RELATIONS))
    assert server.steps == ["read", "form", "create"]
    assert "Work package #42 was created" in text.splitlines()[0]
    assert "This request wrote nothing" in text
    assert "Not sent: #42 blocks #13" in text
    for other in (12, 13):
        assert f'"to_id": {other}' in text


async def test_time_limit_that_cuts_the_comment_says_that_its_result_is_unknown():
    server = Server(seconds=SHORT_LIMIT, activities=HANG)
    text = await server.run(update_work_package, _update_with_comment())
    assert "Work package #42 was updated" in text.splitlines()[0]
    assert "Tried to add comment" in text
    assert "result is unknown" in text
    assert SETTING in text


async def test_comment_without_time_for_an_answer_is_not_sent(monkeypatch):
    monkeypatch.setattr(OpenProjectClient, "MIN_WRITE_TIME", 2.0)
    server = Server(seconds=3.0, update=1.2)
    text = await server.run(update_work_package, _update_with_comment())
    assert "activities" not in server.steps
    assert "Work package #42 was updated" in text.splitlines()[0]
    assert "This request wrote nothing" in text
    assert "call add_work_package_comment" in text


async def test_time_limit_that_cuts_the_update_sends_no_comment():
    server = Server(seconds=SHORT_LIMIT, update=HANG)
    text = await server.run(update_work_package, _update_with_comment())
    assert "activities" not in server.steps
    assert "Tried to update work package" in text
    assert "The comment was not added" in text


async def test_time_limit_that_cuts_the_create_sends_no_relation():
    server = Server(seconds=SHORT_LIMIT, create=HANG)
    text = await server.run(create_work_package, _create(relations=RELATIONS))
    assert server.steps == ["read", "form", "create"]
    assert "Tried to create work package" in text
    assert "No relation was created" in text
