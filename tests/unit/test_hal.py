"""Unit tests for HAL link targets and user name resolution."""

import asyncio
from unittest.mock import AsyncMock

from live_shapes import activity, collection, work_package

from src.utils.hal import activity_author, link_target, resolve_user_names


def test_link_target_reads_id_and_title_from_the_link():
    wp = work_package(7, "Subject")
    assert link_target(wp, "project") == ("12", "Test project")


def test_link_target_falls_back_to_the_embedded_resource():
    resource = {"_embedded": {"to": {"id": 9, "subject": "Embedded"}}}
    assert link_target(resource, "to").label == "#9: Embedded"


def test_link_target_is_empty_for_a_null_link():
    assert link_target(work_package(7, "Subject"), "assignee") == (None, None)


async def test_unknown_users_are_looked_up_in_one_request():
    client = AsyncMock()
    client.get_principals_by_id.return_value = collection(
        {"id": 8, "name": "Grace"}, {"id": 9, "name": "Linus"}
    )
    activities = [activity(1, 8), activity(2, 9), activity(3, 8)]

    names = await resolve_user_names(client, activities)

    assert names == {"8": "Grace", "9": "Linus"}
    client.get_principals_by_id.assert_awaited_once_with(["8", "9"])
    client.get_user.assert_not_awaited()


async def test_names_on_the_work_package_need_no_request():
    client = AsyncMock()
    names = await resolve_user_names(
        client, [activity(1, 5)], known_from=work_package(7, "Subject")
    )
    assert names["5"] == "Ada Author"
    assert client.mock_calls == []


async def test_a_user_that_the_lookup_leaves_out_is_fetched():
    client = AsyncMock()
    client.get_principals_by_id.return_value = collection({"id": 8, "name": "Grace"})
    client.get_user.return_value = {"id": 1, "name": "System"}
    names = await resolve_user_names(client, [activity(1, 8), activity(2, 1)])
    assert names == {"8": "Grace", "1": "System"}
    client.get_user.assert_awaited_once_with(1)


async def test_a_failed_lookup_shows_the_user_id_and_keeps_the_others():
    client = AsyncMock()
    client.get_principals_by_id.side_effect = Exception("400")

    async def get_user(user_id):
        if user_id == 8:
            raise Exception("404")
        return {"name": "Grace"}

    client.get_user.side_effect = get_user
    activities = [activity(1, 8), activity(2, 9)]
    names = await resolve_user_names(client, activities)
    assert [activity_author(a, names) for a in activities] == ["User #8", "Grace"]


async def test_single_fetches_run_at_most_five_at_a_time():
    client = AsyncMock()
    client.get_principals_by_id.side_effect = Exception("400")
    running = peak = 0

    async def get_user(user_id):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return {"name": f"Name {user_id}"}

    client.get_user.side_effect = get_user
    names = await resolve_user_names(client, [activity(i, i) for i in range(1, 21)])
    assert len(names) == 20
    assert peak == 5
