"""Unit tests for reminder tools."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client

from src.server import mcp


def _mock_client(responses: dict) -> MagicMock:
    client = MagicMock()
    for method, response in responses.items():
        setattr(client, method, AsyncMock(return_value=response))
    return client


async def test_list_reminders_empty():
    mock = _mock_client({"get_reminders": {"_embedded": {"elements": []}}})
    with patch("src.tools.reminders.get_client", return_value=mock):
        from src.tools.reminders import list_reminders

        result = await list_reminders(work_package_id=42)
        assert "no reminders" in result.lower()


async def test_list_reminders_results():
    reminders = [
        {
            "id": 3,
            "remindAt": "2026-06-25T09:00:00Z",
            "note": "Review this",
            "completed": False,
        }
    ]
    mock = _mock_client({"get_reminders": {"_embedded": {"elements": reminders}}})
    with patch("src.tools.reminders.get_client", return_value=mock):
        from src.tools.reminders import list_reminders

        result = await list_reminders(work_package_id=42)
        assert "Review this" in result
        assert "2026-06-25" in result


async def test_create_reminder():
    created = {"id": 3, "remindAt": "2026-06-25T09:00:00Z", "note": "Don't forget"}
    mock = _mock_client({"create_reminder": created})
    with patch("src.tools.reminders.get_client", return_value=mock):
        from src.tools.reminders import create_reminder

        result = await create_reminder(
            work_package_id=42,
            remind_at="2026-06-25T09:00:00Z",
            note="Don't forget",
        )
        assert "3" in result or "created" in result.lower()
        mock.create_reminder.assert_called_once_with(
            42, "2026-06-25T09:00:00Z", note="Don't forget"
        )


async def test_create_reminder_no_note():
    created = {"id": 4, "remindAt": "2026-06-26T09:00:00Z"}
    mock = _mock_client({"create_reminder": created})
    with patch("src.tools.reminders.get_client", return_value=mock):
        from src.tools.reminders import create_reminder

        result = await create_reminder(
            work_package_id=42,
            remind_at="2026-06-26T09:00:00Z",
        )
        mock.create_reminder.assert_called_once_with(
            42, "2026-06-26T09:00:00Z", note=None
        )
        assert "4" in result or "created" in result.lower()


@pytest.mark.parametrize(
    "remind_at",
    ["2027-02-01T09:00:00 UTC", "2027-02-01 9:00", "2027-02-01T09:00:00Z ", "tomorrow"],
)
async def test_time_that_cannot_be_compared_is_refused_before_the_request(remind_at):
    client = _mock_client({"create_reminder": {"id": 5}})
    with patch("src.tools.reminders.get_client", return_value=client):
        async with Client(mcp) as mcp_client:
            result = await mcp_client.call_tool(
                "create_reminder",
                {"work_package_id": 42, "remind_at": remind_at},
                raise_on_error=False,
            )
    assert result.is_error
    assert "must be an ISO 8601 time, for example" in result.content[0].text
    client.create_reminder.assert_not_called()
