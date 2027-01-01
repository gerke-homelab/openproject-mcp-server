"""Weekly report generation tools."""

import asyncio
import json
import re
import textwrap
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from pydantic import Field

from src.client import OpenProjectAPIError
from src.server import get_client
from src.tool_registry import tracked_tool
from src.tools.tool_input import ToolInput
from src.utils import dates
from src.utils.dates import IsoDate
from src.utils.formatting import format_error
from src.utils.hal import link_target
from src.utils.report_formatter import (
    RAW_ITEMS_LIMIT,
    format_report_data_json,
    format_weekly_report_markdown,
)


class GenerateWeeklyReportInput(ToolInput):
    """Input model for generating weekly reports."""

    project_id: int = Field(..., description="Project ID to generate report for", gt=0)
    from_date: IsoDate = Field(..., description="Report start date (YYYY-MM-DD)")
    to_date: IsoDate = Field(..., description="Report end date (YYYY-MM-DD)")
    sprint_goal: str | None = Field(None, description="Optional sprint goal text")
    team_name: str | None = Field(None, description="Optional team/squad name")
    format: str = Field("markdown", description="Output format: 'markdown' or 'json'")


class GetReportDataInput(ToolInput):
    """Input model for getting raw report data."""

    project_id: int = Field(..., description="Project ID", gt=0)
    from_date: IsoDate = Field(..., description="Start date (YYYY-MM-DD)")
    to_date: IsoDate = Field(..., description="End date (YYYY-MM-DD)")


_CLOSED_KEYWORDS = ("closed", "done", "resolved", "completed", "finished")
_CLOSED_LOOKBACK = timedelta(days=30)
_RELATION_BATCH = 300


_FULL_LISTS = {
    "work_packages": "generate_weekly_report in markdown lists each one read",
    "members": "list_project_members lists all",
    "time_entries": "list_time_entries pages through those of all projects",
    "relations": "list_work_package_relations lists those of one work package",
}
_CURRENT_STATE = (
    "this server does not give the state at the end of the period: work that changed "
    "again later can be missing, and statuses and other values are the current ones"
)
_CURRENT_RELATIONS = "current relations, because OpenProject keeps no past ones"


@dataclass
class _Part:
    """One collection that a report reads, or the reason why it has none."""

    items: list[dict] = field(default_factory=list)
    total: int = 0
    error: str | None = None
    caveat: str | None = None

    def notice(self, name: str, *, raw: bool) -> str | None:
        """Say what is not read, or with ``raw`` not listed, in full."""
        if self.error is not None:
            return f"not read: {self.error}"
        notes = [self.caveat] if self.caveat else []
        if len(self.items) < self.total:
            notes.append(f"metrics cover {len(self.items)} of {self.total}")
        if raw and len(self.items) > RAW_ITEMS_LIMIT:
            notes.append(
                f"showing the newest {RAW_ITEMS_LIMIT} of {self.total} raw items "
                f"({_FULL_LISTS[name]})"
            )
        return "; ".join(notes) or None


@dataclass
class _ReportInputs:
    project: dict
    work_packages: _Part
    members: _Part
    time_entries: _Part
    relations: _Part

    def notices(self, *, raw: bool) -> dict[str, str]:
        """Name each part that the report does not hold in full."""
        notices = {
            "work_packages": self.work_packages.notice("work_packages", raw=raw),
            "members": self.members.notice("members", raw=raw),
            "time_entries": self.time_entries.notice("time_entries", raw=raw),
            "relations": self.relations.notice("relations", raw=True),
        }
        return {name: note for name, note in notices.items() if note}


def _newest_first(items: list[dict]) -> list[dict]:
    """Sort by the last change; relations have no dates and sort by ID."""
    return sorted(
        items, key=lambda item: (item.get("updatedAt") or "", item["id"]), reverse=True
    )


def _part(result: dict) -> _Part:
    items = result["_embedded"]["elements"]
    return _Part(_newest_first(items), result.get("total", len(items)))


def _error_summary(error: Exception) -> str:
    """Return the first line of an error without URL queries, or else its type."""
    first_line = str(error).strip().split("\n")[0]
    without_queries = re.sub(r"\?[^\s:]+", "", first_line)
    return textwrap.shorten(without_queries, 200, placeholder=" ...") or (
        type(error).__name__
    )


async def _optional(request: Awaitable[dict]) -> _Part:
    try:
        return _part(await request)
    except Exception as e:
        return _Part(error=_error_summary(e))


def _is_closed(status_name: str | None) -> bool:
    return any(keyword in (status_name or "").lower() for keyword in _CLOSED_KEYWORDS)


def _is_in_report(wp: dict, first: date, last: date) -> bool:
    """Whether a work package changed in the period, in days of the host.

    Closed work also counts if its last change is in the 30 days before the end.
    """
    updated = dates.local_date(wp["updatedAt"])
    if first <= updated <= last or first <= dates.local_date(wp["createdAt"]) <= last:
        return True
    return (
        _is_closed(link_target(wp, "status").title)
        and last - _CLOSED_LOOKBACK <= updated <= last
    )


def _between(low: str, high: str) -> dict:
    return {"operator": "<>d", "values": [low, high]}


_ANY_STATUS: dict[str, Any] = {"operator": "*", "values": []}


def _closed_queries(
    first: date, last: date, closed_ids: list[str]
) -> list[dict[str, dict]]:
    """Build the filter for work closed before the period, in the look-back time.

    Both ends of a date range are inclusive on the server, so this query and the
    one of the period share the second of the border.
    """
    if not closed_ids or last - _CLOSED_LOOKBACK >= first:
        return []
    lookback = dates.start_of_day(last - _CLOSED_LOOKBACK)
    return [
        {
            "status": {"operator": "=", "values": closed_ids},
            "updatedAt": _between(lookback, dates.start_of_day(first)),
        }
    ]


async def _run_queries(
    client: Any,
    project_id: int,
    queries: list[dict[str, dict]],
    at_time: str | None = None,
) -> tuple[list[dict], int]:
    """Return the work packages of all queries, and how many were not read."""
    results = await asyncio.gather(
        *(
            client.get_work_packages(
                project_id=project_id,
                filters=json.dumps([{name: spec} for name, spec in query.items()]),
                at_time=at_time,
            )
            for query in queries
        ),
        return_exceptions=True,
    )
    found: dict[int, dict] = {}
    unread = 0
    for result in results:
        if isinstance(result, BaseException):
            raise result
        elements = result["_embedded"]["elements"]
        unread += result.get("total", len(elements)) - len(elements)
        found.update({wp["id"]: wp for wp in elements})
    return list(found.values()), unread


async def _read_state_at_end(
    client: Any, project_id: int, first: date, last: date, closed_ids: list[str]
) -> _Part:
    """Read the work of a past period as it was at the end of the period.

    OpenProject merges quick changes by one user into one version, whose
    ``updatedAt`` can be later than the time that is read. Such a version counts
    as changed on the last day.
    """
    queries = [
        {"status": _ANY_STATUS, "updatedAt": _between(dates.start_of_day(first), "")},
        *_closed_queries(first, last, closed_ids),
    ]
    found, unread = await _run_queries(
        client, project_id, queries, at_time=dates.end_of_day(last)
    )
    covered = [
        wp
        for wp in found
        if dates.local_date(wp["updatedAt"]) > last or _is_in_report(wp, first, last)
    ]
    return _Part(_newest_first(covered), len(covered) + unread)


async def _read_current_state(
    client: Any, project_id: int, first: date, last: date, closed_ids: list[str]
) -> _Part:
    """Read the work whose last change or creation is in the period."""
    start = dates.start_of_day(first)
    end = dates.start_of_day(last + timedelta(days=1))
    queries = [
        {"status": _ANY_STATUS, "updatedAt": _between(start, end)},
        *_closed_queries(first, last, closed_ids),
    ]
    if last < dates.today():
        queries.append(
            {
                "status": _ANY_STATUS,
                "updatedAt": _between(end, ""),
                "createdAt": _between(start, end),
            }
        )
    found, unread = await _run_queries(client, project_id, queries)
    covered = [wp for wp in found if _is_in_report(wp, first, last)]
    return _Part(_newest_first(covered), len(covered) + unread)


async def _read_work_packages(
    client: Any, project_id: int, first: date, last: date
) -> _Part:
    statuses = (await client.get_statuses())["_embedded"]["elements"]
    closed_ids = [str(s["id"]) for s in statuses if _is_closed(s["name"])]
    if last >= dates.today():
        return await _read_current_state(client, project_id, first, last, closed_ids)
    try:
        return await _read_state_at_end(client, project_id, first, last, closed_ids)
    except OpenProjectAPIError as e:
        if not e.is_invalid_query:
            raise
    part = await _read_current_state(client, project_id, first, last, closed_ids)
    part.caveat = _CURRENT_STATE
    return part


async def _read_relations(client: Any, work_packages: list[dict]) -> dict:
    ids = [str(wp["id"]) for wp in work_packages]
    found: dict[int, dict] = {}
    unread = 0
    for start in range(0, len(ids), _RELATION_BATCH):
        batch = ids[start : start + _RELATION_BATCH]
        result = await client.list_work_package_relations(
            json.dumps([{"involved": {"operator": "=", "values": batch}}])
        )
        elements = result["_embedded"]["elements"]
        unread += result.get("total", len(elements)) - len(elements)
        found.update({rel["id"]: rel for rel in elements})
    return {
        "total": len(found) + unread,
        "_embedded": {"elements": list(found.values())},
    }


async def _read_report_inputs(
    project_id: int, from_date: str, to_date: str
) -> _ReportInputs:
    client: Any = get_client()
    first, last = date.fromisoformat(from_date), date.fromisoformat(to_date)
    time_filters = [
        {"spentOn": {"operator": "<>d", "values": [from_date, to_date]}},
        {"project": {"operator": "=", "values": [str(project_id)]}},
    ]
    project = await client.get_project(project_id)
    work_packages, members, time_entries = await asyncio.gather(
        _read_work_packages(client, project_id, first, last),
        _optional(client.get_memberships(project_id=project_id)),
        _optional(client.get_time_entries(filters=json.dumps(time_filters))),
    )
    relations = await _optional(_read_relations(client, work_packages.items))
    if work_packages.items and last < dates.today():
        relations.caveat = _CURRENT_RELATIONS
    return _ReportInputs(project, work_packages, members, time_entries, relations)


async def _generate_weekly_report_impl(input: GenerateWeeklyReportInput) -> str:
    """Internal implementation of weekly report generation.

    This function does the actual work of generating the report.
    It is called by the @tracked_tool wrapper.
    """
    try:
        if input.from_date > input.to_date:
            return format_error("from_date must be before or equal to to_date")

        inputs = await _read_report_inputs(
            input.project_id, input.from_date, input.to_date
        )

        if input.format.lower() == "json":
            data = format_report_data_json(
                project=inputs.project,
                work_packages=inputs.work_packages.items,
                time_entries=inputs.time_entries.items,
                members=inputs.members.items,
                relations=inputs.relations.items,
            )
            data["incomplete"] = inputs.notices(raw=True)
            return json.dumps(data, indent=2, ensure_ascii=False)

        report = format_weekly_report_markdown(
            project=inputs.project,
            work_packages=inputs.work_packages.items,
            time_entries=inputs.time_entries.items,
            members=inputs.members.items,
            from_date=input.from_date,
            to_date=input.to_date,
            sprint_goal=input.sprint_goal,
            team_name=input.team_name,
            relations=inputs.relations.items,
        )
        for name, note in inputs.notices(raw=False).items():
            report += f"\n\n**{name}**: {note}"
        return report

    except Exception as e:
        return format_error(f"Failed to generate weekly report: {e!s}")


@tracked_tool(
    tags={
        "read",
        "reports",
        "reports-read",
        "generate_weekly_report",
    }
)
async def generate_weekly_report(input: GenerateWeeklyReportInput) -> str:
    """Generate comprehensive weekly Agile/Scrum report automatically.

    This tool creates a full weekly report following the Agile/Scrum template with
    8 main sections:
    - A. General information (project, team, sprint)
    - B. Executive summary (progress, deliverables, blockers)
    - C. Delivery & backlog movement (done, in progress, planned)
    - D. Resources & capacity (team size, hours logged)
    - E. Impediments & dependencies (blockers, risks)
    - F. Quality & stability (bugs, incidents)
    - G. Next week plan (priorities)
    - H. Sprint health & improvements (retro signals)

    The tool automatically collects all necessary data from OpenProject including:
    - Project information
    - Work packages filtered by date range
    - Team members
    - Time entries for capacity tracking
    - Work package relations for dependencies

    A past period shows work as it was at its end. Without an Enterprise token,
    OpenProject gives that only for a period that ended yesterday; otherwise the
    report says that it shows current values.

    Args:
        input: Report parameters including project_id, date range, and optional metadata

    Returns:
        Complete weekly report in markdown or JSON format

    Example:
        {
            "project_id": 5,
            "from_date": "2025-12-02",
            "to_date": "2025-12-08",
            "sprint_goal": "Complete user authentication feature",
            "team_name": "Backend Team Alpha",
            "format": "markdown"
        }
    """
    return await _generate_weekly_report_impl(input)


@tracked_tool(tags={"read", "reports", "reports-read", "get_report_data"})
async def get_report_data(input: GetReportDataInput) -> str:
    """Get raw data for weekly report in JSON format for custom processing.

    This tool collects all the data needed for a weekly report but returns it
    as structured JSON instead of a formatted report. This allows you to:
    - Create custom report formats
    - Add additional analysis
    - Combine with other data sources
    - Build custom visualizations

    The returned data includes:
    - Project information
    - Work packages by status (done, in_progress, planned, blocked, de_scoped), time
      entries, members and relations (newest 20 of each; metrics cover all)
    - Calculated metrics (counts, hours, percentages)
    - Identified blockers

    Args:
        input: Project ID and date range

    Returns:
        JSON string with all report data structured for custom processing

    Example:
        {
            "project_id": 5,
            "from_date": "2025-12-02",
            "to_date": "2025-12-08"
        }
    """
    try:
        if input.from_date > input.to_date:
            return format_error("from_date must be before or equal to to_date")

        inputs = await _read_report_inputs(
            input.project_id, input.from_date, input.to_date
        )
        result = {
            "metadata": {
                "project_id": input.project_id,
                "from_date": input.from_date,
                "to_date": input.to_date,
                "generated_at": dates.now().isoformat(),
                "work_packages_count": len(inputs.work_packages.items),
                "time_entries_count": len(inputs.time_entries.items),
                "members_count": len(inputs.members.items),
                "incomplete": inputs.notices(raw=True),
            },
            "data": format_report_data_json(
                project=inputs.project,
                work_packages=inputs.work_packages.items,
                time_entries=inputs.time_entries.items,
                members=inputs.members.items,
                relations=inputs.relations.items,
            ),
        }

        return json.dumps(result, indent=2, ensure_ascii=False)

    except Exception as e:
        return format_error(f"Failed to get report data: {e!s}")


@tracked_tool(
    tags={
        "read",
        "reports",
        "reports-read",
        "generate_this_week_report",
    }
)
async def generate_this_week_report(
    project_id: int, team_name: str | None = None
) -> str:
    """Quick shortcut to generate weekly report for the current week (Monday-Sunday).

    This is a convenience tool that automatically calculates the current week's
    date range and generates a report. It uses Monday as the start of the week.

    Args:
        project_id: Project ID to generate report for
        team_name: Optional team/squad name

    Returns:
        Complete weekly report in markdown format for the current week

    Example:
        {
            "project_id": 5,
            "team_name": "Backend Team"
        }
    """
    try:
        # Calculate current week (Monday to Sunday)
        current_day = dates.today()

        # Get Monday of current week
        monday = current_day - timedelta(days=current_day.weekday())
        from_date = monday.strftime("%Y-%m-%d")

        # Get Sunday of current week
        sunday = monday + timedelta(days=6)
        to_date = sunday.strftime("%Y-%m-%d")

        # Generate report
        input_data = GenerateWeeklyReportInput(
            project_id=project_id,
            from_date=from_date,
            to_date=to_date,
            team_name=team_name,
            sprint_goal=None,
            format="markdown",
        )

        return await _generate_weekly_report_impl(input_data)

    except Exception as e:
        return format_error(f"Failed to generate this week's report: {e!s}")


@tracked_tool(
    tags={
        "read",
        "reports",
        "reports-read",
        "generate_last_week_report",
    }
)
async def generate_last_week_report(
    project_id: int, team_name: str | None = None
) -> str:
    """Quick shortcut to generate weekly report for last week (Monday-Sunday).

    This is a convenience tool that automatically calculates last week's
    date range and generates a report.

    Args:
        project_id: Project ID to generate report for
        team_name: Optional team/squad name

    Returns:
        Complete weekly report in markdown format for last week

    Example:
        {
            "project_id": 5,
            "team_name": "Backend Team"
        }
    """
    try:
        # Calculate last week (Monday to Sunday)
        current_day = dates.today()

        # Get Monday of last week
        last_monday = current_day - timedelta(days=current_day.weekday() + 7)
        from_date = last_monday.strftime("%Y-%m-%d")

        # Get Sunday of last week
        last_sunday = last_monday + timedelta(days=6)
        to_date = last_sunday.strftime("%Y-%m-%d")

        # Generate report
        input_data = GenerateWeeklyReportInput(
            project_id=project_id,
            from_date=from_date,
            to_date=to_date,
            team_name=team_name,
            sprint_goal=None,
            format="markdown",
        )

        return await _generate_weekly_report_impl(input_data)

    except Exception as e:
        return format_error(f"Failed to generate last week's report: {e!s}")
