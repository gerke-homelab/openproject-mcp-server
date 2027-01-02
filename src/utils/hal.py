"""Read the targets of HAL links in OpenProject API v3 responses."""

import asyncio
import logging
from collections.abc import Iterable
from typing import Any, NamedTuple

__all__ = [
    "LinkTarget",
    "activity_author",
    "embedded_resources",
    "link_target",
    "resolve_user_names",
]


logger = logging.getLogger(__name__)

_PARALLEL_LOOKUPS = 5


class LinkTarget(NamedTuple):
    """The resource that a HAL link points to."""

    id: str | None
    title: str | None

    @property
    def label(self) -> str:
        """Return ``#<id>: <title>``."""
        return f"#{self.id or '?'}: {self.title or 'Unknown'}"


def embedded_resources(resource: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the readable parts of ``_embedded`` by name.

    A part that is not an object is left out. So the report of a completed write
    loses one detail and not the fact that OpenProject stored it.
    """
    embedded = resource.get("_embedded")
    if not isinstance(embedded, dict):
        return {}
    return {name: part for name, part in embedded.items() if isinstance(part, dict)}


def link_target(resource: dict[str, Any], rel: str) -> LinkTarget:
    """Return the ID and title of ``_links.<rel>``.

    Collections carry only ``_links``; a single resource can also carry the
    target in ``_embedded.<rel>``, which fills in what the link does not give.
    An empty link (``{"href": null}``) gives an empty target.
    """
    link = (resource.get("_links") or {}).get(rel) or {}
    embedded = (resource.get("_embedded") or {}).get(rel) or {}
    href = link.get("href") or ""
    target_id = href.rstrip("/").rsplit("/", 1)[-1] or embedded.get("id")
    title = link.get("title") or embedded.get("subject") or embedded.get("name")
    return LinkTarget(str(target_id) if target_id else None, title or None)


async def resolve_user_names(
    client: Any,
    activities: Iterable[dict[str, Any]],
    known_from: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Map the user IDs of activity authors to names.

    Activities link to their user without a title. Names that the work package
    ``known_from`` already gives are used first, then one request looks up all
    others. Users that it does not return (the built-in system users, or all of
    them if one is not visible) are fetched one by one. A user that cannot be
    fetched is absent from the result.
    """
    names: dict[str, str] = {}
    for rel in ("author", "assignee", "responsible"):
        person = link_target(known_from or {}, rel)
        if person.id and person.title:
            names[person.id] = person.title

    authors = [link_target(activity, "user") for activity in activities]
    unnamed = {a.id for a in authors if a.id and not a.title}

    def missing() -> list[str]:
        return sorted(unnamed - names.keys(), key=int)

    if missing():
        try:
            found = await client.get_principals_by_id(missing())
        except Exception as e:
            logger.info("Principal lookup refused, reading users one by one: %s", e)
        else:
            for principal in found["_embedded"]["elements"]:
                names[str(principal["id"])] = principal["name"]

    slots = asyncio.Semaphore(_PARALLEL_LOOKUPS)

    async def fetch(user_id: str) -> None:
        async with slots:
            try:
                names[user_id] = (await client.get_user(int(user_id)))["name"]
            except Exception as e:
                logger.info("No name for user %s: %s", user_id, e)

    await asyncio.gather(*(fetch(user_id) for user_id in missing()))
    return names


def activity_author(activity: dict[str, Any], user_names: dict[str, str]) -> str:
    """Return the author's name, or ``User #<id>`` if the name is not known."""
    user = link_target(activity, "user")
    if user.title:
        return user.title
    if user.id:
        return user_names.get(user.id, f"User #{user.id}")
    return "Unknown"
