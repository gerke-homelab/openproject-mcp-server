"""Unit tests for reading every page of a collection."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from src.client import OpenProjectClient


def _server(total, max_page_size=100):
    """A client whose server holds ``total`` elements and caps the page size."""
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    requests = []

    async def fake_request(method, endpoint, data=None):
        requests.append(endpoint)
        query = parse_qs(urlsplit(endpoint).query)
        size = min(int(query.get("pageSize", ["20"])[0]), max_page_size)
        start = (int(query.get("offset", ["1"])[0]) - 1) * size
        elements = [{"id": i} for i in range(total)][start : start + size]
        return {
            "total": total,
            "count": len(elements),
            "pageSize": size,
            "_embedded": {"elements": elements},
        }

    client._request = fake_request  # type: ignore[assignment]
    return client, requests


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("get_projects", ()),
        ("get_subprojects", (1,)),
        ("get_users", ()),
        ("get_memberships", ()),
        ("get_time_entries", ()),
        ("list_work_package_relations", ()),
        ("get_groups", ()),
        ("get_available_watchers", (1,)),
        ("get_principals", ()),
        ("get_principals_by_id", (["1"],)),
        ("get_placeholder_users", ()),
        ("get_documents", ()),
        ("get_work_package_file_links", (1,)),
        ("get_views", ()),
    ],
)
async def test_paged_collections_are_read_to_the_end(method, args):
    client, requests = _server(total=250)
    result = await getattr(client, method)(*args)
    assert [e["id"] for e in result["_embedded"]["elements"]] == list(range(250))
    assert result["total"] == result["count"] == 250
    assert len(requests) == 3


async def test_a_collection_that_fits_one_page_takes_one_request():
    client, requests = _server(total=250, max_page_size=1000)
    await client.list_work_package_relations('[{"involved": {}}]')
    assert len(requests) == 1
    assert "filters=%5B" in requests[0]


async def test_the_limit_stops_reading_and_keeps_the_true_total():
    client, requests = _server(total=1000)
    with patch("src.client._COLLECTION_LIMIT", 150):
        result = await client.get_time_entries()
    assert len(result["_embedded"]["elements"]) == 150
    assert result["total"] == 1000
    assert len(requests) == 2


async def test_an_empty_page_ends_reading():
    client, requests = _server(total=0)
    result = await client.get_users()
    assert result["_embedded"]["elements"] == []
    assert len(requests) == 1
