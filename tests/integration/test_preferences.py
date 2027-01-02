"""Integration tests: my_preferences.

These tests only read, because the preferences belong to a real user.
"""

import pytest

from src.client import OpenProjectClient

pytestmark = pytest.mark.integration


async def test_get_my_preferences(client: OpenProjectClient) -> None:
    prefs = await client.get_my_preferences()
    assert isinstance(prefs, dict)
    # timeZone may be empty string if not set, but the key must exist
    assert "timeZone" in prefs
    assert isinstance(prefs["pauseReminders"]["enabled"], bool)
