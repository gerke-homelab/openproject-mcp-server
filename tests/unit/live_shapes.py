"""Responses in the shape that a live OpenProject API v3 returns.

Elements of a collection carry ``_links`` only. Users on activities have no
title, and an unset link is ``{"href": None}``.
"""

from typing import Any

FORMATTABLE_EMPTY = {"format": "markdown", "raw": "", "html": ""}


def link(kind: str, target_id: int, title: str) -> dict[str, Any]:
    return {"href": f"/api/v3/{kind}/{target_id}", "title": title}


def collection(*elements: dict[str, Any]) -> dict[str, Any]:
    return {
        "_type": "Collection",
        "total": len(elements),
        "count": len(elements),
        "_embedded": {"elements": list(elements)},
    }


def work_package(
    wp_id: int,
    subject: str,
    *,
    type_: str = "Task",
    status: str = "New",
    priority: str = "Normal",
    assignee: dict[str, Any] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "_type": "WorkPackage",
        "id": wp_id,
        "subject": subject,
        "startDate": None,
        "dueDate": None,
        **fields,
        "_links": {
            "type": link("types", 1, type_),
            "status": link("statuses", 1, status),
            "priority": link("priorities", 8, priority),
            "author": link("users", 5, "Ada Author"),
            "assignee": assignee or {"href": None},
            "responsible": {"href": None},
            "project": link("projects", 12, "Test project"),
            "parent": {"href": None},
        },
    }


def relation(
    relation_id: int,
    type_: str,
    reverse_type: str,
    from_: tuple[int, str],
    to: tuple[int, str],
    **fields: Any,
) -> dict[str, Any]:
    return {
        "_type": "Relation",
        "id": relation_id,
        "name": type_,
        "type": type_,
        "reverseType": reverse_type,
        "description": None,
        **fields,
        "_links": {
            "self": {"href": f"/api/v3/relations/{relation_id}"},
            "from": link("work_packages", *from_),
            "to": link("work_packages", *to),
        },
    }


def activity(activity_id: int, user_id: int, comment: str = "") -> dict[str, Any]:
    return {
        "_type": "Activity::Comment",
        "id": activity_id,
        "comment": {"format": "markdown", "raw": comment, "html": ""},
        "details": [],
        "internal": False,
        "createdAt": "2026-06-20T09:00:00.000Z",
        "_links": {
            "workPackage": link("work_packages", 929, "Phase J"),
            "user": {"href": f"/api/v3/users/{user_id}"},
        },
    }


def time_entry(entry_id: int, hours: str, **fields: Any) -> dict[str, Any]:
    return {
        "_type": "TimeEntry",
        "id": entry_id,
        "ongoing": False,
        "comment": {"format": "plain", "raw": "", "html": ""},
        "spentOn": "2026-06-19",
        "hours": hours,
        **fields,
        "_links": {
            "project": link("projects", 12, "Test project"),
            "entity": link("work_packages", 46, "Logged work"),
            "workPackage": link("work_packages", 46, "Logged work"),
            "user": link("users", 5, "Ada Author"),
            "activity": link("time_entries/activities", 3, "Development"),
        },
    }
