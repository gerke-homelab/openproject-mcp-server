"""Integration tests: lists that read only the fields that they print."""

import json

import pytest

from src.client import OpenProjectClient
from src.utils.formatting import format_work_package_list

pytestmark = pytest.mark.integration


async def test_limited_rows_print_the_same_list_as_full_rows(
    client: OpenProjectClient, project_id: int, wp_type_id: int
) -> None:
    priorities = (await client.get_priorities())["_embedded"]["elements"]
    created = []
    try:
        for priority in (priorities[0], priorities[-1], priorities[0]):
            wp = await client.create_work_package(
                {
                    "project": project_id,
                    "subject": f"integration-test-list <b> & é {priority['name']}",
                    "type": wp_type_id,
                    "priority_id": priority["id"],
                    "due_date": "2027-03-01",
                }
            )
            created.append(wp["id"])
        filters = json.dumps(
            [
                {"id": {"operator": "=", "values": [str(i) for i in created]}},
                {"status": {"operator": "*", "values": []}},
            ]
        )

        limited, full = [
            (
                await client.get_work_packages(
                    filters=filters,
                    page_size=100,
                    sort_by=json.dumps([["createdAt", "desc"]]),
                    list_fields_only=list_fields_only,
                )
            )["_embedded"]["elements"]
            for list_fields_only in (True, False)
        ]

        assert [wp["id"] for wp in limited] == created[::-1]
        assert all("description" not in wp for wp in limited)
        assert all("description" in wp for wp in full)
        assert format_work_package_list(
            limited, frozenset()
        ) == format_work_package_list(full, frozenset())
    finally:
        for wp_id in created:
            await client.delete_work_package(wp_id)
