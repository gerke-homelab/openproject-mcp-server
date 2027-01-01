"""Updates of resources that have no lockVersion."""

import pytest

from src.client import OpenProjectClient


@pytest.mark.parametrize(
    ("method", "data", "path", "payload"),
    [
        (
            "update_time_entry",
            {"comment": "Done"},
            "/time_entries/7",
            {"comment": {"raw": "Done"}},
        ),
        (
            "update_membership",
            {"role_ids": [3]},
            "/memberships/7",
            {"_links": {"roles": [{"href": "/api/v3/roles/3"}]}},
        ),
        ("update_news", {"title": "New"}, "/news/7", {"title": "New"}),
        ("update_version", {"name": "1.1"}, "/versions/7", {"name": "1.1"}),
        ("update_user", {"first_name": "Ada"}, "/users/7", {"firstName": "Ada"}),
        ("update_document", {"title": "New"}, "/documents/7", {"title": "New"}),
    ],
)
async def test_update_without_a_lock_version_sends_one_request(
    method, data, path, payload
):
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    requests = []

    async def fake_request(verb, endpoint, body=None):
        requests.append((verb, endpoint, body))
        return {"id": 7, **(body or {})}

    client._request = fake_request  # type: ignore[method-assign]
    await getattr(client, method)(7, data)

    assert requests == [("PATCH", path, payload)]
