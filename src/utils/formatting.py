"""Response formatting utilities for consistent output across all tools."""

import re as _re
from datetime import timedelta
from typing import Any

from pydantic import TypeAdapter

from src.client import REQUESTED_WAIT, UnconfirmedWriteError, ValueNotStoredError
from src.time_limit import SETTING
from src.utils.hal import activity_author, link_target

__all__ = [
    "RELATION_WORDS",
    "change_texts",
    "comment_text",
    "comments_by_age",
    "due_date_of",
    "duration_hours",
    "format_error",
    "format_failure",
    "format_incomplete",
    "format_news_detail",
    "format_news_list",
    "format_notes",
    "format_page_footer",
    "format_project_list",
    "format_project_status",
    "format_relation",
    "format_relation_for",
    "format_success",
    "format_wiki_page_detail",
    "format_work_package_detail",
    "format_work_package_list",
    "has_decision_label",
]

_CUSTOM_FIELD_RE = _re.compile(r"^customField\d+$")

_DURATION = TypeAdapter(timedelta)

_MAX_DETAIL_ROWS = 50
_COMMENT_BUDGET = 8000
_EXCERPT_LENGTH = 120
_LABEL_RE = _re.compile(r"\[[A-Z]+:[A-Z_]+\]")
_DECISION_LABEL_RE = _re.compile(r"\[(?:\w+:)?decision\](?!\()", _re.IGNORECASE)
_DECISION_WORD_RE = _re.compile(
    r"\b(?:agreed|approved|chose|chosen|decided|decisions?|rejected)\b", _re.IGNORECASE
)

RELATION_WORDS = {
    "blocked": "blocked by",
    "duplicated": "duplicated by",
    "partof": "part of",
    "relates": "relates to",
    "required": "required by",
}


def duration_hours(value: str | None) -> float:
    """Convert an ISO 8601 duration such as ``PT1H30M`` to hours."""
    if not value:
        return 0.0
    return _DURATION.validate_python(value).total_seconds() / 3600


def format_incomplete(result: dict[str, Any]) -> str:
    """Say "showing N of M" if a collection holds fewer elements than its total."""
    shown = len(result.get("_embedded", {}).get("elements", []))
    total = result.get("total", shown)
    if shown >= total:
        return ""
    return f"\n⚠️ Incomplete list: showing {shown} of {total}\n"


def _relation_words(relation_type: str) -> str:
    return RELATION_WORDS.get(relation_type, relation_type)


def format_relation(rel: dict[str, Any]) -> str:
    """Format the type, both ends and details of a relation as stored.

    OpenProject stores some types as their reverse with the ends swapped, so
    every value comes from the response.
    """
    rel_type = rel.get("type", "Unknown")
    source = link_target(rel, "from")
    target = link_target(rel, "to")
    text = f"**Type**: {rel_type}\n"
    text += f"**From**: {source.label}\n"
    text += f"**To**: {target.label}\n"
    text += f"**Meaning**: #{source.id or '?'} {_relation_words(rel_type)} #{target.id or '?'}\n"
    if rel.get("lag"):
        text += f"**Lag**: {rel['lag']} days\n"
    if rel.get("description"):
        text += f"**Description**: {rel['description']}\n"
    return text


def format_relation_for(rel: dict[str, Any], work_package_id: int) -> str:
    """Format a relation as a list item read from one work package's side.

    ``blocked by #12: subject`` means that #12 blocks ``work_package_id``.
    """
    source = link_target(rel, "from")
    target = link_target(rel, "to")
    rel_type = rel.get("type", "Unknown")
    if source.id == str(work_package_id):
        words, other = _relation_words(rel_type), target
    else:
        reverse = rel.get("reverseType")
        words = _relation_words(reverse) if reverse else f"reverse of {rel_type}"
        other = source
    details = f"relation #{rel.get('id', 'N/A')}"
    if rel.get("lag"):
        details += f", lag {rel['lag']} days"
    text = f"- {words} {other.label} ({details})\n"
    if rel.get("description"):
        text += f"  Description: {rel['description']}\n"
    return text


def format_project_status(project: dict) -> str:
    """Return the name of the project status, or why there is none.

    OpenProject leaves the link out if the user has no permission to see it.
    """
    links = project.get("_links", {})
    if "status" not in links:
        return "not visible to this user"
    return (links["status"] or {}).get("title") or "not set"


def comment_text(activity: dict[str, Any]) -> str:
    """Return the comment of an activity, empty if it holds only field changes."""
    return ((activity.get("comment") or {}).get("raw") or "").strip()


def comments_by_age(activities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the activities that hold a comment, oldest first."""
    return sorted(
        (a for a in activities if comment_text(a)),
        key=lambda a: (a.get("createdAt") or "", a.get("id") or 0),
    )


def has_decision_label(activity: dict[str, Any]) -> bool:
    """Tell whether a comment has a label such as [DECISION] or [AI:DECISION]."""
    return bool(_DECISION_LABEL_RE.search(comment_text(activity)))


def change_texts(activity: dict[str, Any]) -> list[str]:
    """Return the field changes of an activity as plain text."""
    return [change.get("raw") or "" for change in activity.get("details") or []]


def _comment_marks(text: str) -> list[str]:
    """Return the labels and decision words in a text, each one once."""
    words = (word.lower() for word in _DECISION_WORD_RE.findall(text))
    return list(dict.fromkeys([*_LABEL_RE.findall(text), *words]))


def _format_comment_line(activity: dict[str, Any], user_names: dict[str, str]) -> str:
    """Format a comment as one line: ID, date, author, length and first words.

    Labels such as ``[AI:STATE]`` and words such as "approved" that come after
    the first words are named.
    """
    comment = comment_text(activity)
    words = " ".join(comment.split())
    excerpt = words[:_EXCERPT_LENGTH]
    if len(words) > _EXCERPT_LENGTH:
        excerpt += "…"
    shown = _comment_marks(excerpt)
    hidden = [mark for mark in _comment_marks(words) if mark not in shown]
    if hidden:
        excerpt += f" also contains {', '.join(hidden)}"
    date = (activity.get("createdAt") or "Unknown").split("T")[0]
    author = activity_author(activity, user_names)
    internal = "internal, " if activity.get("internal") else ""
    return (
        f"- #{activity.get('id', '?')} {date} {author}"
        f" ({internal}{len(comment):,} characters): {excerpt}\n"
    )


def _format_full_comment(activity: dict[str, Any], user_names: dict[str, str]) -> str:
    """Format a comment as a heading with author and date, and the quoted text."""
    date = (activity.get("createdAt") or "Unknown").split("T")[0]
    internal = ", internal" if activity.get("internal") else ""
    text = f"**{activity_author(activity, user_names)}** ({date}{internal}):\n"
    text += "".join(f"> {line}\n" for line in comment_text(activity).splitlines())
    return text + "\n"


def _format_comment_history(
    activities: list[dict[str, Any]], user_names: dict[str, str], all_comments: bool
) -> str:
    """Format comments, oldest first, with a notice for all that is shortened.

    The newest comment is always complete. Comments before it are complete while
    the total stays within ``_COMMENT_BUDGET`` characters. A comment with a label
    such as ``[DECISION]`` or ``[AI:DECISION]`` is complete at any age.
    """
    comments = comments_by_age(activities)
    first_full = 0
    if not all_comments:
        total = 0
        for index in range(len(comments) - 1, -1, -1):
            total += len(comment_text(comments[index]))
            if total > _COMMENT_BUDGET:
                first_full = min(index + 1, len(comments) - 1)
                break
    shortened = [
        index < first_full and not has_decision_label(activity)
        for index, activity in enumerate(comments)
    ]

    text = "" if comments else "_No comments._\n"
    if count := sum(shortened):
        text += (
            f"_{count} older comment{'s' if count > 1 else ''} as one line"
            " each; a line can hide a decision. Before you act on a decision or"
            " change the plan, read the comment (`get_activity` with its # ID) or"
            " all of them (`all_comments=true`)._\n"
        )
    for index, activity in enumerate(comments):
        if shortened[index]:
            text += _format_comment_line(activity, user_names)
            if not shortened[index + 1]:
                text += "\n"
        else:
            text += _format_full_comment(activity, user_names)

    changes = sum(len(change_texts(activity)) for activity in activities)
    if changes:
        text += (
            f"_{changes} field change{'s' if changes > 1 else ''} not shown:"
            " `list_work_package_activities`._\n"
        )
    return text


def format_project_list(projects: list[dict]) -> str:
    """Format project list with consistent styling.

    Args:
        projects: List of project dictionaries from API

    Returns:
        Formatted markdown string
    """
    if not projects:
        return "No projects found."

    text = f"✅ Found {len(projects)} project(s):\n\n"
    for project in projects:
        text += f"- **{project.get('name', 'Unnamed')}** (ID: {project.get('id')})\n"
        text += f"  Active: {'Yes' if project.get('active') else 'No'}\n"
        text += f"  Status: {format_project_status(project)}\n"
        if project.get("description"):
            desc = project.get("description", {})
            if isinstance(desc, dict):
                desc_text = desc.get("raw", "")[:100]
            else:
                desc_text = str(desc)[:100]
            if desc_text:
                text += f"  Description: {desc_text}...\n"
        text += "\n"
    return text


def due_date_of(work_package: dict[str, Any]) -> str | None:
    """Return the due date, which is ``date`` in a milestone."""
    return work_package.get("dueDate") or work_package.get("date")


def format_work_package_list(
    work_packages: list[dict],
    closed_states: dict[str, bool] | None,
    show_days_overdue: bool = False,
    show_days_until: bool = False,
    details: dict[int, str] | None = None,
) -> str:
    """Format work package list with embedded data and prominent status display.

    Args:
        work_packages: List of work package dictionaries from API
        closed_states: If a status counts as closed, by status ID; None if all
            rows are open
        show_days_overdue: If True, show how many days overdue each task is (for overdue filter)
        show_days_until: If True, show how many days until due (for due soon filter)
        details: More lines for each row, by work package ID

    Returns:
        Formatted markdown string with enhanced status visibility
    """
    if not work_packages:
        return "No work packages found."

    text = f"✅ Found {len(work_packages)} work package(s):\n\n"
    for wp in work_packages:
        wp_id = wp.get("id", "N/A")
        subject = wp.get("subject", "No title")

        # Extract data from both _embedded and _links (OpenProject uses both)
        embedded = wp.get("_embedded", {})
        links = wp.get("_links", {})

        status = link_target(wp, "status")
        status_name = status.title or "Unknown"

        # Status emoji indicator
        is_closed = (
            False if closed_states is None else closed_states.get(status.id or "")
        )
        if is_closed is None:
            status_emoji = "⚪"
            status_label = f"{status_name} (open or closed: unknown)"
        elif is_closed:
            status_emoji = "✅"
            status_label = f"{status_name} (CLOSED)"
        elif "progress" in status_name.lower():
            status_emoji = "🔄"
            status_label = status_name
        elif "blocked" in status_name.lower():
            status_emoji = "🚫"
            status_label = status_name
        elif "new" in status_name.lower() or "open" in status_name.lower():
            status_emoji = "📋"
            status_label = status_name
        else:
            status_emoji = "⚪"
            status_label = status_name

        # Main entry with prominent status
        text += f"### {status_emoji} #{wp_id}: {subject}\n"
        text += f"**Status**: {status_label}\n"

        # Type - try _embedded first, then _links
        type_data = embedded.get("type", {})
        if type_data and type_data.get("name"):
            text += f"  Type: {type_data.get('name')}\n"
        elif "type" in links:
            type_name = links["type"].get("title", "Unknown")
            text += f"  Type: {type_name}\n"

        # Priority - try _embedded first, then _links
        priority_data = embedded.get("priority", {})
        if priority_data and priority_data.get("name"):
            priority_name = priority_data.get("name", "Unknown")
        elif "priority" in links:
            priority_name = links["priority"].get("title", "Unknown")
        else:
            priority_name = None

        if priority_name:
            # Add priority emoji
            if (
                "immediate" in priority_name.lower()
                or "urgent" in priority_name.lower()
            ):
                priority_display = f"🔴 {priority_name}"
            elif "high" in priority_name.lower():
                priority_display = f"🟠 {priority_name}"
            elif "low" in priority_name.lower():
                priority_display = f"🟢 {priority_name}"
            else:
                priority_display = priority_name
            text += f"  Priority: {priority_display}\n"

        # Assignee is in _links
        assignee_name = link_target(wp, "assignee").title or "Unassigned"
        text += f"  Assignee: {assignee_name}\n"

        # Date fields with enhanced display for overdue/due soon
        if wp.get("startDate"):
            text += f"  Start: {wp['startDate']}\n"
        if due_date := due_date_of(wp):
            # Show days overdue if requested
            if show_days_overdue and "_days_overdue" in wp:
                days = wp["_days_overdue"]
                if days == 1:
                    text += f"  Due: {due_date} ⚠️ **{days} day overdue**\n"
                else:
                    text += f"  Due: {due_date} ⚠️ **{days} days overdue**\n"
            # Show days until if requested
            elif show_days_until and "_days_until" in wp:
                days = wp["_days_until"]
                if days == 0:
                    text += f"  Due: {due_date} 🔴 **Due today!**\n"
                elif days == 1:
                    text += f"  Due: {due_date} 🟠 **Due tomorrow**\n"
                else:
                    text += f"  Due: {due_date} ⏰ **Due in {days} days**\n"
            else:
                text += f"  Due: {due_date}\n"

        if details:
            text += details[wp["id"]]
        text += "\n"
    return text


def with_advice(summary: str, error: Exception) -> str:
    """Add to a one-line summary of an error what its other lines tell the caller to do.

    These are the wait that the server asks for and the time limit of the tool call.
    """
    advice = [
        line
        for line in str(error).splitlines()[1:]
        if line.startswith(REQUESTED_WAIT) or SETTING in line
    ]
    return " ".join([f"{summary.rstrip('.')}.", *advice]) if advice else summary


def _unavailable(error: Exception) -> str:
    """Say in one line that a section is missing and why."""
    cause = (str(error) or type(error).__name__).splitlines()[0][:300]
    return f"_Unavailable (fetch error)._ Cause: {with_advice(cause, error)}\n"


def format_work_package_detail(
    wp: dict,
    schema: dict | Exception,
    relations: list[dict] | None,
    activities: list[dict] | Exception,
    user_names: dict[str, str] | None = None,
    relations_note: str = "",
    all_comments: bool = False,
) -> str:
    """Format a single work package's full detail for AI consumption.

    Args:
        wp: Raw WP API dict.
        schema: Work package schema that names the custom fields, or the error of a failed fetch.
        relations: List of relation dicts, or None if the answer had none (empty list = no relations).
        activities: List of activity dicts, or the error of a failed fetch (empty list = no activity).
        user_names: Names of activity authors by user ID.
        relations_note: Text that says that the relations are incomplete.
        all_comments: Show every comment in full, without a limit.

    Returns:
        Formatted markdown string. All sections always present.
    """
    wp_id = wp.get("id", "N/A")
    subject = wp.get("subject", "No title")
    embedded = wp.get("_embedded", {})
    links = wp.get("_links", {})

    # --- Status ---
    status_data = embedded.get("status", {})
    status_name = status_data.get("name") or links.get("status", {}).get(
        "title", "Unknown"
    )

    # --- Type ---
    type_data = embedded.get("type", {})
    type_name = type_data.get("name") or links.get("type", {}).get("title", "Unknown")

    # --- Priority ---
    priority_data = embedded.get("priority", {})
    priority_name = priority_data.get("name") or links.get("priority", {}).get(
        "title", "Unknown"
    )
    if "immediate" in priority_name.lower() or "urgent" in priority_name.lower():
        priority_display = f"🔴 {priority_name}"
    elif "high" in priority_name.lower():
        priority_display = f"🟠 {priority_name}"
    elif "low" in priority_name.lower():
        priority_display = f"🟢 {priority_name}"
    else:
        priority_display = priority_name

    # --- Assignee / Author ---
    assignee = link_target(wp, "assignee").title or "Unassigned"
    author = links.get("author", {}).get("title", "Unknown")

    # --- Project ---
    project_link = links.get("project", {})
    project_name = project_link.get("title", "Unknown")
    project_href = project_link.get("href", "")
    project_id = project_href.rstrip("/").split("/")[-1] if project_href else "?"

    # --- Parent ---
    parent_link = links.get("parent", {})
    parent_title = parent_link.get("title")
    parent_href = parent_link.get("href", "")
    parent_id = parent_href.rstrip("/").split("/")[-1] if parent_href else None

    # --- Dates / progress ---
    start_date = wp.get("startDate", "—") or "—"
    due_date = due_date_of(wp) or "—"
    pct_done = wp.get("percentageDone", 0)

    # Header
    text = f"## WP #{wp_id}: {subject}\n\n"
    text += f"**Status**: {status_name}  |  **Type**: {type_name}  |  **Priority**: {priority_display}\n"
    text += f"**Assignee**: {assignee}  |  **Author**: {author}\n"
    text += f"**Project**: {project_name} (#{project_id})\n"
    if parent_id and parent_title:
        text += f"**Parent**: #{parent_id} {parent_title}\n"
    else:
        text += "**Parent**: None\n"
    text += (
        f"**Start**: {start_date}  |  **Due**: {due_date}  |  **% Done**: {pct_done}\n"
    )

    # --- Description ---
    text += "\n### Description\n"
    desc = wp.get("description")
    raw_desc = desc.get("raw", "").strip() if isinstance(desc, dict) else ""
    text += raw_desc if raw_desc else "_No description._"
    text += "\n"

    # --- Custom Fields ---
    text += "\n### Custom Fields\n"
    if isinstance(schema, Exception):
        text += _unavailable(schema)
    else:
        cf_keys = [k for k in wp if _CUSTOM_FIELD_RE.match(k)]
        if not cf_keys:
            text += "_None._\n"
        else:
            text += "| Field | Key | Value |\n"
            text += "|-------|-----|-------|\n"
            for key in sorted(cf_keys):
                label = schema.get(key, {}).get("name", key)
                value = wp[key]
                if value in (None, "", []):
                    display_value = "—"
                elif isinstance(value, dict) and "raw" in value:
                    display_value = value["raw"] or "—"
                else:
                    display_value = str(value)
                # Escape pipes and collapse newlines so the table cell stays intact
                display_value = display_value.replace("|", "\\|").replace("\n", " ")
                text += f"| {label} | {key} | {display_value} |\n"

    # --- Relations ---
    text += "\n### Relations\n"
    if relations is None:
        text += "_Unavailable (fetch error)._\n"
    elif not relations:
        text += "_None._\n"
    else:
        for rel in relations:
            text += format_relation_for(rel, wp_id)
        text += relations_note

    # --- Activity ---
    text += "\n### Activity\n"
    if isinstance(activities, Exception):
        text += _unavailable(activities)
    else:
        text += _format_comment_history(activities, user_names or {}, all_comments)

    return text


def format_error(error_message: str) -> str:
    """Format error message consistently.

    Args:
        error_message: Error message string

    Returns:
        Formatted error string with ❌ prefix
    """
    return f"❌ Error: {error_message}"


def format_success(message: str) -> str:
    """Format success message consistently.

    Args:
        message: Success message string

    Returns:
        Formatted success string with ✅ prefix
    """
    return f"✅ {message}"


def format_notes(resource: dict) -> str:
    """Format what the caller must know about a write that succeeded.

    Args:
        resource: The answer of a write method of the client

    Returns:
        str: One line for each note, or an empty string
    """
    return "".join(f"\n⚠️ {note}" for note in resource.get("_notes", []))


def validate_pagination(
    offset: int, page_size: int, details: bool = False
) -> str | None:
    """Validate the row-offset pagination args shared by paged tools.

    ``offset`` is a starting *row* index and must be non-negative AND a multiple
    of ``page_size``. The OpenProject API pages at page-size boundaries (the
    client maps a row offset to a 1-based page number), so a non-boundary offset
    like ``offset=1`` would silently return the containing page and misreport the
    row range in the footer. Rejecting it up front keeps the row-offset contract
    truthful and gives the caller a corrective message.

    Returns a formatted error string when invalid, or ``None`` when the args are
    acceptable.
    """
    if page_size < 1 or page_size > 100:
        return format_error("page_size must be between 1 and 100")
    if details and page_size > _MAX_DETAIL_ROWS:
        return format_error(
            f"With details=true, page_size must be at most {_MAX_DETAIL_ROWS}"
        )
    if offset < 0:
        return format_error("offset must be >= 0")
    if offset % page_size != 0:
        return format_error(
            f"offset must be a multiple of page_size ({page_size}); got {offset}. "
            f"Page with offset=0, {page_size}, {2 * page_size}, …"
        )
    return None


def format_page_footer(offset: int, page_size: int, shown: int, total: int) -> str:
    """Say which rows a page shows and how to get the next page.

    Empty when the page holds the whole list.
    """
    if not shown:
        if offset and total:
            return (
                f"\n📄 **Pagination**: offset={offset} is past the end, {total} total\n"
            )
        return ""
    if total <= page_size:
        return ""
    end = offset + shown
    text = f"\n📄 **Pagination**: Showing {offset + 1}-{end} of {total} total\n"
    if end < total:
        text += (
            f"   Use `offset={offset + page_size}, page_size={page_size}`"
            " to see next page\n"
        )
    return text


def format_news_list(news_items: list[dict]) -> str:
    """Format news list with project, author, and dates.

    Args:
        news_items: List of news dictionaries from API

    Returns:
        Formatted markdown string
    """
    if not news_items:
        return "No news entries found."

    text = f"📰 News List ({len(news_items)} item{'s' if len(news_items) != 1 else ''}):\n\n"

    for news in news_items:
        news_id = news.get("id", "N/A")
        title = news.get("title", "No title")
        summary = news.get("summary", "")
        created_at = news.get("createdAt", "Unknown")

        # Format date to be more readable (YYYY-MM-DD)
        if created_at and created_at != "Unknown":
            try:
                created_date = created_at.split("T")[0]
            except Exception:
                created_date = created_at
        else:
            created_date = created_at

        # Extract project and author from _links
        links = news.get("_links", {})
        project_name = links.get("project", {}).get("title", "Unknown Project")
        author_name = links.get("author", {}).get("title", "Unknown Author")

        # Build formatted entry
        text += f"**{news_id}. {title}**\n"
        text += f"   📁 Project: {project_name}\n"
        text += f"   👤 Author: {author_name}\n"
        text += f"   📅 Created: {created_date}\n"

        if summary:
            # Truncate summary if too long
            summary_preview = summary[:150] + "..." if len(summary) > 150 else summary
            text += f"   📝 {summary_preview}\n"

        text += "\n"

    return text


def format_news_detail(news_item: dict) -> str:
    """Format detailed news entry with full content.

    Args:
        news_item: News dictionary from API

    Returns:
        Formatted markdown string
    """
    text = f"📰 News Entry #{news_item.get('id')}\n\n"

    # Title
    title = news_item.get("title", "No title")
    text += f"# {title}\n\n"

    # Metadata
    links = news_item.get("_links", {})
    project_name = links.get("project", {}).get("title", "Unknown Project")
    author_name = links.get("author", {}).get("title", "Unknown Author")
    created_at = news_item.get("createdAt", "Unknown")

    # Format date
    if created_at and created_at != "Unknown":
        try:
            created_date = created_at.split("T")[0]
            created_time = (
                created_at.split("T")[1].split(".")[0] if "T" in created_at else ""
            )
            created_display = f"{created_date} {created_time}"
        except Exception:
            created_display = created_at
    else:
        created_display = created_at

    text += f"**Project**: {project_name}\n"
    text += f"**Author**: {author_name}\n"
    text += f"**Created**: {created_display}\n\n"

    # Summary
    summary = news_item.get("summary", "")
    if summary:
        text += f"## Summary\n\n{summary}\n\n"

    # Description (full content with markdown)
    description = news_item.get("description", {})
    if description:
        if isinstance(description, dict):
            desc_text = description.get("raw", "")
        else:
            desc_text = str(description)

        if desc_text:
            text += f"## Description\n\n{desc_text}\n\n"

    # Links section
    text += "---\n"
    text += "**Links**:\n"
    if "self" in links:
        text += f"- [View in OpenProject]({links['self'].get('href', '#')})\n"
    if "project" in links:
        text += f"- [Project]({links['project'].get('href', '#')})\n"

    return text


def format_wiki_page_detail(page: dict) -> str:
    """Format a single wiki page with full content."""
    title = page.get("title", "Untitled")
    slug = page.get("slug", page.get("id", "N/A"))
    updated = page.get("updatedAt", "")
    content_raw = (
        page.get("content", {}).get("raw", "")
        if isinstance(page.get("content"), dict)
        else ""
    )

    text = f"✅ **Wiki Page: {title}**\n\n"
    text += f"**Slug**: `{slug}`\n"
    if updated:
        text += f"**Updated**: {updated[:10]}\n"

    parent_links = page.get("_links", {}).get("parent", {})
    if parent_links and parent_links.get("href"):
        text += f"**Parent**: {parent_links.get('title', parent_links['href'])}\n"

    if content_raw:
        text += f"\n---\n{content_raw}\n"
    return text


def format_failure(action: str, error: Exception) -> str:
    """Format the exception of a write tool.

    A ValueNotStoredError says that the write happened, so it gets no
    "Failed to ..." prefix, which would invite a retry. An UnconfirmedWriteError
    says that the write possibly happened, so it does not get that prefix either.

    Args:
        action: What the tool tried to do, e.g. "assign work package"
        error: The exception that the client raised

    Returns:
        str: Formatted error message
    """
    if isinstance(error, ValueNotStoredError):
        return format_error(str(error))
    if isinstance(error, UnconfirmedWriteError):
        return format_error(f"Tried to {action}. {error}")
    return format_error(f"Failed to {action}: {error!s}")
