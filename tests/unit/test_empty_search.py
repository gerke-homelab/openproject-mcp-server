"""An empty search must say what it searched and what other searches find."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from tool_failure import failure

from src.client import OpenProjectClient, OpenProjectError
from src.tools.work_packages import search_work_packages


def _client(monkeypatch, **answers):
    """Answer each search by its scope: a number of matches or an exception.

    The scopes are named after the filters: subject_open, subject_all, text_open
    and text_all.
    """
    client = OpenProjectClient("https://op.test", "k")
    calls = []

    async def get_work_packages(
        project_id, filters, offset, page_size, list_fields_only=False
    ):
        conditions = {k: v for item in json.loads(filters) for k, v in item.items()}
        field = "text" if "search" in conditions else "subject"
        status = "open" if conditions["status"]["operator"] == "o" else "all"
        calls.append((f"{field}_{status}", project_id, page_size))
        answer = answers[f"{field}_{status}"]
        if isinstance(answer, Exception):
            raise answer
        if answer == "hang":
            await asyncio.Event().wait()
        rows = [{"id": n, "subject": f"Hit {n}"} for n in range(answer)]
        return {"_embedded": {"elements": rows[offset:]}, "total": answer}

    monkeypatch.setattr(client, "get_work_packages", get_work_packages)
    monkeypatch.setattr("src.tools.work_packages.get_client", lambda: client)
    return calls


async def test_empty_search_counts_other_matches_and_names_the_parameters(monkeypatch):
    calls = _client(monkeypatch, subject_open=0, subject_all=2, text_all=14)
    text = await search_work_packages("login", project_id=4)
    assert text == (
        "🔍 No work packages found matching 'login'. "
        "Searched: subject and ID of open work packages in project #4.\n"
        "- Closed: 2 match. To see them, use active_only=false.\n"
        "- Full text, open and closed: 14 match. "
        "To see them, use full_text=true, active_only=false."
    )
    assert calls[1:] == [("subject_all", 4, 1), ("text_all", 4, 1)]


async def test_empty_search_of_all_statuses_checks_only_the_text(monkeypatch):
    calls = _client(monkeypatch, subject_all=0, text_all=1)
    text = await search_work_packages("login", active_only=False)
    assert "subject and ID of open and closed work packages in all visible" in text
    assert "- Closed" not in text
    assert "1 match. To see them, use full_text=true, active_only=false." in text
    assert len(calls) == 2


async def test_empty_full_text_search_checks_only_closed_work_packages(monkeypatch):
    calls = _client(monkeypatch, text_open=0, text_all=3)
    text = await search_work_packages("login", full_text=True)
    assert "Searched: subject, description, comments and custom fields of" in text
    assert "3 match. To see them, use full_text=true, active_only=false." in text
    assert "- Full text" not in text
    assert len(calls) == 2


async def test_empty_full_text_search_of_all_statuses_sends_no_more(monkeypatch):
    calls = _client(monkeypatch, text_all=0)
    text = await search_work_packages("login", active_only=False, full_text=True)
    assert "of open and closed work packages" in text
    assert "To see them" not in text
    assert len(calls) == 1


async def test_empty_search_says_that_the_other_searches_found_nothing(monkeypatch):
    _client(monkeypatch, subject_open=0, subject_all=0, text_all=0)
    text = await search_work_packages("login")
    assert "- Closed: none match." in text
    assert "- Full text, open and closed: none match." in text
    assert "To see them" not in text


@pytest.mark.parametrize("fault", [OpenProjectError("API Error 500: boom"), "hang"])
async def test_failed_extra_check_keeps_the_empty_answer(monkeypatch, fault):
    monkeypatch.setattr("src.tools.work_packages._EXTRA_SEARCH_SECONDS", 0.01)
    _client(monkeypatch, subject_open=0, subject_all=2, text_all=fault)
    text = await search_work_packages("login")
    assert "No work packages found" in text
    assert "- Closed: 2 match." in text
    assert "- Full text, open and closed: could not be checked." in text
    assert "Error" not in text


async def test_failed_search_is_still_an_error(monkeypatch):
    calls = _client(monkeypatch, subject_open=OpenProjectError("API Error 500: boom"))
    text = await failure(search_work_packages("login"))
    assert "Failed to search work packages" in text
    assert len(calls) == 1


async def test_page_past_the_end_is_not_reported_as_no_match(monkeypatch):
    calls = _client(monkeypatch, subject_open=5)
    text = await search_work_packages("login", offset=20)
    assert "No work packages found" not in text
    assert "5 work package(s) match" in text
    assert "offset=20 is after the last one" in text
    assert len(calls) == 1


async def test_search_with_hits_runs_no_other_search(monkeypatch):
    calls = _client(monkeypatch, subject_open=1)
    assert "Hit 0" in await search_work_packages("login")
    assert calls == [("subject_open", None, 20)]


async def test_full_text_search_lists_its_hits():
    row = {"_embedded": {"elements": [{"id": 7, "subject": "Hit"}]}, "total": 1}
    client = AsyncMock(get_work_packages=AsyncMock(return_value=row))
    with patch("src.tools.work_packages.get_client", return_value=client):
        assert "#7: Hit" in await search_work_packages(" login ", full_text=True)
    sent = json.loads(client.get_work_packages.call_args.kwargs["filters"])
    assert sent[0] == {"search": {"operator": "**", "values": ["login"]}}
