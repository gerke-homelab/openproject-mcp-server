"""One call that makes several writes must say which of them happened."""

import json
import re
from unittest.mock import patch

import pytest
from fastmcp import Client
from pydantic import ValidationError
from tool_failure import failure

from src.client import (
    OpenProjectAPIError,
    OpenProjectClient,
    OpenProjectError,
    UnconfirmedWriteError,
)
from src.server import mcp
from src.tools.relations import CreateRelationInput, create_work_package_relation
from src.tools.work_packages import (
    CreateWorkPackageInput,
    UpdateWorkPackageInput,
    create_work_package,
    update_work_package,
)

CREATE = "POST /work_packages"
UPDATE = "PATCH /work_packages/42"
COMMENT = "POST /work_packages/42/activities"
RELATE = "POST /work_packages/42/relations"
WORK_PACKAGE = {
    "id": 42,
    "subject": "new",
    "_links": {
        "parent": {"href": "/api/v3/work_packages/7"},
        "project": {"href": "/api/v3/projects/1"},
        "type": {"href": "/api/v3/types/1"},
    },
    "_embedded": {"parent": {"id": 7, "subject": "Epic"}},
}


def _target(wp_id, can_relate=True):
    links = {"self": {"href": f"/api/v3/work_packages/{wp_id}"}}
    if can_relate:
        links["addRelation"] = {"href": f"/api/v3/work_packages/{wp_id}/relations"}
    return {"id": wp_id, "_links": links}


class FakeServer:
    """Answers the client's requests; an exception as the answer is raised."""

    def __init__(self, **answers):
        self.answers = {CREATE: WORK_PACKAGE, UPDATE: WORK_PACKAGE, **answers}
        self.requests = []
        self.endpoints = []

    async def request(self, method, endpoint, data=None):
        key = f"{method} {endpoint.split('?')[0]}"
        self.requests.append((key, data))
        self.endpoints.append(endpoint)
        is_relation = key.endswith("/relations")
        answer = self.answers.get("relation" if is_relation else key)
        if callable(answer):
            answer = answer(key, data)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if is_relation:
            return self.relation(key, data)
        if key == COMMENT:
            return {"id": 900, "comment": data["comment"]}
        if key == "GET /work_packages":
            ids = re.findall(r"%22(\d+)%22", endpoint)
            return {"_embedded": {"elements": [_target(int(i)) for i in ids]}}
        return {"id": 42, "lockVersion": 3}

    @staticmethod
    def ends(key, data):
        return int(key.split("/")[2]), int(data["_links"]["to"]["href"].split("/")[-1])

    @classmethod
    def relation(cls, key, data):
        source, target = cls.ends(key, data)
        return {
            "id": 1000 + (source if target == 42 else target),
            "type": data["type"],
            "lag": data.get("lag"),
            "description": data.get("description"),
            "_links": {
                "from": {"href": f"/api/v3/work_packages/{source}"},
                "to": {"href": f"/api/v3/work_packages/{target}"},
            },
            "_embedded": {
                "from": {"id": source, "subject": f"other {source}"},
                "to": {"id": target, "subject": f"other {target}"},
            },
        }

    def sent(self, key):
        return [data for sent_key, data in self.requests if sent_key == key]

    @property
    def writes(self):
        return [
            key
            for key, _ in self.requests
            if not key.startswith("GET") and not key.endswith("/form")
        ]

    async def run(self, tool, argument):
        client = OpenProjectClient(base_url="https://op.test", api_key="k")
        client._request = self.request  # type: ignore[method-assign]
        with patch(f"{tool.__module__}.get_client", return_value=client):
            return await tool(argument)


def _create(**fields):
    return CreateWorkPackageInput(project_id=1, subject="new", type_id=1, **fields)


def _update(**fields):
    return UpdateWorkPackageInput(work_package_id=42, **fields)


def _calls(text, tool):
    """Return the arguments of each call to ``tool`` that the text spells out."""
    return [json.loads(found) for found in re.findall(rf"{tool} (\{{.*\}})", text)]


async def test_create_sends_the_parent_in_the_create_request():
    server = FakeServer()
    text = await server.run(create_work_package, _create(parent_id=7))
    assert server.writes == [CREATE]
    assert server.sent(CREATE)[0]["_links"]["parent"] == {
        "href": "/api/v3/work_packages/7"
    }
    assert "**Parent**: #7 Epic" in text


async def test_create_without_relations_sends_no_extra_request():
    server = FakeServer()
    await server.run(create_work_package, _create())
    assert [key for key, _ in server.requests] == [f"{CREATE}/form", CREATE]


async def test_create_reports_a_parent_that_was_not_stored():
    server = FakeServer(**{CREATE: {"id": 42, "subject": "new"}})
    text = await failure(server.run(create_work_package, _create(parent_id=7)))
    assert "Work package #42 was created" in text
    assert "parent: asked for id 7, stored nothing" in text
    assert "✅" not in text


DIRECTIONS = {
    "relates to": (42, "relates", 12),
    "blocks": (42, "blocks", 12),
    "blocked by": (12, "blocks", 42),
    "precedes": (42, "precedes", 12),
    "follows": (42, "follows", 12),
    "duplicates": (42, "duplicates", 12),
    "duplicated by": (12, "duplicates", 42),
    "includes": (42, "includes", 12),
    "part of": (42, "partof", 12),
    "requires": (42, "requires", 12),
    "required by": (12, "requires", 42),
}


@pytest.mark.parametrize(("words", "stored"), DIRECTIONS.items())
async def test_relation_reads_from_the_side_of_the_new_work_package(words, stored):
    server = FakeServer()
    text = await server.run(
        create_work_package, _create(relations=[{"type": words, "to_id": 12}])
    )
    from_id, api_type, to_id = stored
    assert server.sent(f"POST /work_packages/{from_id}/relations") == [
        {"type": api_type, "_links": {"to": {"href": f"/api/v3/work_packages/{to_id}"}}}
    ]
    assert f"#42 {words} #12: other 12 (relation #1012" in text
    assert "❌" not in text


async def test_relation_sends_lag_and_description():
    server = FakeServer()
    relation = {"type": "follows", "to_id": 12, "lag": 2, "description": "why"}
    text = await server.run(create_work_package, _create(relations=[relation]))
    sent = server.sent(RELATE)[0]
    assert (sent["lag"], sent["description"]) == (2, "why")
    assert "(relation #1012, lag 2 days)" in text


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"relations": [{"type": "bogus", "to_id": 12}]}, "blocked by"),
        ({"relations": [{"type": "blocks", "to_id": 0}]}, "greater than 0"),
        ({"relations": [{"type": "blocks", "to_id": 12, "lag": 1}]}, "lag"),
        (
            {
                "relations": [
                    {"type": "blocks", "to_id": 12},
                    {"type": "relates to", "to_id": 12},
                ]
            },
            "one relation.*#12",
        ),
        (
            {"parent_id": 7, "relations": [{"type": "relates to", "to_id": 7}]},
            "parent",
        ),
        (
            {"relations": [{"type": "follows", "to_id": 12, "lag": 2001}]},
            "less than or equal to 2000",
        ),
        (
            {"relations": [{"type": "follows", "to_id": 12, "lag": -2001}]},
            "greater than or equal to -2000",
        ),
        (
            {"relations": [{"type": "blocks", "to_id": i} for i in range(1, 12)]},
            "at most 10",
        ),
        ({"parent_id": 0}, "greater than 0"),
    ],
)
def test_create_refuses_bad_links_before_any_request(fields, message):
    with pytest.raises(ValidationError, match=message):
        _create(**fields)


@pytest.mark.parametrize("server_names_the_unknown_id", [True, False])
async def test_unknown_relation_target_is_named_and_writes_nothing(
    server_names_the_unknown_id,
):
    lookup = {"_embedded": {"elements": [_target(12), _target(13)]}}
    if not server_names_the_unknown_id:
        lookup = OpenProjectAPIError("API Error 400: invalid values", "", 400)
    server = FakeServer(
        **{
            "GET /work_packages": lookup,
            "GET /work_packages/99": OpenProjectAPIError("API Error 404", "", 404),
        }
    )
    relations = [{"type": "blocks", "to_id": i} for i in (12, 99, 13)]
    text = await failure(server.run(create_work_package, _create(relations=relations)))
    assert server.writes == []
    assert "Nothing was written" in text
    assert "cannot see them: #99." in text


@pytest.mark.parametrize(
    "answers",
    [
        {"GET /work_packages": OpenProjectAPIError("API Error 401: key", "", 401)},
        {"GET /work_packages": OpenProjectError("API Error 503: down")},
        {
            "GET /work_packages": OpenProjectAPIError("API Error 400: filter", "", 400),
            "GET /work_packages/12": OpenProjectAPIError(
                "API Error 403: denied", "", 403
            ),
        },
        {"GET /work_packages": OpenProjectAPIError("API Error 400: filter", "", 400)},
    ],
)
async def test_failed_target_check_is_not_reported_as_an_unknown_target(answers):
    server = FakeServer(**answers)
    text = await failure(
        server.run(
            create_work_package, _create(relations=[{"type": "blocks", "to_id": 12}])
        )
    )
    assert server.writes == []
    assert "Failed to create work package: API Error" in text
    assert "do not exist" not in text


async def test_targets_are_read_one_by_one_only_after_a_refused_filter():
    denied = OpenProjectAPIError("API Error 401: key", "", 401)
    server = FakeServer(**{"GET /work_packages": denied})
    await failure(
        server.run(
            create_work_package, _create(relations=[{"type": "blocks", "to_id": 12}])
        )
    )
    assert [key for key, _ in server.requests] == ["GET /work_packages"]


async def test_target_check_asks_for_all_targets_on_one_page():
    server = FakeServer()
    relations = [{"type": "blocks", "to_id": i} for i in range(1, 11)]
    await server.run(create_work_package, _create(relations=relations))
    assert server.endpoints[0].endswith("&pageSize=10")


async def test_target_that_the_user_cannot_relate_is_named_and_writes_nothing():
    found = [_target(12), _target(13, can_relate=False)]
    server = FakeServer(**{"GET /work_packages": {"_embedded": {"elements": found}}})
    relations = [{"type": "blocks", "to_id": i} for i in (12, 13)]
    text = await failure(server.run(create_work_package, _create(relations=relations)))
    assert server.writes == []
    assert "Nothing was written" in text
    assert "no right to manage the relations of: #13." in text


def _fail(other, error):
    def answer(key, data):
        if other in FakeServer.ends(key, data):
            return error
        return FakeServer.relation(key, data)

    return answer


REFUSED = OpenProjectAPIError("API Error 422: circular dependency", "", 422)
UNKNOWN = UnconfirmedWriteError("The result is unknown.")


async def test_refused_relation_keeps_the_work_package_and_the_next_relation():
    server = FakeServer(relation=_fail(12, REFUSED))
    relations = [
        {"type": "blocked by", "to_id": 12},
        {"type": "relates to", "to_id": 13},
    ]
    text = await failure(server.run(create_work_package, _create(relations=relations)))
    assert server.writes == [CREATE, "POST /work_packages/12/relations", RELATE]
    first_line = text.splitlines()[0]
    assert "Work package #42 was created" in first_line
    assert "Do not repeat create_work_package" in first_line
    assert "Failed to create work package" not in text
    assert "circular dependency" in text
    assert "#42 relates to #13: other 13 (relation #1013)" in text


@pytest.mark.parametrize(
    "error",
    [
        UNKNOWN,
        OpenProjectError("Timeout accessing /relations"),
        OpenProjectError("API Error 429: too many requests"),
        TimeoutError("the time limit of this call is over"),
    ],
)
async def test_relations_stop_when_the_server_gives_no_clear_answer(error):
    server = FakeServer(relation=_fail(13, error))
    relations = [{"type": "follows", "to_id": i} for i in (12, 13, 14, 15)]
    text = await failure(server.run(create_work_package, _create(relations=relations)))
    assert server.requests[-1][0] == RELATE
    assert server.writes == [CREATE, RELATE, RELATE]
    assert "Work package #42 was created. Do not repeat" in text.splitlines()[0]
    assert "#42 follows #12: other 12 (relation #1012)" in text
    assert [
        call["input"]["to_id"] for call in _calls(text, "create_work_package_relation")
    ] == [13, 14, 15]
    assert "Not sent: #42 follows #14" in text
    assert "Not sent: #42 follows #13" not in text


@pytest.mark.parametrize("words", DIRECTIONS)
async def test_call_for_a_failed_relation_creates_the_same_relation(words):
    relation = {"type": words, "to_id": 12, "description": 'a "b"\nc'}
    if words in ("follows", "precedes"):
        relation["lag"] = 2
    failing = FakeServer(relation=REFUSED)
    text = await failure(
        failing.run(create_work_package, _create(relations=[relation]))
    )
    (call,) = _calls(text, "create_work_package_relation")
    assert None not in call["input"].values()
    direct = FakeServer()
    await direct.run(create_work_package_relation, CreateRelationInput(**call["input"]))
    sent = [r for r in failing.requests if r[0].endswith("/relations")]
    assert direct.requests == sent


async def test_dates_that_a_follows_relation_moved_are_shown():
    created = {**WORK_PACKAGE, "startDate": "2027-02-01", "dueDate": "2027-02-03"}
    moved = {"startDate": "2027-03-15", "dueDate": "2027-03-17"}

    def relation(key, data):
        answer = FakeServer.relation(key, data)
        answer["_embedded"]["from"].update(moved)
        return answer

    server = FakeServer(**{CREATE: created, "relation": relation})
    text = await server.run(
        create_work_package,
        _create(
            start_date="2027-02-01",
            due_date="2027-02-03",
            relations=[{"type": "follows", "to_id": 12, "lag": 2}],
        ),
    )
    assert "**Start Date**: 2027-03-15\n**Due Date**: 2027-03-17\n" in text
    assert (
        "OpenProject moved the dates of #42 because of the 'follows' relation: "
        "2027-02-01 to 2027-02-03 became 2027-03-15 to 2027-03-17." in text
    )
    assert "✅" in text
    assert "❌" not in text
    assert server.requests[-1][0] == RELATE


async def test_dates_are_shown_without_a_remark_when_nothing_moved_them():
    created = {**WORK_PACKAGE, "startDate": "2027-02-01", "dueDate": "2027-02-03"}
    server = FakeServer(**{CREATE: created})
    text = await server.run(
        create_work_package,
        _create(
            start_date="2027-02-01",
            due_date="2027-02-03",
            relations=[{"type": "blocks", "to_id": 12}],
        ),
    )
    assert "**Start Date**: 2027-02-01\n**Due Date**: 2027-02-03\n" in text
    assert "moved" not in text


@pytest.mark.parametrize("relations", [[], [{"type": "blocks", "to_id": 12}]])
async def test_create_answer_without_an_id_is_unknown_and_sends_no_relation(relations):
    created = {key: value for key, value in WORK_PACKAGE.items() if key != "id"}
    server = FakeServer(**{CREATE: created})
    text = await failure(server.run(create_work_package, _create(relations=relations)))
    assert "The result is unknown" in text
    assert "before you repeat the call" in text
    assert "Failed to" not in text
    assert server.requests[-1][0] == CREATE


@pytest.mark.parametrize(
    "answer",
    [
        {"id": 1, "_embedded": None},
        {"id": 1, "_embedded": []},
        {"id": 1, "_embedded": {"from": None, "to": None}},
    ],
    ids=str,
)
async def test_relation_with_unreadable_details_is_reported_as_created(answer):
    server = FakeServer(
        relation=lambda key, data: {**FakeServer.relation(key, data), **answer}
    )
    relations = [{"type": "blocks", "to_id": 12}, {"type": "follows", "to_id": 13}]
    text = await server.run(create_work_package, _create(relations=relations))
    assert "Work package #42 created successfully" in text
    assert "- #42 blocks #12: Unknown (relation #1)" in text
    assert "- #42 follows #13: Unknown (relation #1)" in text
    assert "❌" not in text


@pytest.mark.parametrize("embedded", [None, [], {"type": None}], ids=str)
async def test_update_with_unreadable_details_is_reported_and_commented(embedded):
    server = FakeServer(**{UPDATE: {**WORK_PACKAGE, "_embedded": embedded}})
    text = await server.run(update_work_package, _update(subject="new", comment="done"))
    assert "Work package #42 updated successfully" in text
    assert "**Comment**: added" in text
    assert "❌" not in text


@pytest.mark.parametrize("embedded", [None, [], {"type": None}], ids=str)
async def test_create_with_unreadable_details_is_reported_as_created(embedded):
    server = FakeServer(**{CREATE: {**WORK_PACKAGE, "_embedded": embedded}})
    text = await server.run(create_work_package, _create())
    assert "Work package #42 created successfully" in text


async def test_precedes_says_that_the_other_dates_can_move_and_names_none():
    def relation(key, data):
        answer = FakeServer.relation(key, data)
        answer["_embedded"]["to"].update(startDate="2027-02-04", dueDate="2027-02-15")
        return answer

    server = FakeServer(relation=relation)
    text = await server.run(
        create_work_package, _create(relations=[{"type": "precedes", "to_id": 12}])
    )
    assert "it can move the dates of #12" in text
    assert "2027-02-04" not in text
    assert "2027-02-15" not in text
    assert "moved the dates of #42" not in text


async def test_relation_that_lost_a_value_is_not_offered_again():
    def relation(key, data):
        answer = FakeServer.relation(key, data)
        if FakeServer.ends(key, data) == (42, 12):
            answer["lag"] = None
            answer["_embedded"]["from"].update(dueDate="2027-03-17")
        return answer

    server = FakeServer(relation=relation)
    relations = [
        {"type": "follows", "to_id": 12, "lag": 2},
        {"type": "blocks", "to_id": 13},
    ]
    text = await failure(server.run(create_work_package, _create(relations=relations)))
    assert server.writes == [CREATE, RELATE, RELATE]
    assert "Work package #42 was created. Do not repeat" in text.splitlines()[0]
    assert "❌ #42 follows #12: Relation #1012 was created" in text
    assert "Relation #1012 was created, but OpenProject did not store every" in text
    assert "lag: asked for 2, stored nothing" in text
    assert "#42 blocks #13: other 13 (relation #1013)" in text
    assert "**Due Date**: 2027-03-17" in text
    assert _calls(text, "create_work_package_relation") == []
    assert "✅" not in text


async def test_unknown_follows_relation_warns_about_the_dates():
    server = FakeServer(relation=UNKNOWN)
    text = await failure(
        server.run(
            create_work_package, _create(relations=[{"type": "follows", "to_id": 12}])
        )
    )
    assert "possibly moved the dates of #42" in text


async def test_relations_are_made_when_another_value_was_not_stored():
    server = FakeServer(**{CREATE: {"id": 42, "subject": "new"}})
    text = await failure(
        server.run(
            create_work_package,
            _create(parent_id=7, relations=[{"type": "blocks", "to_id": 12}]),
        )
    )
    assert server.writes == [CREATE, RELATE]
    assert "parent: asked for id 7" in text
    assert "#42 blocks #12: other 12 (relation #1012)" in text


async def test_create_answer_without_an_id_sends_no_relation():
    server = FakeServer(**{CREATE: {}})
    text = await failure(
        server.run(
            create_work_package, _create(relations=[{"type": "blocks", "to_id": 12}])
        )
    )
    assert server.writes == [CREATE]
    assert "Failed to create" not in text
    assert "No relation was created" in text


async def test_failed_create_sends_no_relation():
    server = FakeServer(**{CREATE: OpenProjectError("API Error 422")})
    text = await failure(
        server.run(
            create_work_package, _create(relations=[{"type": "blocks", "to_id": 12}])
        )
    )
    assert server.writes == [CREATE]
    assert "Failed to create work package" in text
    assert "No relation was created" in text


async def test_update_posts_the_comment_after_the_change():
    server = FakeServer()
    text = await server.run(update_work_package, _update(subject="new", comment="Done"))
    assert server.writes == [UPDATE, COMMENT]
    assert "comment" not in server.sent(UPDATE)[0]
    assert server.sent(COMMENT)[0]["comment"]["raw"] == "Done"
    assert "**Comment**: added (activity #900)" in text


COMMENT_TEXT = 'Says "done" {x}\n\n- path C:\\new\n- größer'


async def test_comment_is_not_offered_alone_after_a_refused_update():
    server = FakeServer(**{UPDATE: OpenProjectAPIError("API Error 409", "", 409)})
    text = await failure(
        server.run(update_work_package, _update(subject="new", comment="Done"))
    )
    assert server.writes == [UPDATE]
    assert "Failed to update work package" in text
    assert "The comment was not added" in text
    assert "add_work_package_comment" not in text


@pytest.mark.parametrize(
    "answer", [UNKNOWN, {"id": 42, "subject": "old"}, KeyError("a defect")]
)
async def test_update_that_is_possibly_done_gives_the_call_for_the_comment(answer):
    server = FakeServer(**{UPDATE: answer})
    text = await failure(
        server.run(update_work_package, _update(subject="new", comment=COMMENT_TEXT))
    )
    assert server.writes == [UPDATE]
    assert "The comment was not added" in text
    assert "✅" not in text
    assert _calls(text, "add_work_package_comment") == [
        {"work_package_id": 42, "comment": COMMENT_TEXT}
    ]


@pytest.mark.parametrize(
    "error", [OpenProjectAPIError("API Error 403: denied", "", 403), UNKNOWN]
)
async def test_failed_comment_keeps_the_update_and_gives_the_exact_call(error):
    server = FakeServer(**{COMMENT: error})
    text = await failure(
        server.run(update_work_package, _update(subject="new", comment=COMMENT_TEXT))
    )
    first_line = text.splitlines()[0]
    assert "Work package #42 was updated" in first_line
    assert "Do not repeat update_work_package" in first_line
    assert "Failed to update" not in text
    assert str(error) in text
    assert _calls(text, "add_work_package_comment") == [
        {"work_package_id": 42, "comment": COMMENT_TEXT}
    ]


async def test_comment_that_was_stored_differently_is_not_offered_again():
    server = FakeServer(**{COMMENT: {"id": 900, "comment": {"raw": "Do"}}})
    text = await failure(
        server.run(update_work_package, _update(subject="new", comment="Done"))
    )
    assert "Comment #900 was created" in text
    assert _calls(text, "add_work_package_comment") == []
    assert "call update_activity with activity_id=900" in text


async def test_null_comment_posts_nothing():
    server = FakeServer()
    await server.run(update_work_package, _update(subject="new", comment=None))
    assert server.writes == [UPDATE]


async def test_comment_alone_is_refused_with_the_tool_to_use():
    server = FakeServer()
    text = await failure(server.run(update_work_package, _update(comment="Done")))
    assert server.requests == []
    assert "add_work_package_comment" in text


def test_blank_comment_is_refused():
    with pytest.raises(ValidationError, match="comment"):
        _update(subject="new", comment=" \n")


@pytest.mark.parametrize("words", DIRECTIONS)
async def test_both_relation_tools_send_the_same_request(words):
    separate, combined = FakeServer(), FakeServer()
    text = await separate.run(
        create_work_package_relation,
        CreateRelationInput(from_id=42, to_id=12, type=words),
    )
    await combined.run(
        create_work_package, _create(relations=[{"type": words, "to_id": 12}])
    )
    assert separate.requests == [combined.requests[-1]]
    from_id, _, to_id = DIRECTIONS[words]
    assert f"**From**: #{from_id}: other {from_id}" in text
    assert f"**To**: #{to_id}: other {to_id}" in text


async def _call_tool(name, arguments):
    async with Client(mcp) as client:
        result = await client.call_tool(name, arguments, raise_on_error=False)
    return result.is_error, result.content[0].text


def _relation_arguments(relation_type):
    relation = {"to_id": 12, "type": relation_type}
    work_package = {"project_id": 1, "subject": "new", "type_id": 1}
    return {
        "create_work_package_relation": {"input": {"from_id": 42, **relation}},
        "create_work_package": {"input": {**work_package, "relations": [relation]}},
    }


@pytest.mark.parametrize("refused", ["blocked_by", "parent", "bogus"])
@pytest.mark.parametrize("tool", _relation_arguments(""))
async def test_unknown_relation_type_is_refused_with_the_valid_words(tool, refused):
    is_error, text = await _call_tool(tool, _relation_arguments(refused)[tool])
    assert is_error
    assert [word for word in DIRECTIONS if f"'{word}'" not in text] == []


@pytest.mark.parametrize(
    ("api_name", "words"),
    [
        ("relates", "relates to"),
        ("partof", "part of"),
        ("blocked", "blocked by"),
        ("duplicated", "duplicated by"),
        ("required", "required by"),
    ],
)
def test_both_relation_tools_read_an_api_name_as_openproject_does(api_name, words):
    new = _create(relations=[{"type": api_name, "to_id": 12}])
    assert new.relations[0].type == words
    assert CreateRelationInput(from_id=42, to_id=12, type=api_name).type == words


async def test_both_relation_tools_offer_the_same_words():
    for tool in await mcp.list_tools():
        if tool.name in _relation_arguments(""):
            offered = re.search(r'"enum": (\[[^\]]*\])', json.dumps(tool.parameters))
            assert json.loads(offered[1]) == list(DIRECTIONS)


async def test_a_created_milestone_shows_its_date():
    created = {k: v for k, v in WORK_PACKAGE.items() if k != "dueDate"}
    server = FakeServer(**{CREATE: {**created, "date": "2027-02-03"}})
    text = await server.run(create_work_package, _create())
    assert "**Due Date**: 2027-02-03\n" in text
