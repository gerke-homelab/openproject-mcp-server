"""Unit tests for custom actions tools."""

import os
import sys
from unittest.mock import AsyncMock, patch

os.environ.setdefault("OPENPROJECT_URL", "http://test.example.com")
os.environ.setdefault("OPENPROJECT_API_KEY", "test-key")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from tool_failure import failure

from src.client import OpenProjectAPIError, OpenProjectError
from src.tools.custom_actions import (
    execute_custom_action,
    get_custom_action,
    list_custom_actions,
)


async def test_list_custom_actions_empty():
    with patch("src.tools.custom_actions.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.list_custom_actions = AsyncMock(
            return_value={"_embedded": {"elements": []}}
        )
        mock_get_client.return_value = mock_client
        result = await list_custom_actions()
        assert "No custom actions found" in result


@pytest.mark.parametrize(
    ("error", "is_missing"),
    [
        (OpenProjectAPIError("API Error 404: Not found", "", 404), True),
        (OpenProjectAPIError("API Error 403: request 84041", "", 403), False),
        (OpenProjectError("Cannot connect to port 4040"), False),
    ],
)
async def test_only_a_missing_endpoint_is_called_missing(error, is_missing):
    client = AsyncMock()
    client.list_custom_actions.side_effect = error
    with patch("src.tools.custom_actions.get_client", return_value=client):
        text = await failure(list_custom_actions())
    assert ("is not available on this OpenProject instance" in text) is is_missing
    assert (str(error) in text) is not is_missing


async def test_list_custom_actions_results():
    with patch("src.tools.custom_actions.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.list_custom_actions = AsyncMock(
            return_value={
                "_embedded": {
                    "elements": [
                        {"id": 1, "name": "Start Progress"},
                        {
                            "id": 2,
                            "name": "Ready for Review",
                            "description": {"raw": "Moves to review"},
                        },
                    ]
                }
            }
        )
        mock_get_client.return_value = mock_client
        result = await list_custom_actions()
        assert "Start Progress" in result
        assert "Ready for Review" in result
        assert "Moves to review" in result
        assert "(ID: 1)" in result
        assert "✅" in result


async def test_get_custom_action():
    with patch("src.tools.custom_actions.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.get_custom_action = AsyncMock(
            return_value={
                "id": 1,
                "name": "Start Progress",
                "description": {"raw": "Transition to In Progress"},
            }
        )
        mock_get_client.return_value = mock_client
        result = await get_custom_action(1)
        assert "Start Progress" in result
        assert "Transition to In Progress" in result
        assert "**Name**" in result
        assert "✅" in result


async def test_execute_custom_action_success():
    with patch("src.tools.custom_actions.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.execute_custom_action = AsyncMock(
            return_value={
                "_embedded": {
                    "workPackage": {
                        "id": 46,
                        "subject": "Implement login",
                        "_links": {"status": {"title": "In Progress"}},
                    }
                }
            }
        )
        mock_get_client.return_value = mock_client
        result = await execute_custom_action(1, 46)
        assert "46" in result
        assert "Implement login" in result
        assert "In Progress" in result
        assert "✅" in result


async def test_execute_custom_action_error():
    with patch("src.tools.custom_actions.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.execute_custom_action = AsyncMock(
            side_effect=OpenProjectError("Action not applicable to current status")
        )
        mock_get_client.return_value = mock_client
        result = await failure(execute_custom_action(1, 46))
        assert "Failed" in result
        assert "Action not applicable" in result
