"""Read the work packages of a list without the fields that no list prints."""

import asyncio
import json
import logging
from typing import Any
from urllib.parse import quote

from src.utils.concurrency import started, without_repeats

__all__ = ["read_list_page"]

logger = logging.getLogger(__name__)

_FIELDS = ("id", "subject", "startDate", "dueDate", "status", "type", "assignee")
_MAX_ROWS = 1000
_SIDE_DATA_SECONDS = 3.0
_NEWEST_FIRST = [["createdAt", "desc"], ["id", "asc"]]


async def read_list_page(
    client: Any,
    endpoint: str,
    filters: str | None,
    offset: int | None,
    page_size: int,
    newest_first: bool,
) -> dict[str, Any] | None:
    """Read a page with only the fields that a list prints.

    OpenProject cannot select the priority or the creation time. They come from
    side queries with the same filter, which run at the same time as the page.
    Only if the filter matches too many rows, they run again for the page alone.

    Returns:
        The page, or None if the caller must read full work packages, because a
        side query failed, a priority changed between the queries, or the side
        data is not complete ``_SIDE_DATA_SECONDS`` after the page.
    """
    async with started(
        _read_side_data(client, endpoint, filters, newest_first)
    ) as read_side_data:
        page: dict[str, Any] = await client.get_selected(
            endpoint, _FIELDS, filters, offset, page_size
        )
        rows = page["_embedded"]["elements"]
        if not rows or "priority" in rows[0].get("_links", {}):
            return page
        try:
            async with asyncio.timeout(_SIDE_DATA_SECONDS):
                side_data = await read_side_data()
                if side_data is None:
                    ids = [str(row["id"]) for row in rows]
                    only_page = [
                        {"id": {"operator": "=", "values": ids}},
                        {"status": {"operator": "*", "values": []}},
                    ]
                    side_data = await _read_side_data(
                        client, "/work_packages", json.dumps(only_page), newest_first
                    )
            if side_data is None:
                return None
            priorities, newest = side_data
            for row in rows:
                row["_links"]["priority"] = priorities[row["id"]]
            if newest_first:
                rows.sort(key=lambda row: newest.index(row["id"]))
        except Exception as e:
            logger.warning("Reading full work packages, a side query failed: %r", e)
            return None
    return page


async def _read_side_data(
    client: Any, endpoint: str, filters: str | None, newest_first: bool
) -> tuple[dict[int, dict[str, str]], list[int]] | None:
    """Read the priority link of each row, and the IDs by creation time.

    Returns:
        None if the filter matches more rows than one answer can hold.
    """
    query = f"{endpoint}?offset=1&" + (f"filters={quote(filters)}&" if filters else "")

    async def read_ids(sort_by: list[list[str]], group: str = "") -> list[int] | None:
        answer = await client._request(
            "GET",
            f"{query}{group}sortBy={quote(json.dumps(sort_by))}"
            f"&select=total,elements/id&pageSize={_MAX_ROWS}",
        )
        ids = [row["id"] for row in answer["_embedded"]["elements"]]
        return ids if len(ids) == answer["total"] else None

    grouped = "groupBy=priority&"
    with without_repeats():
        async with asyncio.TaskGroup() as tasks:
            up = tasks.create_task(read_ids([["id", "asc"]], grouped))
            down = tasks.create_task(read_ids([["id", "desc"]], grouped))
            groups = tasks.create_task(
                client._request("GET", f"{query}{grouped}pageSize=0")
            )
            newest = tasks.create_task(read_ids(_NEWEST_FIRST)) if newest_first else up
    ascending, descending, by_age = up.result(), down.result(), newest.result()
    if ascending is None or descending is None or by_age is None:
        return None
    return _priority_links(ascending, descending, groups.result()["groups"]), by_age


def _priority_links(
    ascending: list[int], descending: list[int], groups: list[dict[str, Any]]
) -> dict[int, dict[str, str]]:
    """Cut the IDs, which are ordered by priority, at the size of each group.

    Inside a group, the IDs go up in one list and down in the other. So a part is
    the reverse of its counterpart only if it is exactly one group.

    Raises:
        ValueError: If the lists and the sizes do not describe the same groups.
    """
    links = {}
    start = 0
    for group in groups:
        end = start + group["count"]
        part = ascending[start:end]
        if group["value"] is None or part[::-1] != descending[start:end]:
            raise ValueError("the priorities changed between the queries")
        link = {**group["_links"]["valueLink"][0], "title": group["value"]}
        links.update({row_id: link for row_id in part})
        start = end
    return links
