#!/usr/bin/env python3
"""Unit tests for connection tools."""

import os
import sys
from unittest.mock import AsyncMock, patch

os.environ.setdefault("OPENPROJECT_URL", "http://test.example.com")
os.environ.setdefault("OPENPROJECT_API_KEY", "test-key")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from tool_failure import failure

from src.tools import connection

ROOT = {
    "_type": "Root",
    "instanceName": "Example",
    "coreVersion": "17.7.2",
    "_links": {"user": {"href": "/api/v3/users/42", "title": "Ada Lovelace"}},
}


async def _test_connection(root):
    client = AsyncMock()
    client.test_connection.return_value = root
    with patch("src.tools.connection.get_client", return_value=client):
        return await connection.test_connection()


async def test_test_connection_names_the_user_and_the_instance():
    assert await _test_connection(ROOT) == (
        "✅ API connection successful!\n\n"
        "**User**: Ada Lovelace (ID 42)\n"
        "**Instance**: Example\n"
        "**Core Version**: 17.7.2\n"
    )


async def test_test_connection_reads_the_user_id_from_a_link_with_a_slash_at_the_end():
    user = {"href": "/api/v3/users/42/", "title": "Ada Lovelace"}
    text = await _test_connection(ROOT | {"_links": {"user": user}})
    assert "**User**: Ada Lovelace (ID 42)\n" in text


@pytest.mark.parametrize(
    ("missing", "line"), [("coreVersion", "Core Version"), ("_links", "User")]
)
async def test_test_connection_leaves_out_what_openproject_does_not_send(missing, line):
    text = await _test_connection({k: v for k, v in ROOT.items() if k != missing})
    assert "API connection successful" in text
    assert line not in text
    assert "Unknown" not in text


async def test_permissions_of_no_user_are_an_error():
    client = AsyncMock()
    client.check_permissions.return_value = {}
    with patch("src.tools.connection.get_client", return_value=client):
        text = await failure(connection.check_permissions())
    assert text == "OpenProject returned no data about the user"


async def test_check_permissions():
    with patch("src.tools.connection.get_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.check_permissions = AsyncMock(
            return_value={
                "name": "Tom Gerke",
                "email": "tom@example.com",
                "login": "tom",
                "status": "active",
                "admin": True,
            }
        )
        mock_get_client.return_value = mock_client
        result = await connection.check_permissions()
        assert "✅" in result, f"Expected ✅ in result, got: {result}"
        assert "User Permissions Retrieved" in result, (
            f"Expected permissions header, got: {result}"
        )
        assert "**Name**:" in result, f"Expected Name field in result, got: {result}"
        assert "Tom Gerke" in result, f"Expected name in result, got: {result}"
        print("✅ test_check_permissions passed")
