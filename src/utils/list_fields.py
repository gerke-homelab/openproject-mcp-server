"""Read the work packages of a list without the fields that no list prints."""

import asyncio
import json
import logging
from collections.abc import Coroutine
from typing import Any
from urllib.parse import quote

from src.utils.concurrency import started, without_repeats

__all__ = ["read_list_page", "with_closed_states"]

logger = logging.getLogger(__name__)

_FIELDS = (
    "id",
    "subject",
    "startDate",
    "dueDate",
    "date",
    "status",
    "type",
    "assignee",
)
_MAX_ROWS = 1000
_SIDE_DATA_SECONDS = 3.0


async def read_list_page(
    client: Any,
    endpoint: str,
    filters: str | None,
    offset: int | None,
    page_size: int,
    sort_by: str | None,
) -> dict[str, Any] | None:
    """Read a page with only the fields that a list prints.

    OpenProject cannot select the priority. It comes from side queries with the
    same filter, which run at the same time as the page. Only if the filter matches
    too many rows, they run again for the page alone.

    Returns:
        The page, or None if the caller must read full work packages, because a
        side query failed, a priority changed between the queries, or the side
        data is not complete ``_SIDE_DATA_SECONDS`` after the page.
    """
    async with started(_read_priorities(client, endpoint, filters)) as read_priorities:
        page: dict[str, Any] = await client.get_selected(
            endpoint, _FIELDS, filters, offset, page_size, sort_by
        )
        rows = page["_embedded"]["elements"]
        if not rows or "priority" in rows[0].get("_links", {}):
            return page
        try:
            async with asyncio.timeout(_SIDE_DATA_SECONDS):
                priorities = await read_priorities()
                if priorities is None:
                    ids = [str(row["id"]) for row in rows]
                    only_page = [
                        {"id": {"operator": "=", "values": ids}},
                        {"status": {"operator": "*", "values": []}},
                    ]
                    priorities = await _read_priorities(
                        client, "/work_packages", json.dumps(only_page)
                    )
            if priorities is None:
                return None
            for row in rows:
                row["_links"]["priority"] = priorities[row["id"]]
        except Exception as e:
            logger.warning("Reading full work packages, a side query failed: %r", e)
            return None
    return page


async def with_closed_states(
    client: Any, page: Coroutine[Any, Any, dict[str, Any]], open_only: bool
) -> tuple[dict[str, Any], dict[str, bool] | None]:
    """Read a page of work packages, and by status ID if the status means closed.

    The rows of a list do not say if their status is closed. With ``open_only``,
    the page has no closed work, and the statuses are not read: they are None.
    A user with few rights can get an answer that leaves out some statuses.
    """
    if open_only:
        return await page, None
    async with started(client.get_statuses()) as read_statuses:
        result = await page
        if not result.get("_embedded", {}).get("elements"):
            return result, None
        statuses = (await read_statuses())["_embedded"]["elements"]
    return result, {str(s["id"]): s["isClosed"] for s in statuses}


async def _read_priorities(
    client: Any, endpoint: str, filters: str | None
) -> dict[int, dict[str, str]] | None:
    """Read the priority link of each row.

    Returns:
        None if the filter matches more rows than one answer can hold.
    """
    query = f"{endpoint}?offset=1&" + (f"filters={quote(filters)}&" if filters else "")

    grouped = "groupBy=priority&"

    async def read_ids(direction: str) -> list[int] | None:
        answer = await client.get(
            f"{query}{grouped}sortBy={quote(json.dumps([['id', direction]]))}"
            f"&select=total,elements/id&pageSize={_MAX_ROWS}"
        )
        ids = [row["id"] for row in answer["_embedded"]["elements"]]
        return ids if len(ids) == answer["total"] else None

    with without_repeats():
        async with asyncio.TaskGroup() as tasks:
            up = tasks.create_task(read_ids("asc"))
            down = tasks.create_task(read_ids("desc"))
            groups = tasks.create_task(client.get(f"{query}{grouped}pageSize=0"))
    ascending, descending = up.result(), down.result()
    if ascending is None or descending is None:
        return None
    return _priority_links(ascending, descending, groups.result()["groups"])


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
