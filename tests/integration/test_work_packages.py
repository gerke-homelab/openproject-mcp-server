"""Integration tests: work packages."""

import json
import re
import time
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from fastmcp.exceptions import ToolError

from src.client import OpenProjectClient, ValueNotStoredError, _verify_stored
from src.tools.hierarchy import list_work_package_children
from src.tools.work_packages import (
    CreateWorkPackageInput,
    UpdateWorkPackageInput,
    create_work_package,
    search_work_packages,
    unassign_work_package,
    update_work_package,
)
from tests.integration.conftest import extract_elements, find_page

pytestmark = pytest.mark.integration


async def test_list_work_packages(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_work_packages(project_id=project_id, page_size=5)
    assert isinstance(extract_elements(result), list)


async def test_create_get_update_delete(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    result = await client.create_work_package(
        {"project": project_id, "subject": "integration-test-crud", "type": wp_type_id}
    )
    wp_id = result.get("id")
    assert wp_id, f"No id in create response: {result}"

    try:
        fetched = await client.get_work_package(wp_id)
        assert fetched["id"] == wp_id
        assert fetched["subject"] == "integration-test-crud"

        updated = await client.update_work_package(
            wp_id, {"description": "integration test update"}
        )
        assert updated.get("id") == wp_id
    finally:
        await client.delete_work_package(wp_id)


async def test_search_work_packages(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    result = await client.create_work_package(
        {
            "project": project_id,
            "subject": "search-target-unique-xyz",
            "type": wp_type_id,
        }
    )
    wp_id = result["id"]
    try:
        filters = json.dumps(
            [
                {
                    "subjectOrId": {
                        "operator": "**",
                        "values": ["search-target-unique-xyz"],
                    }
                }
            ]
        )
        found = await client.get_work_packages(filters=filters)
        ids = [e["id"] for e in extract_elements(found)]
        assert wp_id in ids, f"Created WP {wp_id} not found in search results: {ids}"
    finally:
        await client.delete_work_package(wp_id)


async def test_pagination_offset_traverses_all_pages(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    """Offset paging must reach rows beyond the first page (regression: WP #1011).

    OpenProject's `offset` query param is a 1-based page number; the client
    translates the caller's row offset into it. Before the fix, `offset=page_size`
    was sent verbatim, asked for page N, and returned zero results — stranding
    every row past the first page. This creates 3 WPs and walks them with
    page_size=2 (two pages), asserting the second page is non-empty and every
    created WP is reachable exactly once.
    """
    marker = "pgtraverse-probe-wp1011"
    page_size = 2
    created: list[int] = []
    try:
        for i in range(3):
            res = await client.create_work_package(
                {
                    "project": project_id,
                    "subject": f"{marker}-{i}",
                    "type": wp_type_id,
                }
            )
            created.append(res["id"])

        filters = json.dumps([{"subjectOrId": {"operator": "**", "values": [marker]}}])

        # Walk every page via row-offset stepping and union the IDs seen.
        seen: list[int] = []
        second_page_nonempty = False
        offset = 0
        while True:
            page = await client.get_work_packages(
                project_id=project_id,
                filters=filters,
                offset=offset,
                page_size=page_size,
            )
            elements = extract_elements(page)
            if offset == page_size:  # the exact offset that WP #1011 broke
                second_page_nonempty = bool(elements)
            seen.extend(e["id"] for e in elements)
            if offset + page_size >= page.get("total", 0):
                break
            offset += page_size

        assert second_page_nonempty, (
            "offset=page_size returned zero results — WP #1011 regression"
        )
        for wp_id in created:
            assert wp_id in seen, f"WP {wp_id} unreachable via offset paging: {seen}"
        assert len(seen) == len(set(seen)), f"duplicate IDs across pages: {seen}"
    finally:
        for wp_id in created:
            try:
                await client.delete_work_package(wp_id)
            except Exception:
                pass  # best-effort cleanup; don't mask assertion failures


async def test_list_types(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_types(project_id)
    types = extract_elements(result)
    assert types, "Expected at least one WP type"
    assert all("id" in t and "name" in t for t in types)


async def test_list_statuses(client: OpenProjectClient) -> None:
    result = await client.get_statuses()
    statuses = extract_elements(result)
    assert statuses, "Expected at least one status"
    assert all("id" in s and "name" in s for s in statuses)


async def test_list_priorities(client: OpenProjectClient) -> None:
    result = await client.get_priorities()
    priorities = extract_elements(result)
    assert priorities, "Expected at least one priority"
    assert all("id" in p and "name" in p for p in priorities)


async def test_empty_search_points_to_a_match_in_a_comment(
    client: OpenProjectClient, fresh_wp: int, project_id: int
) -> None:
    marker = f"marker{uuid.uuid4().hex}"
    await client.add_work_package_comment(fresh_wp, f"Says {marker} here")
    with patch("src.tools.work_packages.get_client", return_value=client):
        empty = await search_work_packages(marker, project_id=project_id)
        found = await search_work_packages(
            marker, project_id=project_id, active_only=False, full_text=True
        )
    assert "- Closed: none match." in empty
    assert "1 match. To see them, use full_text=true, active_only=false." in empty
    assert f"#{fresh_wp}:" in found


async def test_add_comment_and_activities(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    await client.add_work_package_comment(fresh_wp, "integration test comment")
    result = await client.get_work_package_activities(fresh_wp)
    activities = result.get("_embedded", {}).get("elements", [])
    assert any(
        "integration test comment" in str(a.get("comment", {}).get("raw", ""))
        for a in activities
    ), f"Comment not found in activities: {activities}"


async def test_assign_and_unassign(
    client: OpenProjectClient, fresh_wp: int, current_user_id: int
) -> None:
    # Use an available assignee from the WP's project rather than the current user,
    # since the current user may not have an assignable role in this project.
    available = await client.get_available_assignees(fresh_wp)
    assignees = available.get("_embedded", {}).get("elements", [])
    if not assignees:
        pytest.skip("No assignable users for this work package")

    assignee_id = assignees[0]["id"]
    updated = await client.update_work_package(fresh_wp, {"assignee_id": assignee_id})
    assignee_href = updated.get("_links", {}).get("assignee", {}).get("href", "")
    assert str(assignee_id) in assignee_href, (
        f"Expected user {assignee_id} as assignee, got href: {assignee_href}"
    )

    with patch("src.tools.work_packages.get_client", return_value=client):
        text = await unassign_work_package(fresh_wp)
    assert "unassigned successfully" in text, text
    unassigned = await client.get_work_package(fresh_wp)
    assert unassigned["_links"]["assignee"]["href"] is None


async def _update_and_read_back(
    client: OpenProjectClient, wp_id: int, **fields: object
) -> dict:
    with patch("src.tools.work_packages.get_client", return_value=client):
        text = await update_work_package(
            UpdateWorkPackageInput(work_package_id=wp_id, **fields)
        )
    assert "updated successfully" in text, text
    assert "None" not in text, text
    return await client.get_work_package(wp_id)


async def test_null_clears_version(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    version = await client.create_version(
        project_id, {"name": f"integration-test-clear-{time.time_ns()}"}
    )
    try:
        wp = await client.create_work_package(
            {
                "project": project_id,
                "subject": "integration-test-clear-version",
                "type": wp_type_id,
            }
        )
        try:
            wp_set = await _update_and_read_back(
                client, wp["id"], version_id=version["id"]
            )
            assert wp_set["_links"]["version"]["href"].endswith(f"/{version['id']}")

            cleared = await _update_and_read_back(client, wp["id"], version_id=None)
            assert cleared["_links"]["version"]["href"] is None
        finally:
            await client.delete_work_package(wp["id"])
    finally:
        await client.delete_version(version["id"])


async def test_null_clears_one_date_and_keeps_the_other(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    wp = await _update_and_read_back(
        client, fresh_wp, start_date="2026-03-02", due_date="2026-03-06"
    )
    assert (wp["startDate"], wp["dueDate"]) == ("2026-03-02", "2026-03-06")

    wp = await _update_and_read_back(client, fresh_wp, start_date=None)
    assert (wp["startDate"], wp["dueDate"]) == (None, "2026-03-06")

    wp = await _update_and_read_back(client, fresh_wp, due_date=None)
    assert (wp["startDate"], wp["dueDate"]) == (None, None)


async def test_null_for_derived_parent_dates_is_reported_and_other_changes_are_saved(
    client: OpenProjectClient, project_id: int, wp_type_id: int, fresh_wp: int
) -> None:
    child = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-derived-dates-child",
            "type": wp_type_id,
            "startDate": "2026-03-02",
            "dueDate": "2026-03-06",
        }
    )
    try:
        await client.update_work_package(child["id"], {"parent_id": fresh_wp})
        parent = await client.get_work_package(fresh_wp)
        assert parent["scheduleManually"] is False
        assert (parent["startDate"], parent["dueDate"]) == ("2026-03-02", "2026-03-06")

        with (
            patch("src.tools.work_packages.get_client", return_value=client),
            pytest.raises(ToolError) as caught,
        ):
            await update_work_package(
                UpdateWorkPackageInput(
                    work_package_id=fresh_wp,
                    start_date=None,
                    due_date=None,
                    description="saved",
                )
            )
        text = str(caught.value)
        assert f"#{fresh_wp}" in text
        assert "startDate: asked for nothing, stored '2026-03-02'" in text
        assert "dueDate: asked for nothing, stored '2026-03-06'" in text

        parent = await client.get_work_package(fresh_wp)
        assert parent["description"]["raw"] == "saved"
    finally:
        await client.delete_work_package(child["id"])


async def test_null_clears_description_and_assignee(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    assignees = extract_elements(await client.get_available_assignees(fresh_wp))
    if not assignees:
        pytest.skip("No assignable users for this work package")

    wp = await _update_and_read_back(
        client, fresh_wp, description="to clear", assignee_id=assignees[0]["id"]
    )
    assert wp["description"]["raw"] == "to clear"
    assert wp["_links"]["assignee"]["href"]

    wp = await _update_and_read_back(
        client, fresh_wp, description=None, assignee_id=None
    )
    assert not wp["description"]["raw"]
    assert wp["_links"]["assignee"]["href"] is None


async def test_null_clears_percentage_done(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    current = await client.get_work_package(fresh_wp)
    form = await client._request(
        "POST",
        f"/work_packages/{fresh_wp}/form",
        {"lockVersion": current["lockVersion"]},
    )
    if not form["_embedded"]["schema"]["percentageDone"]["writable"]:
        pytest.skip("Progress is derived from the status on this instance")

    wp = await _update_and_read_back(client, fresh_wp, percentage_done=40)
    assert wp["percentageDone"] == 40

    wp = await _update_and_read_back(client, fresh_wp, percentage_done=None)
    assert wp["percentageDone"] is None


async def test_list_overdue(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_work_packages(
        project_id=project_id,
        filters=json.dumps([{"dueDate": {"operator": "<t-", "values": ["0"]}}]),
    )
    assert isinstance(extract_elements(result), list)


async def test_list_due_soon(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_work_packages(
        project_id=project_id,
        filters=json.dumps([{"dueDate": {"operator": "w", "values": []}}]),
    )
    assert isinstance(extract_elements(result), list)


async def test_list_unassigned(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_work_packages(
        project_id=project_id,
        filters=json.dumps([{"assignee": {"operator": "!*", "values": []}}]),
    )
    assert isinstance(extract_elements(result), list)


async def test_list_recently_created(
    client: OpenProjectClient, project_id: int
) -> None:
    result = await client.get_work_packages(
        project_id=project_id,
        filters=json.dumps([{"createdAt": {"operator": "w", "values": []}}]),
    )
    assert isinstance(extract_elements(result), list)


async def test_list_high_priority(client: OpenProjectClient, project_id: int) -> None:
    # Discover the "High" or equivalent priority ID dynamically
    priorities_result = await client.get_priorities()
    priorities = extract_elements(priorities_result)
    high = next((p for p in priorities if "high" in p.get("name", "").lower()), None)
    if not high:
        pytest.skip("No 'high' priority configured on this instance")
    result = await client.get_work_packages(
        project_id=project_id,
        filters=json.dumps(
            [{"priority": {"operator": "=", "values": [str(high["id"])]}}]
        ),
    )
    assert isinstance(extract_elements(result), list)


async def test_list_nearly_complete(client: OpenProjectClient, project_id: int) -> None:
    result = await client.get_work_packages(
        project_id=project_id,
        filters=json.dumps([{"percentageDone": {"operator": ">=", "values": ["80"]}}]),
    )
    assert isinstance(extract_elements(result), list)


async def test_custom_fields(
    client: OpenProjectClient, fresh_wp: int, seed_wp_id: int | None
) -> None:
    """Write + read each supported custom field type.

    Uses fresh_wp (newly created each run). Custom fields must be enabled
    on the project — see scripts/setup_test_project.py click-ops checklist.
    If custom fields are not enabled, assertions will fail with 'field not present';
    the test will still indicate which fields are missing.
    """
    import datetime

    today = datetime.date.today().isoformat()

    # Use fresh_wp as the target; seed_wp_id is available if tests need a
    # persistent WP to check between runs.
    target_wp = fresh_wp

    cases: list[tuple[str, object, object]] = [
        ("customField2", "cf2-test-string", "cf2-test-string"),
        (
            "customField3",
            {"format": "markdown", "raw": "cf3 text"},
            None,
        ),  # checked below
        ("customField4", True, True),
        ("customField5", today, today),
        ("customField6", 3.14, 3.14),
        ("customField8", 42, 42),
        ("customField9", "https://example.com", "https://example.com"),
        ("customField11", "cf11-test", "cf11-test"),
        ("customField15", {"format": "markdown", "raw": "cf15 text"}, None),
    ]

    for cf_key, write_val, expected in cases:
        await client.update_work_package(
            target_wp, {"custom_fields": {cf_key: write_val}}
        )
        result = await client.get_work_package(target_wp)
        actual = result.get(cf_key)
        if expected is None:
            # Formattable: check raw text is present
            raw = actual.get("raw", "") if isinstance(actual, dict) else str(actual)
            assert "text" in raw, f"{cf_key}: expected text in raw, got {actual!r}"
        else:
            assert actual == expected, (
                f"{cf_key}: expected {expected!r}, got {actual!r}"
            )


async def test_long_text_custom_field_bare_string(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    """A bare string written to a Formattable (long-text) custom field must be
    auto-wrapped from the form schema — on both create and update.

    Regression: previously a bare string on create was forwarded as-is (no
    existing value to infer the type from), and OpenProject silently dropped
    the write. The fix detects the field type from the form schema.
    """
    # CREATE: bare string into an empty long-text field (customField3).
    created = await client.create_work_package(
        {
            "project": project_id,
            "subject": "longtext-bare-string-create",
            "type": wp_type_id,
            "custom_fields": {"customField3": "created via bare string"},
        }
    )
    wp_id = created["id"]
    try:
        cf = created.get("customField3")
        assert isinstance(cf, dict), f"expected wrapped dict, got {cf!r}"
        assert cf.get("raw") == "created via bare string", cf

        # UPDATE: bare string overwriting the existing long-text value.
        await client.update_work_package(
            wp_id, {"custom_fields": {"customField3": "updated via bare string"}}
        )
        refreshed = await client.get_work_package(wp_id)
        cf = refreshed.get("customField3")
        assert isinstance(cf, dict), f"expected wrapped dict, got {cf!r}"
        assert cf.get("raw") == "updated via bare string", cf
    finally:
        await client.delete_work_package(wp_id)

    # UPDATE an initially-EMPTY long-text field: the schema must be fetched from
    # the optimistic-locked /form endpoint (which 409s without lockVersion), so
    # this exercises that the lockVersion is threaded through correctly.
    blank = await client.create_work_package(
        {
            "project": project_id,
            "subject": "longtext-bare-string-update-empty",
            "type": wp_type_id,
        }
    )
    blank_id = blank["id"]
    try:
        await client.update_work_package(
            blank_id,
            {"custom_fields": {"customField3": "set on empty field via bare string"}},
        )
        refreshed = await client.get_work_package(blank_id)
        cf = refreshed.get("customField3")
        assert isinstance(cf, dict), f"expected wrapped dict, got {cf!r}"
        assert cf.get("raw") == "set on empty field via bare string", cf
    finally:
        await client.delete_work_package(blank_id)


async def test_a_shortened_comment_is_readable_by_its_id(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    from src.tools.watchers import get_activity
    from src.tools.work_packages import get_work_package

    older = "[AI:STATE] older " + "a" * 300 + " [AI:HUMAN] end"
    decision = "[AI:DECISION] use A " + "d" * 300
    newest = "b" * 8000
    comment = await client.add_work_package_comment(fresh_wp, older)
    await client.add_work_package_comment(fresh_wp, decision)
    await client.add_work_package_comment(fresh_wp, newest)

    detail = await get_work_package(fresh_wp)
    line = next(x for x in detail.splitlines() if x.startswith(f"- #{comment['id']} "))
    assert line.endswith("also contains [AI:HUMAN]")
    assert f"> {decision}\n" in detail
    assert older not in detail
    assert newest in detail
    assert older in await get_activity(comment["id"])
    assert older in await get_work_package(fresh_wp, all_comments=True)


async def test_read_tools_name_authors_and_unset_fields(
    client: OpenProjectClient, fresh_wp: int, project_id: int, current_user_id: int
) -> None:
    from src.tools.watchers import get_activity
    from src.tools.work_packages import (
        get_work_package,
        list_work_package_activities,
        list_work_packages,
    )

    name = (await client.get_user(current_user_id))["name"]
    comment = await client.add_work_package_comment(fresh_wp, "integration comment")

    detail = await get_work_package(fresh_wp)
    assert f"**{name}** (" in detail
    assert "'format'" not in detail
    assert f"By: {name}" in await list_work_package_activities(fresh_wp)
    assert f"**Author**: {name}" in await get_activity(comment["id"])

    heading = f" #{fresh_wp}: "
    page = await find_page(list_work_packages, heading, project_id=project_id)
    entry = page.split(heading, 1)[1].split("###", 1)[0]
    assert "Assignee: Unassigned" in entry


async def _subject_exists(client: OpenProjectClient, subject: str) -> bool:
    filters = json.dumps([{"subjectOrId": {"operator": "**", "values": [subject]}}])
    return bool(extract_elements(await client.get_work_packages(filters=filters)))


async def test_create_returns_each_custom_field_that_was_set(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    created = await client.create_work_package(
        {
            "project": project_id,
            "subject": "custom-field-create-round-trip",
            "type": wp_type_id,
            "custom_fields": {
                "customField2": "text",
                "customField4": False,
                "customField6": None,
                "customField8": 0,
            },
        }
    )
    try:
        fetched = await client.get_work_package(created["id"])
        assert fetched["customField2"] == "text"
        assert fetched["customField4"] is False
        assert fetched["customField6"] is None
        assert fetched["customField8"] == 0
    finally:
        await client.delete_work_package(created["id"])


@pytest.mark.parametrize(
    ("field", "reason"),
    [("customField999999", "does not exist"), ("customField10", "link-type")],
)
async def test_refused_custom_field_creates_no_work_package(
    client: OpenProjectClient,
    project_id: int,
    wp_type_id: int,
    field: str,
    reason: str,
) -> None:
    subject = f"refused-{uuid.uuid4().hex}"
    data = {"project": project_id, "subject": subject, "type": wp_type_id}
    with pytest.raises(ValueError, match=reason) as exc:
        await client.create_work_package({**data, "custom_fields": {field: "x"}})
    assert "customField2 (" in str(exc.value)
    assert not await _subject_exists(client, subject)

    control = await client.create_work_package(data)
    try:
        assert await _subject_exists(client, subject)
    finally:
        await client.delete_work_package(control["id"])


async def test_refused_custom_field_leaves_the_work_package_unchanged(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    before = await client.get_work_package(fresh_wp)
    with pytest.raises(ValueError, match="does not exist"):
        await client.update_work_package(
            fresh_wp,
            {"subject": "changed", "custom_fields": {"customField999999": "x"}},
        )
    after = await client.get_work_package(fresh_wp)
    assert after["subject"] == before["subject"]
    assert after["lockVersion"] == before["lockVersion"]


async def test_update_checks_custom_fields_against_the_target_type(
    client: OpenProjectClient, project_id: int, fresh_wp: int
) -> None:
    current = await client.get_work_package(fresh_wp)
    types = extract_elements(await client.get_types(project_id))
    own_fields = {k for k in current if k.startswith("customField")}
    for candidate in types:
        form = await client._request(
            "POST",
            f"/work_packages/{fresh_wp}/form",
            {
                "lockVersion": current["lockVersion"],
                "_links": {"type": {"href": f"/api/v3/types/{candidate['id']}"}},
            },
        )
        missing = sorted(own_fields - set(form["_embedded"]["schema"]))
        if missing:
            break
    else:
        pytest.skip("All types have the same custom fields")

    with pytest.raises(ValueError, match="does not exist"):
        await client.update_work_package(
            fresh_wp,
            {"type_id": candidate["id"], "custom_fields": {missing[0]: "x"}},
        )
    after = await client.get_work_package(fresh_wp)
    assert after["lockVersion"] == current["lockVersion"]


async def test_create_honours_the_status(
    client: OpenProjectClient, project_id: int, wp_type_id: int, fresh_wp: int
) -> None:
    default = await client.get_work_package(fresh_wp)
    default_href = default["_links"]["status"]["href"]
    status_id = next(
        (
            s["id"]
            for s in await client.get_allowed_status_transitions(fresh_wp)
            if not default_href.endswith(f"/{s['id']}")
        ),
        None,
    )
    if status_id is None:
        pytest.skip("The workflow allows no other status")
    created = await client.create_work_package(
        {
            "project": project_id,
            "subject": "status-on-create",
            "type": wp_type_id,
            "status_id": status_id,
        }
    )
    try:
        fetched = await client.get_work_package(created["id"])
        assert fetched["_links"]["status"]["href"] == f"/api/v3/statuses/{status_id}"
    finally:
        await client.delete_work_package(created["id"])


@pytest.mark.parametrize("field", ["type", "status_id", "priority_id"])
async def test_create_refuses_an_unknown_link_and_creates_nothing(
    client: OpenProjectClient, project_id: int, wp_type_id: int, field: str
) -> None:
    subject = f"refused-{uuid.uuid4().hex}"
    data = {"project": project_id, "subject": subject, "type": wp_type_id}
    with pytest.raises(ValueError, match=r"Nothing was written.*Allowed: "):
        await client.create_work_package({**data, field: 99999})
    assert not await _subject_exists(client, subject)


async def test_create_refuses_a_status_that_the_workflow_does_not_allow(
    client: OpenProjectClient, project_id: int, wp_type_id: int, fresh_wp: int
) -> None:
    allowed = {s["id"] for s in await client.get_allowed_status_transitions(fresh_wp)}
    others = [
        s["id"]
        for s in extract_elements(await client.get_statuses())
        if s["id"] not in allowed
    ]
    if not others:
        pytest.skip("The workflow allows every status")
    subject = f"refused-{uuid.uuid4().hex}"
    with pytest.raises(ValueError, match=r"status id .* is not allowed"):
        await client.create_work_package(
            {
                "project": project_id,
                "subject": subject,
                "type": wp_type_id,
                "status_id": others[0],
            }
        )
    assert not await _subject_exists(client, subject)


async def test_create_refuses_two_dates_for_a_milestone(
    client: OpenProjectClient, project_id: int
) -> None:
    types = extract_elements(await client.get_types(project_id))
    milestone = next((t["id"] for t in types if t["isMilestone"]), None)
    if milestone is None:
        pytest.skip("No milestone type in the test project")
    subject = f"milestone-{uuid.uuid4().hex}"
    data = {
        "project": project_id,
        "subject": subject,
        "type": milestone,
        "startDate": "2027-02-01",
    }
    with pytest.raises(ValueError, match="milestone has one date"):
        await client.create_work_package({**data, "dueDate": "2027-02-03"})
    assert not await _subject_exists(client, subject)

    created = await client.create_work_package({**data, "dueDate": "2027-02-01"})
    try:
        assert created["date"] == "2027-02-01"
    finally:
        await client.delete_work_package(created["id"])


async def test_dates_of_an_automatically_scheduled_parent_are_reported(
    client: OpenProjectClient, project_id: int, wp_type_id: int, fresh_wp: int
) -> None:
    child = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-scheduled-child",
            "type": wp_type_id,
            "startDate": "2027-03-01",
            "dueDate": "2027-03-05",
        }
    )
    try:
        await client.update_work_package(child["id"], {"parent_id": fresh_wp})
        parent = await client.get_work_package(fresh_wp)
        assert parent["scheduleManually"] is False

        with pytest.raises(ValueNotStoredError) as exc:
            await client.update_work_package(
                fresh_wp, {"startDate": "2027-04-01", "dueDate": "2027-04-02"}
            )
        assert f"#{fresh_wp} was updated" in str(exc.value)
        assert "asked for '2027-04-01', stored '2027-03-01'" in str(exc.value)
        assert "asked for '2027-04-02', stored '2027-03-05'" in str(exc.value)
    finally:
        await client.delete_work_package(child["id"])


async def test_start_date_of_an_automatically_scheduled_successor_is_reported(
    client: OpenProjectClient, project_id: int, wp_type_id: int, fresh_wp: int
) -> None:
    predecessor = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-predecessor",
            "type": wp_type_id,
            "startDate": "2027-03-01",
            "dueDate": "2027-03-05",
        }
    )
    try:
        await client.create_work_package_relation(
            {"from_id": fresh_wp, "to_id": predecessor["id"], "type": "follows"}
        )
        successor = await client.get_work_package(fresh_wp)
        assert successor["scheduleManually"] is False

        with pytest.raises(ValueNotStoredError) as exc:
            await client.update_work_package(
                fresh_wp, {"startDate": "2027-04-01", "dueDate": "2027-04-09"}
            )
        assert "startDate: asked for '2027-04-01'" in str(exc.value)
        assert successor["startDate"] in str(exc.value)
        assert "dueDate:" not in str(exc.value)
    finally:
        await client.delete_work_package(predecessor["id"])


async def test_values_that_openproject_reformats_raise_no_alarm(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    await client.update_work_package(
        fresh_wp,
        {
            "subject": "  two  words ",
            "description": "a\r\nb ",
            "percentage_done": 40,
            "custom_fields": {
                "customField2": 5,
                "customField3": "a\r\nb ",
                "customField4": True,
                "customField5": "20270201",
                "customField6": "2.50",
                "customField8": "42",
                "customField9": "HTTPS://Example.com/A",
                "customField11": 1e-05,
            },
        },
    )


async def test_long_text_field_without_raw_is_refused_and_keeps_its_text(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    await client.update_work_package(
        fresh_wp, {"custom_fields": {"customField3": "keep"}}
    )
    with pytest.raises(ValueError, match="Nothing was written"):
        await client.update_work_package(
            fresh_wp, {"custom_fields": {"customField3": {"foo": "x"}}}
        )
    wp = await client.get_work_package(fresh_wp)
    assert wp["customField3"]["raw"] == "keep"


@pytest.mark.parametrize("value", ["no", 1])
async def test_boolean_field_refuses_a_value_that_is_not_a_boolean(
    client: OpenProjectClient, fresh_wp: int, value: object
) -> None:
    with pytest.raises(ValueError, match=r"Nothing was written.*is a boolean"):
        await client.update_work_package(
            fresh_wp, {"custom_fields": {"customField4": value}}
        )


RAW_TEXTS = {
    "crlf": "a\r\nb\r\n\r\nc",
    "trailing spaces": "a  \nb \n",
    "blank edge lines": "\n\n a\nb \n\n",
    "inner whitespace": "a    b\n\n\n\nc\td",
    "macro": '{{child_pages}} <macro class="toc"></macro>',
    "mention": '<mention class="mention" data-id="99999" data-type="user">@X</mention>',
    "html": "<script>alert(1)</script><b>b</b> &amp; & <",
    "emoji": "\U0001f600 \u2764\ufe0f e\u0301",
    "long": "lorem ipsum " * 9000,
}


@pytest.mark.parametrize("text", RAW_TEXTS.values(), ids=RAW_TEXTS.keys())
async def test_text_is_stored_unchanged(
    client: OpenProjectClient, fresh_wp: int, text: str
) -> None:
    fields = {"customField2": text, "customField3": text}
    await client.update_work_package(
        fresh_wp,
        {"subject": text[:255], "description": text, "custom_fields": fields},
    )
    wp = await client.get_work_package(fresh_wp)
    assert wp["subject"] == text[:255]
    assert wp["description"]["raw"] == text
    assert wp["customField2"] == text
    assert wp["customField3"]["raw"] == text

    comment = await client.add_work_package_comment(fresh_wp, text)
    assert comment["comment"]["raw"] == text
    edited = await client.update_activity(comment["id"], f"{text}!")
    assert edited["comment"]["raw"] == f"{text}!"


@pytest.mark.parametrize(
    ("field", "field_type", "value", "similar"),
    [
        ("customField2", "String", "one\ntwo", "one two"),
        ("customField3", "Formattable", "one  two", "one two"),
        ("customField8", "Integer", 9007199254740993, 9007199254740992),
        ("customField6", "Float", 0.30000000000000004, 0.3),
        ("customField9", "Link", "https://example.com/A", "https://example.com/a"),
    ],
)
async def test_similar_value_in_the_server_response_is_reported(
    client: OpenProjectClient,
    fresh_wp: int,
    field: str,
    field_type: str,
    value: object,
    similar: object,
) -> None:
    await client.update_work_package(fresh_wp, {"custom_fields": {field: value}})
    response = await client.update_work_package(
        fresh_wp, {"custom_fields": {field: similar}}
    )
    schema = {field: {"type": field_type}}
    _verify_stored(response, {field: similar}, "Work package", "updated", schema)
    with pytest.raises(ValueNotStoredError, match=field):
        _verify_stored(response, {field: value}, "Work package", "updated", schema)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("customField6", "3.14159265358979323846"),
        ("customField6", 12345678901234567890),
        ("customField6", "1e3"),
        ("customField8", "042"),
        ("customField8", "+42"),
        ("customField9", "HTTPS://User@Example.com:443/Ab?Q=X#Fr"),
        ("customField9", "example.com/?u=http://B"),
        ("customField9", "mailto:A@b.c"),
    ],
)
async def test_other_notation_of_the_same_value_raises_no_alarm(
    client: OpenProjectClient, fresh_wp: int, field: str, value: object
) -> None:
    await client.update_work_package(fresh_wp, {"custom_fields": {field: value}})


@pytest_asyncio.fixture
async def create_with(client: OpenProjectClient, project_id: int, wp_type_id: int):
    """Run create_work_package with extra fields; delete each new work package."""
    made: list[int] = []

    async def create(*, fails: bool = False, **fields) -> tuple[int, str]:
        error = None
        try:
            with patch("src.tools.work_packages.get_client", return_value=client):
                text = await create_work_package(
                    CreateWorkPackageInput(
                        project_id=project_id,
                        subject="integration-test-combined",
                        type_id=wp_type_id,
                        **fields,
                    )
                )
        except ToolError as e:
            error, text = e, str(e)
        found = re.search(r"Work package #(\d+) (?:was )?created", text)
        wp_id = int(found[1]) if found else 0
        if wp_id:
            made.append(wp_id)
        if error and not fails:
            raise error
        assert fails is bool(error), text
        return wp_id, text

    yield create
    for wp_id in reversed(made):
        await client.delete_work_package(wp_id)


async def _stored_relations(client: OpenProjectClient, wp_id: int) -> set:
    filters = json.dumps([{"involved": {"operator": "=", "values": [str(wp_id)]}}])

    def end(relation: dict, name: str) -> int:
        return int(relation["_links"][name]["href"].rsplit("/", 1)[1])

    return {
        (end(r, "from"), r["type"], end(r, "to"))
        for r in extract_elements(await client.list_work_package_relations(filters))
    }


async def test_create_stores_the_parent_and_each_relation_direction(
    client: OpenProjectClient, create_with
) -> None:
    words = (
        "relates to",
        "blocks",
        "blocked by",
        "precedes",
        "follows",
        "duplicates",
        "duplicated by",
        "includes",
        "part of",
        "requires",
    )
    parent_id, _ = await create_with()
    others = {word: (await create_with())[0] for word in words}
    wp_id, text = await create_with(
        parent_id=parent_id,
        relations=[{"type": w, "to_id": i} for w, i in others.items()],
    )

    assert f"**Parent**: #{parent_id}" in text
    stored = await client.get_work_package(wp_id)
    assert stored["_links"]["parent"]["href"].endswith(f"/{parent_id}")
    assert await _stored_relations(client, wp_id) == {
        (wp_id, "relates", others["relates to"]),
        (wp_id, "blocks", others["blocks"]),
        (others["blocked by"], "blocks", wp_id),
        (others["precedes"], "follows", wp_id),
        (wp_id, "follows", others["follows"]),
        (wp_id, "duplicates", others["duplicates"]),
        (others["duplicated by"], "duplicates", wp_id),
        (wp_id, "includes", others["includes"]),
        (others["part of"], "includes", wp_id),
        (wp_id, "requires", others["requires"]),
    }


async def test_create_keeps_the_work_package_when_a_relation_is_refused(
    client: OpenProjectClient, create_with
) -> None:
    grandparent_id, _ = await create_with()
    parent_id, _ = await create_with(parent_id=grandparent_id)
    other_id, _ = await create_with()
    wp_id, text = await create_with(
        fails=True,
        parent_id=parent_id,
        relations=[
            {"type": "follows", "to_id": grandparent_id},
            {"type": "blocked by", "to_id": other_id},
        ],
    )
    assert f"Work package #{wp_id} was created. Do not repeat" in text
    assert f"Failed to create relation '#{wp_id} follows #{grandparent_id}'" in text
    assert await _stored_relations(client, wp_id) == {(other_id, "blocks", wp_id)}


async def test_create_shows_the_dates_that_a_relation_moved(
    client: OpenProjectClient, create_with
) -> None:
    dates = {"start_date": "2027-02-01", "due_date": "2027-02-03"}
    other_id, _ = await create_with(start_date="2027-03-01", due_date="2027-03-10")
    wp_id, text = await create_with(
        **dates, relations=[{"type": "follows", "to_id": other_id, "lag": 2}]
    )
    stored = await client.get_work_package(wp_id)
    assert stored["startDate"] > "2027-03-10"
    assert f"**Start Date**: {stored['startDate']}\n" in text
    assert f"**Due Date**: {stored['dueDate']}\n" in text
    assert "2027-02-01 to 2027-02-03 became" in text

    _, text = await create_with(
        **dates, relations=[{"type": "precedes", "to_id": other_id}]
    )
    assert f"it can move the dates of #{other_id}" in text


async def test_create_names_only_the_unknown_relation_target(create_with) -> None:
    other_id, _ = await create_with()
    wp_id, text = await create_with(
        fails=True,
        relations=[
            {"type": "blocks", "to_id": other_id},
            {"type": "blocks", "to_id": 999999999},
        ],
    )
    assert wp_id == 0
    assert "#999999999" in text
    assert f"#{other_id}" not in text


@pytest.mark.parametrize(
    "fields",
    [
        {"parent_id": 999999999},
        {"relations": [{"type": "relates to", "to_id": 999999999}]},
    ],
)
async def test_create_with_an_unknown_link_creates_nothing(create_with, fields) -> None:
    wp_id, text = await create_with(fails=True, **fields)
    assert wp_id == 0
    assert "Failed to create work package" in text


async def test_update_stores_the_change_and_the_comment(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    comment = "## Done\n\n- first\n- second"
    with patch("src.tools.work_packages.get_client", return_value=client):
        text = await update_work_package(
            UpdateWorkPackageInput(
                work_package_id=fresh_wp, subject="changed", comment=comment
            )
        )
    assert "**Comment**: added (activity #" in text
    assert (await client.get_work_package(fresh_wp))["subject"] == "changed"
    activities = await client.get_work_package_activities(fresh_wp)
    comments = [a.get("comment", {}).get("raw") for a in extract_elements(activities)]
    assert comment in comments


async def test_refused_update_posts_no_comment(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    with (
        patch("src.tools.work_packages.get_client", return_value=client),
        pytest.raises(ToolError, match="The comment was not added"),
    ):
        await update_work_package(
            UpdateWorkPackageInput(
                work_package_id=fresh_wp, status_id=999999, comment="Done"
            )
        )
    activities = await client.get_work_package_activities(fresh_wp)
    comments = [a.get("comment", {}).get("raw") for a in extract_elements(activities)]
    assert "Done" not in comments


async def _closed_status_id(client: OpenProjectClient, wp_id: int) -> int:
    closed = {
        s["id"] for s in extract_elements(await client.get_statuses()) if s["isClosed"]
    }
    allowed = await client.get_allowed_status_transitions(wp_id)
    reachable = [s["id"] for s in allowed if s["id"] in closed]
    if not reachable:
        pytest.skip("The workflow has no direct transition to a closed status")
    return int(reachable[0])


async def test_close_with_default_precheck(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    closed_id = await _closed_status_id(client, fresh_wp)
    updated = await client.update_work_package(fresh_wp, {"status_id": closed_id})
    assert updated["_links"]["status"]["href"].endswith(f"/{closed_id}")


async def test_close_while_blocked_names_the_blocker(
    client: OpenProjectClient, project_id: int, wp_type_id: int, fresh_wp: int
) -> None:
    closed_id = await _closed_status_id(client, fresh_wp)
    blocker = await client.create_work_package(
        {
            "project": project_id,
            "subject": "integration-test-blocker",
            "type": wp_type_id,
        }
    )
    try:
        await client.create_work_package_relation(
            {"from_id": blocker["id"], "to_id": fresh_wp, "type": "blocks"}
        )
        with pytest.raises(Exception, match=f"blocked by .*#{blocker['id']}"):
            await client.update_work_package(fresh_wp, {"status_id": closed_id})

        await client.update_work_package(blocker["id"], {"status_id": closed_id})
        updated = await client.update_work_package(fresh_wp, {"status_id": closed_id})
        assert updated["_links"]["status"]["href"].endswith(f"/{closed_id}")
    finally:
        await client.delete_work_package(blocker["id"])


async def test_list_details_show_blocker_comment_and_older_decision(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    created: list[int] = []
    try:
        for subject in ("details-epic", "details-blocker", "details-child"):
            wp = await client.create_work_package(
                {"project": project_id, "subject": subject, "type": wp_type_id}
            )
            created.append(wp["id"])
        epic, blocker, child = created
        await client.update_work_package(child, {"parent_id": epic})
        await client.create_work_package_relation(
            {"from_id": blocker, "to_id": child, "type": "blocks"}
        )
        decision = await client.add_work_package_comment(child, "[DECISION] use A")
        newest = await client.add_work_package_comment(child, "x" * 2000 + "END")

        with patch("src.tools.hierarchy.get_client", return_value=client):
            text = await list_work_package_children(epic, details=True)
    finally:
        for wp_id in reversed(created):
            await client.delete_work_package(wp_id)

    assert f"  Parent: #{epic}: details-epic\n" in text
    assert f"  Open blockers: #{blocker}: details-blocker\n" in text
    assert f"  Newest of 2 comments (activity #{newest['id']}, " in text
    assert f"get_activity(activity_id={newest['id']})" in text
    assert f"Older decisions, read with get_activity: #{decision['id']}\n" in text
