"""Unit tests for weekly report formatting on collection elements."""

from live_shapes import link, time_entry, work_package

from src.utils.report_formatter import (
    calculate_metrics,
    detect_blockers,
    format_work_package_row,
)


def test_row_shows_type_assignee_and_status():
    wp = work_package(
        7,
        "Crash",
        type_="Bug",
        status="In progress",
        assignee=link("users", 6, "Grace"),
        dueDate="2026-07-01",
    )
    assert (
        format_work_package_row(wp)
        == "| [Bug #7] | Crash | Grace | 2026-07-01 | In progress |"
    )


def test_row_of_a_milestone_shows_its_date():
    wp = work_package(7, "Launch", type_="Milestone", status="New", date="2026-07-01")
    del wp["dueDate"]
    assert (
        format_work_package_row(wp)
        == "| [Milestone #7] | Launch | Unassigned | 2026-07-01 | New |"
    )


def test_blocked_status_is_a_blocker():
    wp = work_package(7, "Stuck", status="Blocked")
    assert detect_blockers([wp])[0]["assignee"] == "Unassigned"


def test_metrics_count_types_and_hours_by_activity():
    metrics = calculate_metrics(
        [work_package(7, "Crash", type_="Bug")],
        [time_entry(1, "PT1H30M"), time_entry(2, "P1DT2H")],
    )
    assert metrics["bug_count"] == 1
    assert metrics["total_hours"] == 27.5
    assert metrics["dev_hours"] == 27.5
