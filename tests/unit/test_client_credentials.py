"""The credential that OpenProjectClient sends, and what a 401 tells the user."""

import pytest
from fake_identity import FakeIdentityProvider, FakeOpenProject

from src.client import OpenProjectClient


@pytest.fixture(scope="module")
def openproject():
    server = FakeOpenProject(FakeIdentityProvider("http://127.0.0.1/auth/callback"))
    server.api_keys["right-key"] = "key-owner"
    return server


async def _no_token():
    return "not-a-token"


def test_exactly_one_credential_is_needed():
    with pytest.raises(ValueError, match="exactly one"):
        OpenProjectClient("http://op.example.com")
    with pytest.raises(ValueError, match="exactly one"):
        OpenProjectClient("http://op.example.com", "key", bearer_token=_no_token)


async def test_an_api_key_identifies_its_owner(openproject):
    client = OpenProjectClient(openproject.url, "right-key")
    assert (await client.check_permissions())["login"] == "key-owner"


async def test_a_refused_api_key_is_reported_by_check_permissions(openproject):
    client = OpenProjectClient(openproject.url, "wrong-key")
    with pytest.raises(Exception, match="check your API key"):
        await client.check_permissions()


async def test_a_refused_token_is_reported_with_the_given_hint(openproject):
    client = OpenProjectClient(
        openproject.url, bearer_token=_no_token, unauthorized_hint="Log in again."
    )
    with pytest.raises(Exception, match="401") as caught:
        await client.check_permissions()
    assert "Log in again." in str(caught.value)
    assert "API key" not in str(caught.value)


async def test_an_upload_carries_the_users_token(openproject):
    provider = openproject.provider
    token = provider._mint("openproject-client", "alice", "api_v3")

    async def bearer():
        return token

    client = OpenProjectClient(openproject.url, bearer_token=bearer)
    openproject.resources["/work_packages/1/attachments"] = lambda _: {
        "id": 1,
        "fileSize": 1,
    }
    openproject.callers.clear()
    await client.upload_attachment("work_packages", 1, b"x", "x.txt", "text/plain")
    assert openproject.callers == ["alice"]
