"""Unit tests for HAL link targets and user name resolution."""

from unittest.mock import AsyncMock

from live_shapes import activity, work_package

from src.utils.hal import activity_author, link_target, resolve_user_names


def test_link_target_reads_id_and_title_from_the_link():
    wp = work_package(7, "Subject")
    assert link_target(wp, "project") == ("12", "Test project")


def test_link_target_falls_back_to_the_embedded_resource():
    resource = {"_embedded": {"to": {"id": 9, "subject": "Embedded"}}}
    assert link_target(resource, "to").label == "#9: Embedded"


def test_link_target_is_empty_for_a_null_link():
    assert link_target(work_package(7, "Subject"), "assignee") == (None, None)


async def test_each_unknown_user_is_fetched_once():
    client = AsyncMock()
    client.get_user.side_effect = lambda user_id: {"name": f"Name {user_id}"}
    activities = [activity(1, 8), activity(2, 9), activity(3, 8)]

    names = await resolve_user_names(client, activities)

    assert names == {"8": "Name 8", "9": "Name 9"}
    assert sorted(c.args[0] for c in client.get_user.await_args_list) == [8, 9]


async def test_names_on_the_work_package_need_no_fetch():
    client = AsyncMock()
    names = await resolve_user_names(
        client, [activity(1, 5)], known_from=work_package(7, "Subject")
    )
    assert names["5"] == "Ada Author"
    client.get_user.assert_not_awaited()


async def test_a_failed_lookup_shows_the_user_id_and_keeps_the_others():
    client = AsyncMock()

    async def get_user(user_id):
        if user_id == 8:
            raise Exception("404")
        return {"name": "Grace"}

    client.get_user.side_effect = get_user
    activities = [activity(1, 8), activity(2, 9)]
    names = await resolve_user_names(client, activities)
    assert [activity_author(a, names) for a in activities] == ["User #8", "Grace"]
