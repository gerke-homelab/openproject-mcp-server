"""Unit tests for reading every page of a collection."""

from unittest.mock import patch

import pytest
from live_shapes import paged_server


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
    client, requests = paged_server(total=250)
    result = await getattr(client, method)(*args)
    assert [e["id"] for e in result["_embedded"]["elements"]] == list(range(250))
    assert result["total"] == result["count"] == 250
    assert len(requests) == 3


async def test_a_collection_that_fits_one_page_takes_one_request():
    client, requests = paged_server(total=250, max_page_size=1000)
    await client.list_work_package_relations('[{"involved": {}}]')
    assert len(requests) == 1
    assert "filters=%5B" in requests[0]


async def test_the_limit_stops_reading_and_keeps_the_true_total():
    client, requests = paged_server(total=1000)
    with patch("src.client._COLLECTION_LIMIT", 150):
        result = await client.get_time_entries()
    assert len(result["_embedded"]["elements"]) == 150
    assert result["total"] == 1000
    assert len(requests) == 2


async def test_an_empty_page_ends_reading():
    client, requests = paged_server(total=0)
    result = await client.get_users()
    assert result["_embedded"]["elements"] == []
    assert len(requests) == 1


async def test_a_page_size_reads_only_that_page():
    client, requests = paged_server(total=250)
    result = await client.get_users(offset=40, page_size=20)
    assert [e["id"] for e in result["_embedded"]["elements"]] == list(range(40, 60))
    assert result["total"] == 250
    assert requests == ["/users?pageSize=20&offset=3"]


@pytest.mark.parametrize("server_maximum", [7, 10, 15, 20, 100])
@pytest.mark.parametrize("offset", [0, 20, 40, 60])
async def test_a_page_holds_the_requested_rows_for_every_server_maximum(
    offset, server_maximum
):
    client, _ = paged_server(total=45, max_page_size=server_maximum)
    result = await client.get_work_packages(offset=offset, page_size=20)
    rows = [element["id"] for element in result["_embedded"]["elements"]]
    assert rows == list(range(45))[offset : offset + 20]
    assert (result["total"], result["count"]) == (45, len(rows))


async def test_all_pages_are_read_for_a_low_server_maximum():
    client, _ = paged_server(total=45, max_page_size=7)
    result = await client.get_work_packages()
    assert [e["id"] for e in result["_embedded"]["elements"]] == list(range(45))


@pytest.mark.parametrize("offset", [0, 5, 20, 40, 50, 60])
async def test_a_page_of_a_collection_without_paging_holds_the_requested_rows(offset):
    client, requests = paged_server(total=54, max_page_size=None)
    result = await client._get_collection("/queries", offset=offset, page_size=20)
    rows = [element["id"] for element in result["_embedded"]["elements"]]
    assert rows == list(range(54))[offset : offset + 20]
    assert (result["total"], result["count"]) == (54, len(rows))
    assert len(requests) == 1


async def test_a_long_collection_without_paging_is_read_once():
    client, requests = paged_server(total=2500, max_page_size=None)
    result = await client._get_collection("/queries")
    assert [e["id"] for e in result["_embedded"]["elements"]] == list(range(2500))
    assert len(requests) == 1
