"""Comment history in get_work_package, and field changes in the activity tools."""

import os
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

os.environ.setdefault("OPENPROJECT_URL", "https://test.example.com")
os.environ.setdefault("OPENPROJECT_API_KEY", "test-key")

from src.tools.watchers import get_activity
from src.tools.work_packages import get_work_package, list_work_package_activities
from tests.unit.live_shapes import activity, collection, work_package

BUDGET = 8000


def _comment(activity_id: int, text: str, day: int = 1) -> dict[str, Any]:
    return {
        **activity(activity_id, 5, text),
        "createdAt": f"2026-06-{day:02}T09:00:00.000Z",
    }


def _changes(activity_id: int, count: int, comment: str = "") -> dict[str, Any]:
    return {
        **activity(activity_id, 5, comment),
        "details": [
            {"format": "custom", "raw": f"Field{n} set to {n}", "html": "<b></b>"}
            for n in range(count)
        ],
    }


def _client(*activities: dict[str, Any]) -> AsyncMock:
    client = AsyncMock()
    client.get_work_package.return_value = work_package(929, "Subject")
    client._request.return_value = {"_embedded": {"schema": {}}}
    client.list_work_package_relations.return_value = collection()
    client.get_work_package_activities.return_value = collection(*activities)
    client.get_activity.return_value = activities[0] if activities else None
    client.get_principals_by_id.return_value = collection(
        {"id": 5, "name": "Ada Author"}
    )
    return client


async def _history(*activities: dict[str, Any], **kwargs: Any) -> str:
    with patch("src.tools.work_packages.get_client", return_value=_client(*activities)):
        result = await get_work_package(929, **kwargs)
    return result.split("### Activity\n", 1)[1]


async def test_comments_within_the_budget_show_in_full_without_a_notice():
    history = await _history(*(_comment(n, f"{n}" * 1000, n) for n in range(1, 9)))

    assert all(f"> {str(n) * 1000}\n" in history for n in range(1, 9))
    assert "older comment" not in history


async def test_older_comments_over_the_budget_become_one_line_each():
    history = await _history(
        _comment(71, "first words\n\n" + "a" * 3000, 1),
        _comment(72, "b" * 4000, 2),
        _comment(73, "c" * 4000, 3),
    )

    notice, index, newest = history.split("\n", 2)
    assert "1 older comment " in notice
    assert "a line can hide a decision" in notice
    assert "Before you act on a decision or change the plan" in notice
    assert "`get_activity` with its # ID" in notice
    assert "`all_comments=true`" in notice
    assert index.startswith(
        "- #71 2026-06-01 Ada Author (3,013 characters): first words aaa"
    )
    assert index.endswith("…")
    assert len(index) < 200
    assert "b" * 4000 in newest
    assert "c" * 4000 in newest


async def test_all_comments_shows_every_comment_in_full():
    comments = [_comment(n, f"{n}" * 5000, n) for n in range(1, 5)]
    history = await _history(*comments, all_comments=True)

    assert all(f"> {str(n) * 5000}\n" in history for n in range(1, 5))
    assert "older comment" not in history


@pytest.mark.parametrize(
    "label", ["[DECISION]", "[Decision]", "[AI:DECISION]", "[team_2:decision]"]
)
@pytest.mark.parametrize("before", ["", "x" * 500 + "\n"])
async def test_an_older_comment_labelled_as_a_decision_stays_complete(label, before):
    decision = f"{before}{label} {'d' * 3000}"
    history = await _history(
        _comment(71, "a" * 500, 1),
        _comment(72, decision, 2),
        _comment(73, "c" * 500, 3),
        _comment(74, "b" * BUDGET, 4),
    )

    assert f"{label} {'d' * 3000}\n\n- #73 " in history
    assert "2 older comments " in history
    assert "…\n\n**Ada Author** (2026-06-02):\n" in history
    assert history.index("- #71 ") < history.index(label) < history.index("- #73 ")


async def test_no_notice_when_all_older_comments_are_decisions():
    history = await _history(
        _comment(71, "[DECISION] Use A.", 1), _comment(72, "b" * BUDGET, 2)
    )

    assert history.startswith("**Ada Author** (2026-06-01):\n> [DECISION] Use A.\n")
    assert "older comment" not in history


async def test_a_link_with_the_text_decision_is_not_a_label():
    history = await _history(
        _comment(71, "[Decision](https://example.com) " + "a" * 300, 1),
        _comment(72, "b" * BUDGET, 2),
    )

    assert "- #71 " in history


async def test_decision_words_after_the_excerpt_are_named_once_each():
    history = await _history(
        _comment(
            71, "Undecided: " + "a " * 200 + "We DECIDED on A. Approved, decided.", 1
        ),
        _comment(72, "b" * BUDGET, 2),
    )

    assert history.splitlines()[1].endswith("… also contains decided, approved")


async def test_marks_inside_the_excerpt_are_not_named_again():
    history = await _history(
        _comment(71, "[AI:STATE] Approved. " + "a " * 200 + "[AI:STATE] approved", 1),
        _comment(72, "b" * BUDGET, 2),
    )

    assert history.splitlines()[1].endswith("…")


async def test_a_short_older_comment_is_complete_on_its_line():
    history = await _history(
        _comment(71, "Approved.", 1), _comment(72, "b" * BUDGET, 2)
    )

    assert history.splitlines()[1].endswith("(9 characters): Approved.")


async def test_the_newest_comment_shows_in_full_at_any_length():
    history = await _history(_comment(71, "old", 1), _comment(72, "b" * 50_000, 2))

    assert "b" * 50_000 in history
    assert "- #71 " in history


async def test_an_older_comment_of_any_length_takes_one_line():
    history = await _history(_comment(71, "a" * 50_000, 1), _comment(72, "new", 2))

    assert "(50,000 characters)" in history
    assert len(history) < 500


async def test_hundreds_of_comments_each_keep_an_id_in_the_index():
    history = await _history(
        *(_comment(n, f"note {n} " + "a" * 1200) for n in range(1, 401))
    )

    shown = history.count("**Ada Author** (")
    assert shown == BUDGET // len("note 400 " + "a" * 1200)
    assert all(f"- #{n} " in history for n in range(1, 401 - shown))
    assert f"{400 - shown} older comments " in history


async def test_newest_is_decided_by_date_not_by_the_order_of_the_api():
    history = await _history(
        _comment(72, "b" * BUDGET, 9), _comment(71, "a" * BUDGET, 1)
    )

    assert "- #71 " in history
    assert "b" * BUDGET in history


async def test_the_higher_id_is_newer_when_two_comments_share_a_time():
    history = await _history(_comment(72, "b" * BUDGET), _comment(71, "a" * BUDGET))

    assert "- #71 " in history
    assert f"> {'b' * BUDGET}\n" in history


async def test_an_activity_with_only_field_changes_gets_no_entry():
    history = await _history(_changes(70, 2), _comment(71, "Hello", 2))

    assert history.count("**Ada Author** (") == 1
    assert "_2 field changes not shown:" in history
    assert "`list_work_package_activities`" in history


async def test_only_field_changes_means_no_comments_with_a_notice():
    history = await _history(_changes(70, 2), _changes(71, 1))

    assert history.startswith("_No comments._\n")
    assert "_3 field changes not shown:" in history


async def test_changes_on_an_activity_with_a_comment_are_counted_too():
    history = await _history(_changes(70, 2), _changes(71, 1, "Closed."))

    assert "_3 field changes not shown:" in history


async def test_one_character_over_the_budget_shortens_the_older_comment():
    at_limit = await _history(_comment(71, "a" * 3000), _comment(72, "b" * 5000, 2))
    over = await _history(_comment(71, "a" * 3001), _comment(72, "b" * 5000, 2))

    assert "a" * 3000 in at_limit
    assert "older comment" not in at_limit
    assert "- #71 " in over


async def test_the_excerpt_holds_the_first_120_characters():
    history = await _history(
        _comment(71, "a" * 120 + "z" * 9), _comment(72, "b" * BUDGET, 2)
    )

    assert history.splitlines()[1].endswith(f": {'a' * 120}…")


async def test_any_bracketed_label_after_the_excerpt_is_named():
    history = await _history(
        _comment(71, "a" * 200 + " [AI:HUMAN] [OPS:ROLL_BACK]"),
        _comment(72, "b" * BUDGET, 2),
    )

    assert "also contains [AI:HUMAN], [OPS:ROLL_BACK]\n" in history


async def test_internal_comments_are_marked_in_both_forms():
    history = await _history(
        {**_comment(71, "old"), "internal": True},
        {**_comment(72, "b" * BUDGET, 2), "internal": True},
    )

    assert "(internal, 3 characters): old" in history
    assert "(2026-06-02, internal):" in history


async def test_names_are_looked_up_only_for_comment_authors():
    client = _client(activity(70, 9), activity(71, 8, "Hello"))
    with patch("src.tools.work_packages.get_client", return_value=client):
        await get_work_package(929)

    client.get_principals_by_id.assert_awaited_once_with(["8"])


async def test_no_activity_means_no_comments_without_a_notice():
    assert await _history() == "_No comments._\n"


async def test_activity_list_says_how_many_changes_it_leaves_out():
    client = _client(_changes(70, 5))
    with patch("src.tools.work_packages.get_client", return_value=client):
        result = await list_work_package_activities(929)

    assert "    - Field2 set to 2\n" in result
    assert "Field3" not in result
    assert "2 more: `get_activity` with ID 70" in result


async def test_activity_list_shows_three_changes_and_counts_the_fourth():
    client = _client(_changes(70, 3), _changes(71, 4))
    with patch("src.tools.work_packages.get_client", return_value=client):
        result = await list_work_package_activities(929)

    assert result.count(" more: ") == 1
    assert "1 more: `get_activity` with ID 71" in result


async def test_get_activity_shows_every_change():
    with patch("src.tools.watchers.get_client", return_value=_client(_changes(70, 5))):
        result = await get_activity(70)

    assert all(f"- Field{n} set to {n}\n" in result for n in range(5))
