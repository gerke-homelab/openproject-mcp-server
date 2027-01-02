"""Read and format what a briefing needs for each row of a work package list."""

import asyncio
import json
import logging
from typing import Any

from src.time_limit import current_time_limit
from src.utils.concurrency import without_repeats
from src.utils.formatting import (
    comment_text,
    comments_by_age,
    has_decision_label,
    with_advice,
)
from src.utils.hal import link_target
from src.utils.id_filters import id_filter

__all__ = ["read_row_details"]

logger = logging.getLogger(__name__)

_COMMENT_LIMIT = 2000
_PARALLEL_REQUESTS = 5
_QUERY_FAILED = "the query failed"


async def read_row_details(client: Any, rows: list[dict[str, Any]]) -> dict[int, str]:
    """Return the detail lines of each full work package row, by its ID.

    A part that cannot be read says why on its row, and does not fail the list.
    """
    if not rows:
        return {}
    limit = current_time_limit()
    limit_reached = f"the {limit.seconds:g} s time limit of this call was reached"
    slots = asyncio.Semaphore(_PARALLEL_REQUESTS)

    async def read_blockers() -> dict[str, list[str]] | str:
        try:
            async with slots:
                return await _open_blockers(client, [row["id"] for row in rows])
        except Exception as e:
            logger.warning("Could not read the blockers of a list: %r", e)
            if limit.remaining() <= 0:
                return limit_reached
            return with_advice(_QUERY_FAILED, e)

    async def read_comments(work_package_id: int) -> str:
        try:
            async with slots:
                with without_repeats():
                    answer = await client.get_work_package_activities(work_package_id)
            return _format_comments(_all_elements(answer))
        except Exception as e:
            logger.warning("No comments of WP %s: %r", work_package_id, e)
            if limit.remaining() <= 0:
                return (
                    f"  Comments: unknown, {limit_reached}; try a smaller page_size\n"
                )
            failure = with_advice(_QUERY_FAILED, e)
            separator = "; " if failure == _QUERY_FAILED else " Then "
            return (
                f"  Comments: unknown, {failure}{separator}"
                f"try get_work_package(work_package_id={work_package_id})\n"
            )

    async with asyncio.TaskGroup() as tasks:
        blockers = tasks.create_task(read_blockers())
        comments = {
            row["id"]: tasks.create_task(read_comments(row["id"])) for row in rows
        }
    return {
        row["id"]: _format_fields(row)
        + _format_blockers(row["id"], blockers.result())
        + comments[row["id"]].result()
        for row in rows
    }


def _all_elements(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the elements of a collection.

    Raises:
        ValueError: If the collection has more elements than the answer holds.
    """
    elements: list[dict[str, Any]] = answer["_embedded"]["elements"]
    if answer.get("total", 0) > len(elements):
        raise ValueError("The answer is not complete")
    return elements


async def _open_blockers(client: Any, ids: list[int]) -> dict[str, list[str]]:
    """Map each blocked work package to its blockers that are not closed.

    The requests run one after the other, so that they need only one slot.
    """
    involved = [
        *id_filter("involved", "ids", ids),
        {"type": {"operator": "=", "values": ["blocks"]}},
    ]
    relations = _all_elements(
        await client.list_work_package_relations(json.dumps(involved))
    )
    blockable = {str(number) for number in ids}
    pairs = [
        (link_target(relation, "to").id, link_target(relation, "from"))
        for relation in relations
    ]
    pairs = [(blocked, blocker) for blocked, blocker in pairs if blocked in blockable]
    if not pairs:
        return {}

    blocker_ids = sorted({int(b.id) for _, b in pairs if b.id and b.id.isdigit()})

    async def with_status(operator: str) -> set[str]:
        filters = [
            *id_filter("id", "ids", blocker_ids),
            {"status": {"operator": operator, "values": []}},
        ]
        found = await client.get_selected(
            "/work_packages", ("id",), json.dumps(filters)
        )
        return {str(work_package["id"]) for work_package in _all_elements(found)}

    is_open = await with_status("o")
    is_closed = await with_status("c")
    blockers: dict[str, list[str]] = {}
    for blocked, blocker in pairs:
        if blocker.id not in is_closed:
            note = "" if blocker.id in is_open else " (status unknown)"
            blockers.setdefault(str(blocked), []).append(blocker.label + note)
    return blockers


def _format_fields(row: dict[str, Any]) -> str:
    parent = link_target(row, "parent")
    shown_parent = parent.label if (parent.id or "").isdigit() else parent.title
    done = row.get("percentageDone")
    return (
        f"  Parent: {shown_parent or 'none'}\n"
        f"  Version: {link_target(row, 'version').title or 'none'}\n"
        f"  Done: {'not set' if done is None else f'{done}%'}\n"
        f"  Updated: {(row.get('updatedAt') or 'unknown').split('T')[0]}\n"
    )


def _format_blockers(work_package_id: int, blockers: dict[str, list[str]] | str) -> str:
    """Show the open blockers of a row, or why they are not known."""
    if isinstance(blockers, str):
        return f"  Open blockers: unknown, {blockers}\n"
    found = blockers.get(str(work_package_id))
    return f"  Open blockers: {'; '.join(found) if found else 'none visible'}\n"


def _format_comments(activities: list[dict[str, Any]]) -> str:
    """Show the newest comment, and name older ones with a decision label.

    A comment with a label such as ``[DECISION]`` or ``[AI:DECISION]`` is never cut.
    """
    comments = comments_by_age(activities)
    if not comments:
        return "  Comments: none\n"

    *older, newest = comments
    number, comment = newest["id"], comment_text(newest)
    is_cut = len(comment) > _COMMENT_LIMIT and not has_decision_label(newest)
    shown = comment[:_COMMENT_LIMIT] if is_cut else comment
    date = (newest.get("createdAt") or "unknown").split("T")[0]
    internal = ", internal" if newest.get("internal") else ""
    title = f"Newest of {len(comments)} comments" if older else "Only comment"
    text = f"  {title} (activity #{number}, {date}{internal}):\n"
    text += "".join(f"  > {line}".rstrip() + "\n" for line in shown.splitlines())
    if is_cut:
        text += (
            f"  Cut at {_COMMENT_LIMIT:,} of {len(comment):,} characters; "
            f"all of it: get_activity(activity_id={number})\n"
        )
    decisions = [f"#{a['id']}" for a in older if has_decision_label(a)]
    if decisions:
        text += f"  Older decisions, read with get_activity: {', '.join(decisions)}\n"
    return text
