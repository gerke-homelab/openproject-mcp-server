"""Log output of the OpenProject API client."""

import logging
from unittest.mock import patch

import pytest

from src.client import OpenProjectClient

pytestmark = pytest.mark.asyncio


async def test_debug_log_names_the_sent_fields_without_their_values(caplog):
    client = OpenProjectClient("https://op.example.com", "key")
    with (
        patch("aiohttp.ClientSession", side_effect=RuntimeError("no network")),
        caplog.at_level(logging.DEBUG),
        pytest.raises(RuntimeError),
    ):
        await client._request(
            "POST", "/users", {"login": "ann", "password": "not-in-the-log"}
        )
    assert "['login', 'password']" in caplog.text
    assert "not-in-the-log" not in caplog.text
    assert "ann" not in caplog.text
