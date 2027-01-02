#!/usr/bin/env python3
"""Unit tests for time entries tools."""

import os
import sys
from unittest.mock import AsyncMock, patch

os.environ.setdefault("OPENPROJECT_URL", "http://test.example.com")
os.environ.setdefault("OPENPROJECT_API_KEY", "test-key")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from live_shapes import collection, paged_server, time_entry
from tool_failure import failure

from src.client import OpenProjectAPIError, OpenProjectError
from src.tools.time_entries import (
    CreateTimeEntryInput,
    UpdateTimeEntryInput,
    create_time_entry,
    delete_time_entry,
    list_time_entries,
    list_time_entry_activities,
    update_time_entry,
)


async def test_list_time_entries_empty():
    with patch("src.tools.time_entries.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_time_entries = AsyncMock(
            return_value={"_embedded": {"elements": []}}
        )
        mock_get_client.return_value = mock_client
        result = await list_time_entries()
        assert "No time entries found." in result, (
            f"Expected empty message, got: {result}"
        )
        print("✅ test_list_time_entries_empty passed")


async def test_list_shows_targets_and_sums_hours():
    with patch("src.tools.time_entries.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_time_entries = AsyncMock(
            return_value=collection(time_entry(10, "PT2H30M"), time_entry(11, "PT1H"))
        )
        mock_get_client.return_value = mock_client
        result = await list_time_entries()
    assert "Hours: 2.5" in result
    assert "Work Package: #46: Logged work" in result
    assert "User: Ada Author" in result
    assert "Activity: Development" in result
    assert "**Total Hours**: 3.5 (all 2 matching entries)" in result


async def test_total_hours_cover_entries_on_other_pages():
    client, _ = paged_server(
        total=30, element=lambda index: time_entry(index, "PT1H30M")
    )
    with patch("src.tools.time_entries.get_client", return_value=client):
        result = await list_time_entries()
    assert result.count("**Time Entry #") == 20
    assert "**Total Hours**: 45 (all 30 matching entries)" in result


async def test_create_and_update_succeed_when_the_embedded_work_package_is_null():
    entry = time_entry(
        77,
        "PT1H30M",
        _embedded={"workPackage": None, "activity": {"id": 3, "name": "Development"}},
    )
    with patch("src.tools.time_entries.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.create_time_entry = AsyncMock(return_value=entry)
        mock_client.update_time_entry = AsyncMock(return_value=entry)
        mock_get_client.return_value = mock_client
        created = await create_time_entry(
            CreateTimeEntryInput(
                work_package_id=46, hours=1.5, spent_on="2026-06-19", activity_id=3
            )
        )
        updated = await update_time_entry(
            UpdateTimeEntryInput(time_entry_id=77, hours=1.5)
        )
    assert "**ID**: #77" in created
    assert "**Work Package**: #46: Logged work" in created
    for result in (created, updated):
        assert "**Hours**: 1.5" in result
        assert "**Activity**: Development" in result


async def test_delete_time_entry():
    with patch("src.tools.time_entries.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.delete_time_entry = AsyncMock(return_value=True)
        mock_get_client.return_value = mock_client
        result = await delete_time_entry(77)
        assert "✅" in result, f"Expected success emoji, got: {result}"
        assert "deleted" in result.lower(), (
            f"Expected 'deleted' in result, got: {result}"
        )
        print("✅ test_delete_time_entry passed")


async def test_list_time_entry_activities_with_results():
    with patch("src.tools.time_entries.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_time_entry_activities = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [
                        {"id": 1, "name": "Management"},
                        {"id": 3, "name": "Development"},
                    ]
                }
            }
        )
        mock_get_client.return_value = mock_client
        result = await list_time_entry_activities()
        assert "Management" in result, f"Expected Management in result, got: {result}"
        assert "Development" in result, f"Expected Development in result, got: {result}"
        assert "✅" in result, f"Expected success emoji, got: {result}"
        print("✅ test_list_time_entry_activities_with_results passed")


async def test_standard_activities_are_given_if_the_list_does_not_exist():
    client = AsyncMock()
    client.get_time_entry_activities.side_effect = OpenProjectAPIError(
        "API Error 404: Not found", "", 404
    )
    with patch("src.tools.time_entries.get_client", return_value=client):
        text = await list_time_entry_activities()
    assert "These are the IDs of a standard installation" in text


@pytest.mark.parametrize(
    "error",
    [
        OpenProjectAPIError("API Error 403: no permission", "", 403),
        OpenProjectError("API Error 500: request 404"),
        OpenProjectError("no connection"),
    ],
)
async def test_standard_activities_do_not_hide_an_error(error):
    client = AsyncMock()
    client.get_time_entry_activities.side_effect = error
    with patch("src.tools.time_entries.get_client", return_value=client):
        text = await failure(list_time_entry_activities())
    assert text == f"Failed to list time entry activities: {error}"


async def test_list_time_entry_activities_empty_fallback():
    """When activities endpoint returns empty, expect the fallback common activities list."""
    with patch("src.tools.time_entries.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_time_entry_activities = AsyncMock(
            return_value={"_embedded": {"elements": []}}
        )
        mock_get_client.return_value = mock_client
        result = await list_time_entry_activities()
        # Falls through to the common activities fallback
        assert "Management" in result, (
            f"Expected Management (fallback) in result, got: {result}"
        )
        assert "Development" in result, (
            f"Expected Development (fallback) in result, got: {result}"
        )
        print("✅ test_list_time_entry_activities_empty_fallback passed")
