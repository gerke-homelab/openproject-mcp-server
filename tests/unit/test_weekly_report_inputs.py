"""Unit tests for what a weekly report reads and which work it covers."""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from live_shapes import link, relation, time_entry, work_package
from tool_failure import failure

from src import server
from src.client import OpenProjectAPIError, OpenProjectClient
from src.tools.weekly_reports import (
    GenerateWeeklyReportInput,
    GetReportDataInput,
    generate_weekly_report,
    get_report_data,
)
from src.utils import dates
from src.utils.hal import link_target

MONDAY, SUNDAY = "2026-01-12", "2026-01-18"
STATUSES = [
    {"id": 1, "name": "New"},
    {"id": 7, "name": "In progress"},
    {"id": 12, "name": "Closed"},
]


def _stamp(moment: datetime) -> str:
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03}Z"


def _wp(wp_id: int, updated: datetime, created: datetime | None = None, status=1):
    name = next(s["name"] for s in STATUSES if s["id"] == status)
    wp = work_package(
        wp_id,
        f"Work {wp_id}",
        createdAt=_stamp(created or datetime(2025, 6, 1, tzinfo=UTC)),
        updatedAt=_stamp(updated),
    )
    wp["_links"]["status"] = link("statuses", status, name)
    return wp


def _began(version: dict, began: datetime) -> dict:
    """Say that a version began before its ``updatedAt``, as after a comment edit."""
    return {**version, "began": _stamp(began)}


class FakeServer:
    """Answers the report requests and applies the filters as OpenProject does."""

    def __init__(self):
        self.work_packages: list[dict] = []
        self.earlier_versions: list[dict] = []
        self.is_enterprise = True
        self.relations: list[dict] = []
        self.time_entries: list[dict] = []
        self.members: list[dict] = []
        self.failures: dict[str, Exception] = {}
        self.requests: list[tuple[str, dict]] = []
        self.timestamps: list[str | None] = []
        self.delays: dict[str, float] = {}
        self.running = 0
        self.most_running = 0

    def _matches(self, wp: dict, filters: dict) -> bool:
        for field, spec in filters.items():
            values = spec["values"]
            if field in ("updatedAt", "createdAt"):
                assert spec["operator"] == "<>d"
                moment = datetime.fromisoformat(wp[field].replace("Z", "+00:00"))
                low, high = (
                    datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None
                    for v in values
                )
                if (low and moment < low) or (high and moment > high):
                    return False
            elif field == "id":
                if str(wp["id"]) not in values:
                    return False
            elif spec["operator"] == "=":
                href = wp["_links"][field]["href"]
                if href.rsplit("/", 1)[1] not in values:
                    return False
            else:
                assert (field, spec["operator"]) == ("status", "*")
        return True

    def _refuse_old_time(self, moment: datetime, timestamp: str) -> None:
        yesterday = (dates.now() - timedelta(days=1)).replace(hour=0, minute=0)
        if self.is_enterprise or moment >= yesterday:
            return
        body = json.dumps(
            {
                "_type": "Error",
                "errorIdentifier": "urn:openproject-org:api:v3:errors:InvalidQuery",
                "message": f"Timestamps contain forbidden values: {timestamp}",
            }
        )
        raise OpenProjectAPIError(f"API Error 400: {body}", body)

    def _versions_at(self, timestamp: str) -> list[dict]:
        moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        self._refuse_old_time(moment, timestamp)
        created = [
            {**w, "updatedAt": w["createdAt"], "began": w["createdAt"]}
            for w in self.work_packages
        ]
        versions = [
            {"began": version["updatedAt"], **version}
            for version in [*created, *self.earlier_versions, *self.work_packages]
        ]
        return list(
            {
                wp["id"]: wp
                for wp in sorted(versions, key=lambda wp: wp["began"])
                if datetime.fromisoformat(wp["began"].replace("Z", "+00:00"))
                <= moment.replace(microsecond=0)
            }.values()
        )

    async def request(self, method, endpoint, data=None):
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await asyncio.sleep(self.delays.get(urlsplit(endpoint).path, 0))
            return self._answer(endpoint)
        finally:
            self.running -= 1

    def _answer(self, endpoint):
        url = urlsplit(endpoint)
        query = parse_qs(url.query)
        filters = {
            field: spec
            for entry in json.loads(query.get("filters", ["[]"])[0])
            for field, spec in entry.items()
        }
        timestamp = query.get("timestamps", [None])[0]
        self.requests.append((url.path, filters))
        self.timestamps.append(timestamp)
        if url.path in self.failures:
            raise self.failures[url.path]
        if url.path == "/projects/4":
            return {"id": 4, "name": "Project"}
        if url.path in ("/projects/4/work_packages", "/work_packages"):
            state = self._versions_at(timestamp) if timestamp else self.work_packages
            elements = [wp for wp in state if self._matches(wp, filters)]
        elif url.path == "/relations":
            involved = set(filters["involved"]["values"])
            elements = [
                rel
                for rel in self.relations
                if involved & {link_target(rel, end).id for end in ("from", "to")}
            ]
        else:
            elements = {
                "/statuses": STATUSES,
                "/memberships": self.members,
                "/time_entries": self.time_entries,
            }[url.path]
        size = int(query.get("pageSize", ["20"])[0])
        start = (int(query.get("offset", ["1"])[0]) - 1) * size
        page = elements[start : start + size]
        return {
            "total": len(elements),
            "count": len(page),
            "pageSize": size,
            "_embedded": {"elements": page},
        }


@pytest.fixture
def op_server(monkeypatch):
    fake = FakeServer()
    client = OpenProjectClient(base_url="https://op.test", api_key="k")
    monkeypatch.setattr(client, "_request", fake.request)
    monkeypatch.setattr(server, "_client", client)
    return fake


@pytest.fixture
def host(monkeypatch):
    """Return a function that sets the timezone and the clock of the host."""
    if not hasattr(time, "tzset"):
        pytest.skip("this host cannot change its timezone")

    def set_host(zone: str, now: datetime = datetime(2026, 1, 21, 12)) -> ZoneInfo:
        monkeypatch.setenv("TZ", zone)
        time.tzset()
        info = ZoneInfo(zone)
        monkeypatch.setattr(dates, "now", lambda: now.replace(tzinfo=info))
        return info

    yield set_host
    monkeypatch.undo()
    time.tzset()


async def _markdown(from_date=MONDAY, to_date=SUNDAY) -> str:
    return await generate_weekly_report(
        GenerateWeeklyReportInput(project_id=4, from_date=from_date, to_date=to_date)
    )


async def _data(from_date=MONDAY, to_date=SUNDAY) -> dict:
    return json.loads(
        await get_report_data(
            GetReportDataInput(project_id=4, from_date=from_date, to_date=to_date)
        )
    )


def _ids(report: dict) -> set[int]:
    groups = report["data"]["work_packages"].values()
    return {wp["id"] for group in groups for wp in group}


@pytest.mark.parametrize("is_enterprise", [True, False])
@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "Asia/Tokyo"])
async def test_report_covers_the_local_week_from_first_to_last_second(
    op_server, host, zone, is_enterprise
):
    op_server.is_enterprise = is_enterprise
    tz = host(zone)
    op_server.work_packages = [
        _wp(1, datetime(2026, 1, 11, 23, 59, 59, tzinfo=tz)),
        _wp(2, datetime(2026, 1, 12, 0, 0, 0, tzinfo=tz)),
        _wp(3, datetime(2026, 1, 18, 12, 0, 0, tzinfo=tz)),
        _wp(4, datetime(2026, 1, 18, 23, 59, 59, 700_000, tzinfo=tz)),
        _wp(5, datetime(2026, 1, 19, 0, 0, 0, tzinfo=tz)),
    ]

    assert _ids(await _data()) == {2, 3, 4}
    markdown = await _markdown()
    assert [n for n in range(1, 6) if f"#{n}]" in markdown] == [2, 3, 4]


async def test_report_uses_the_offset_that_was_valid_on_each_day(op_server, host):
    tz = host("America/New_York", datetime(2026, 3, 10, 12))
    op_server.work_packages = [
        _wp(1, datetime(2026, 3, 1, 23, 59, 59, tzinfo=tz)),
        _wp(2, datetime(2026, 3, 2, 0, 0, 0, tzinfo=tz)),
        _wp(3, datetime(2026, 3, 8, 23, 59, 59, tzinfo=tz)),
        _wp(4, datetime(2026, 3, 9, 0, 0, 0, tzinfo=tz)),
    ]

    assert _ids(await _data("2026-03-02", "2026-03-08")) == {2, 3}


@pytest.mark.parametrize("is_enterprise", [True, False])
async def test_report_covers_work_created_in_the_week_and_changed_later(
    op_server, host, is_enterprise
):
    op_server.is_enterprise = is_enterprise
    tz = host("America/New_York")
    later = datetime(2026, 1, 19, 9, tzinfo=tz)
    op_server.work_packages = [
        _wp(1, later, created=datetime(2026, 1, 11, 23, 59, 59, tzinfo=tz)),
        _wp(2, later, created=datetime(2026, 1, 12, 0, 0, 0, tzinfo=tz)),
        _wp(3, later, created=datetime(2026, 1, 18, 23, 59, 59, tzinfo=tz)),
        _wp(4, later, created=datetime(2026, 1, 19, 0, 0, 0, tzinfo=tz)),
    ]

    assert _ids(await _data()) == {2, 3}


@pytest.mark.parametrize("is_enterprise", [True, False])
async def test_report_covers_closed_work_of_the_last_30_days(
    op_server, host, is_enterprise
):
    op_server.is_enterprise = is_enterprise
    tz = host("America/New_York")
    first_day = datetime(2025, 12, 19, tzinfo=tz)
    op_server.work_packages = [
        _wp(1, first_day - timedelta(seconds=1), status=12),
        _wp(2, first_day, status=12),
        _wp(3, first_day, status=7),
    ]

    assert _ids(await _data()) == {2}


def _work_package_queries(op_server) -> list[tuple[str | None, dict]]:
    return [
        (timestamp, filters)
        for timestamp, (path, filters) in zip(
            op_server.timestamps, op_server.requests, strict=True
        )
        if path.endswith("/work_packages")
    ]


async def test_report_asks_for_the_state_at_the_end_of_a_past_period(op_server, host):
    host("America/New_York")

    await _data()

    queries = _work_package_queries(op_server)
    assert {time for time, _ in queries} == {"2026-01-19T05:00:00Z"}
    assert [q["updatedAt"]["values"] for _, q in queries] == [
        ["2026-01-12T05:00:00Z", ""],
        ["2025-12-19T05:00:00Z", "2026-01-12T05:00:00Z"],
    ]
    assert queries[1][1]["status"] == {"operator": "=", "values": ["12"]}


async def test_report_of_a_running_period_asks_for_the_current_state(op_server, host):
    host("America/New_York", datetime(2026, 1, 18, 23))

    await _data()

    queries = _work_package_queries(op_server)
    assert {time for time, _ in queries} == {None}
    assert [q["updatedAt"]["values"] for _, q in queries] == [
        ["2026-01-12T05:00:00Z", "2026-01-19T05:00:00Z"],
        ["2025-12-19T05:00:00Z", "2026-01-12T05:00:00Z"],
    ]


async def test_report_asks_only_for_its_period_when_the_past_state_is_refused(
    op_server, host
):
    host("America/New_York")
    op_server.is_enterprise = False

    await _data()

    queries = [q for time, q in _work_package_queries(op_server) if time is None]
    assert [q["updatedAt"]["values"] for q in queries] == [
        ["2026-01-12T05:00:00Z", "2026-01-19T05:00:00Z"],
        ["2025-12-19T05:00:00Z", "2026-01-12T05:00:00Z"],
        ["2026-01-19T05:00:00Z", ""],
    ]
    assert queries[2]["createdAt"]["values"] == [
        "2026-01-12T05:00:00Z",
        "2026-01-19T05:00:00Z",
    ]


def _add_work_closed_after_the_week(op_server, tz) -> None:
    op_server.earlier_versions = [_wp(7, datetime(2026, 1, 14, tzinfo=tz), status=7)]
    op_server.work_packages = [
        _wp(7, datetime(2026, 1, 19, 9, tzinfo=tz), status=12),
        _wp(8, datetime(2026, 1, 15, tzinfo=tz)),
    ]


async def test_past_report_shows_work_changed_again_later_as_it_was(op_server, host):
    _add_work_closed_after_the_week(op_server, host("America/New_York"))

    report = await _data()
    markdown = await _markdown()

    groups = report["data"]["work_packages"]
    assert [wp["id"] for wp in groups["in_progress"]] == [7]
    assert groups["done"] == []
    assert "work_packages" not in report["metadata"]["incomplete"]
    assert "| 2026-01-14 | In progress |" in markdown
    assert "does not give the state" not in markdown


@pytest.mark.parametrize("output", ["report_data", "json", "markdown"])
async def test_report_says_when_the_server_refuses_the_past_state(
    op_server, host, output
):
    _add_work_closed_after_the_week(op_server, host("America/New_York"))
    op_server.is_enterprise = False

    if output == "report_data":
        report = await _data()
        assert _ids(report) == {8}
        text = report["metadata"]["incomplete"]["work_packages"]
    elif output == "json":
        report = json.loads(
            await generate_weekly_report(
                GenerateWeeklyReportInput(
                    project_id=4, from_date=MONDAY, to_date=SUNDAY, format="json"
                )
            )
        )
        text = report["incomplete"]["work_packages"]
    else:
        text = await _markdown()
        assert "**work_packages**: this server does not give" in text

    assert "work that changed again later can be missing" in text
    assert "statuses and other values are the current ones" in text


async def test_a_week_that_ended_yesterday_needs_no_enterprise_token(op_server, host):
    tz = host("America/New_York", datetime(2026, 1, 19, 12))
    _add_work_closed_after_the_week(op_server, tz)
    op_server.is_enterprise = False

    report = await _data()

    assert _ids(report) == {7, 8}
    assert "work_packages" not in report["metadata"]["incomplete"]


async def test_report_fails_for_an_error_that_is_not_about_the_past_state(
    op_server, host
):
    host("UTC")
    op_server.failures = {
        "/projects/4/work_packages": OpenProjectAPIError("API Error 403", "{}")
    }

    text = await failure(_markdown())
    assert "Failed to generate weekly report: API Error 403" in text
    assert None not in [time for time, _ in _work_package_queries(op_server)]


async def test_a_version_merged_over_the_end_counts_as_changed_in_the_period(
    op_server, host
):
    tz = host("America/New_York")
    op_server.work_packages = [
        _began(
            _wp(7, datetime(2026, 1, 19, 0, 2, tzinfo=tz)),
            datetime(2026, 1, 18, 23, 58, tzinfo=tz),
        )
    ]

    assert _ids(await _data()) == {7}


def _add_comments_edited_after_the_week(op_server, tz) -> None:
    edited = datetime(2026, 1, 19, 9, tzinfo=tz)
    before, inside = datetime(2026, 1, 5, tzinfo=tz), datetime(2026, 1, 14, tzinfo=tz)
    op_server.earlier_versions = [
        _began(_wp(9, edited), before),
        _began(_wp(12, edited - timedelta(hours=1)), before),
    ]
    op_server.work_packages = [
        _began(_wp(7, edited), before),
        _began(_wp(8, edited), inside),
        _wp(9, inside),
        _began(_wp(10, edited, status=12), before),
        _began(_wp(11, edited, status=12), datetime(2025, 12, 1, tzinfo=tz)),
        _began(_wp(12, edited), inside),
    ]


async def test_a_comment_edited_after_the_period_does_not_count_as_a_change_in_it(
    op_server, host
):
    _add_comments_edited_after_the_week(op_server, host("America/New_York"))

    report = await _data()

    assert _ids(report) == {8, 9, 10, 12}
    assert "work_packages" not in report["metadata"]["incomplete"]
    assert len(_work_package_queries(op_server)) == 4


async def test_report_names_work_whose_later_edit_cannot_be_checked(op_server, host):
    tz = host("America/New_York", datetime(2026, 1, 19, 12))
    _add_comments_edited_after_the_week(op_server, tz)
    op_server.is_enterprise = False

    report = await _data()

    assert _ids(report) == {7, 8, 9, 10, 11, 12}
    assert report["metadata"]["incomplete"]["work_packages"] == (
        "listed, but possibly unchanged in the period, because their earlier state is "
        "not known: #7, #8, #10, #11, #12"
    )


@pytest.mark.parametrize(
    ("began", "status"),
    [
        (datetime(2026, 1, 12), 1),
        (datetime(2026, 1, 11, 23, 59, 59, 500_000), 1),
        (datetime(2025, 12, 19), 12),
        (datetime(2025, 12, 18, 23, 59, 59, 500_000), 12),
    ],
)
async def test_a_version_that_began_at_a_border_counts_after_its_comment_is_edited(
    op_server, host, began, status
):
    tz = host("America/New_York")
    edited = datetime(2026, 1, 19, 9, tzinfo=tz)
    op_server.work_packages = [
        _began(_wp(7, edited, status=status), began.replace(tzinfo=tz)),
        _began(
            _wp(8, edited, status=status),
            began.replace(tzinfo=tz) - timedelta(seconds=2),
        ),
    ]

    report = await _data()

    assert _ids(report) == {7}
    assert "work_packages" not in report["metadata"]["incomplete"]


async def test_closed_work_created_in_the_look_back_time_needs_no_earlier_state(
    op_server, host
):
    tz = host("America/New_York")
    created = datetime(2026, 1, 2, tzinfo=tz)
    edited = datetime(2026, 1, 19, 9, tzinfo=tz)
    op_server.work_packages = [_began(_wp(7, edited, created, status=12), created)]

    report = await _data()

    assert _ids(report) == {7}
    assert "work_packages" not in report["metadata"]["incomplete"]
    assert len(_work_package_queries(op_server)) == 2


@pytest.mark.parametrize("created", [datetime(2025, 6, 1), datetime(2026, 1, 13)])
async def test_a_change_at_midnight_after_the_period_does_not_show_in_it(
    op_server, host, created
):
    tz = host("America/New_York")
    midnight = datetime(2026, 1, 19, tzinfo=tz)
    created = created.replace(tzinfo=tz)
    inside = datetime(2026, 1, 14, tzinfo=tz)
    op_server.earlier_versions = [_wp(7, inside, created, status=7)]
    op_server.work_packages = [
        _wp(7, midnight, created, status=12),
        _wp(8, midnight, status=1),
        _wp(9, midnight, created=midnight),
    ]

    report = await _data()

    groups = report["data"]["work_packages"]
    assert _ids(report) == {7}
    assert [wp["id"] for wp in groups["in_progress"]] == [7]
    assert "work_packages" not in report["metadata"]["incomplete"]


async def test_report_names_work_whose_state_before_midnight_is_refused(
    op_server, host
):
    tz = host("America/New_York", datetime(2026, 1, 20, 12))
    op_server.is_enterprise = False
    op_server.work_packages = [_wp(7, datetime(2026, 1, 19, tzinfo=tz))]

    report = await _data()

    assert _ids(report) == {7}
    note = report["metadata"]["incomplete"]["work_packages"]
    assert note.endswith("because their earlier state is not known: #7")


@pytest.mark.parametrize("gap", ["absent", "undated"])
async def test_an_unknown_earlier_state_is_named_and_not_taken_for_a_change(
    op_server, host, monkeypatch, gap
):
    tz = host("America/New_York")
    edited = datetime(2026, 1, 19, 9, tzinfo=tz)
    before = datetime(2026, 1, 5, tzinfo=tz)
    op_server.work_packages = [_began(_wp(n, edited), before) for n in (7, 8)]
    versions_at = op_server._versions_at

    def versions_with_gap(timestamp):
        versions = versions_at(timestamp)
        if timestamp > "2026-01-13":
            return versions
        others = [wp for wp in versions if wp["id"] != 8]
        return others if gap == "absent" else [*others, {"id": 8, "updatedAt": None}]

    monkeypatch.setattr(op_server, "_versions_at", versions_with_gap)
    monkeypatch.setattr(
        op_server,
        "_matches",
        lambda wp, filters, matches=op_server._matches: (
            wp["updatedAt"] is None or matches(wp, filters)
        ),
    )

    report = await _data()

    assert _ids(report) == {8}
    assert report["metadata"]["incomplete"]["work_packages"] == (
        "listed, but possibly unchanged in the period, because their earlier state is "
        "not known: #8"
    )


async def test_report_asks_for_earlier_states_by_id_in_batches(
    op_server, host, monkeypatch
):
    monkeypatch.setattr("src.tools.weekly_reports._ID_BATCH", 2, raising=False)
    tz = host("America/New_York")
    edited = datetime(2026, 1, 19, 9, tzinfo=tz)
    before = datetime(2026, 1, 5, tzinfo=tz)
    op_server.work_packages = [
        *(_began(_wp(n, edited), before) for n in range(1, 6)),
        _wp(6, datetime(2026, 1, 14, tzinfo=tz)),
    ]

    assert _ids(await _data()) == {6}

    lookups = [(t, f) for t, f in _work_package_queries(op_server) if "id" in f]
    assert {time for time, _ in lookups} == {"2026-01-12T04:59:59Z"}
    assert [f["id"]["values"] for _, f in lookups] == [["1", "2"], ["3", "4"], ["5"]]


@pytest.mark.parametrize("is_enterprise", [True, False])
@pytest.mark.parametrize("missing", ["updatedAt", "createdAt"])
async def test_report_names_work_without_a_date_and_lists_the_rest(
    op_server, host, monkeypatch, is_enterprise, missing
):
    tz = host("UTC")
    op_server.is_enterprise = is_enterprise
    inside = datetime(2026, 1, 14, tzinfo=tz)
    answer = op_server._answer

    def answer_without_date(endpoint):
        result = answer(endpoint)
        if urlsplit(endpoint).path.endswith("/work_packages"):
            result["_embedded"]["elements"] = [
                {**wp, missing: None} if wp["id"] == 8 else wp
                for wp in result["_embedded"]["elements"]
            ]
        return result

    op_server.work_packages = [_wp(7, inside), _wp(8, inside)]
    monkeypatch.setattr(op_server, "_answer", answer_without_date)

    report = await _data()

    assert _ids(report) == {7}
    note = report["metadata"]["incomplete"]["work_packages"]
    assert note.endswith("left out, because they have no date of change: #8")


async def test_time_entries_and_members_need_no_date(op_server, host):
    host("UTC")
    op_server.time_entries = [time_entry(1, "PT1H"), time_entry(2, "PT2H")]
    op_server.members = [{"id": 1}, {"id": 2, "updatedAt": None}]

    report = await _data()

    assert len(report["data"]["time_entries"]) == len(report["data"]["members"]) == 2


@pytest.mark.parametrize(
    ("now", "note"),
    [
        (
            datetime(2026, 1, 21, 12),
            {"members": "current members, because OpenProject keeps no past ones"},
        ),
        (datetime(2026, 1, 18, 12), {}),
    ],
)
async def test_report_marks_the_members_of_a_past_period_as_current(
    op_server, host, now, note
):
    host("UTC", now)
    op_server.members = [{"id": 1}]

    assert (await _data())["metadata"]["incomplete"] == note


async def test_report_shows_the_local_day_of_the_last_change(op_server, host):
    tz = host("America/New_York")
    op_server.work_packages = [_wp(7, datetime(2026, 1, 14, 23, 30, tzinfo=tz))]

    assert "| 2026-01-14 | New |" in await _markdown()


async def test_report_shows_relations_read_with_one_request(op_server, host):
    tz = host("UTC")
    inside = datetime(2026, 1, 14, tzinfo=tz)
    op_server.work_packages = [_wp(7, inside), _wp(8, inside)]
    op_server.relations = [
        relation(1, "blocks", "blocked", (12, "Cable"), (7, "Work 7")),
        relation(2, "precedes", "follows", (7, "Work 7"), (8, "Work 8")),
        relation(3, "blocks", "blocked", (98, "Other"), (99, "Other")),
    ]

    markdown = await _markdown()

    assert (
        "**#7: Work 7**\n"
        "- precedes #8: Work 8 (relation #2)\n"
        "- blocked by #12: Cable (relation #1)\n"
    ) in markdown
    assert "relation #3" not in markdown
    lookups = [f for path, f in op_server.requests if path == "/relations"]
    assert [f["involved"]["values"] for f in lookups] == [["8", "7"]]
    report = await _data()
    assert [rel["id"] for rel in report["data"]["relations"]] == [2, 1]
    note = "current relations, because OpenProject keeps no past ones"
    assert report["metadata"]["incomplete"] == {"relations": note}
    assert f"**relations**: {note}" in markdown


async def test_report_without_work_asks_for_no_relations(op_server, host):
    host("UTC")

    assert (await _data())["data"]["relations"] == []
    assert "/relations" not in [path for path, _ in op_server.requests]


async def test_raw_lists_hold_the_newest_items_and_metrics_cover_all(op_server, host):
    tz = host("UTC", datetime(2026, 1, 18, 12))
    first = datetime(2026, 1, 14, tzinfo=tz)
    op_server.work_packages = [
        _wp(n, first - timedelta(minutes=n), status=1 + n % 2 * 6) for n in range(45)
    ]
    op_server.relations = [
        relation(n, "relates", "relates", (n, f"Work {n}"), (n + 1, f"Work {n + 1}"))
        for n in range(30)
    ]

    report = await _data()

    assert _ids(report) == set(range(20))
    assert [rel["id"] for rel in report["data"]["relations"]] == [*range(29, 9, -1)]
    metrics = report["data"]["metrics"]
    assert metrics["total_wps"] == 45
    assert metrics["in_progress_count"] + metrics["planned_count"] == 45
    assert report["metadata"]["work_packages_count"] == 45
    relations_note = (
        "showing the newest 20 of 30 raw items "
        "(list_work_package_relations lists those of one work package)"
    )
    assert report["metadata"]["incomplete"] == {
        "work_packages": "showing the newest 20 of 45 raw items "
        "(generate_weekly_report in markdown lists each one read)",
        "relations": relations_note,
    }
    markdown = await _markdown()
    assert all(f"#{n}]" in markdown for n in range(45))
    assert f"**relations**: {relations_note}" in markdown


async def test_report_says_how_much_was_read_at_the_read_limit(op_server, host):
    tz = host("UTC", datetime(2026, 1, 18, 12))
    inside = datetime(2026, 1, 14, tzinfo=tz)
    op_server.work_packages = [_wp(n, inside) for n in range(15)]
    op_server.relations = [
        relation(n, "relates", "relates", (1, "Work 1"), (n + 20, "Other"))
        for n in range(12)
    ]

    with patch("src.client._COLLECTION_LIMIT", 10):
        report = await _data()

    assert report["metadata"]["incomplete"] == {
        "work_packages": "metrics cover 10 of 15",
        "relations": "metrics cover 10 of 12",
    }


@pytest.mark.parametrize(
    ("path", "part"),
    [
        ("/relations", "relations"),
        ("/memberships", "members"),
        ("/time_entries", "time_entries"),
    ],
)
@pytest.mark.parametrize(
    ("error", "text"),
    [
        (Exception("API Error 403: no access\n\nmore"), "API Error 403: no access"),
        (TimeoutError(), "TimeoutError"),
        (Exception(" \n"), "Exception"),
        (
            Exception(
                f"Network error accessing https://op.test/x?filters={'5' * 4500}: reset"
            ),
            "Network error accessing https://op.test/x: reset",
        ),
    ],
)
async def test_report_names_a_part_that_cannot_be_read(
    op_server, host, path, part, error, text
):
    tz = host("UTC", datetime(2026, 1, 18, 12))
    op_server.work_packages = [_wp(7, datetime(2026, 1, 14, tzinfo=tz))]
    op_server.time_entries = [time_entry(1, "PT1H")]
    op_server.failures = {path: error}

    report = await _data()
    markdown = await _markdown()

    assert report["metadata"]["incomplete"] == {part: f"not read: {text}"}
    assert markdown.endswith(f"**{part}**: not read: {text}")
    assert "Work 7" in markdown


async def test_a_long_error_is_cut_in_the_report(op_server, host):
    tz = host("UTC")
    op_server.work_packages = [_wp(7, datetime(2026, 1, 14, tzinfo=tz))]
    op_server.failures = {"/relations": Exception("word " * 500)}

    report = await _data()

    assert len(report["metadata"]["incomplete"]["relations"]) < 220


async def test_report_sends_at_most_five_requests_at_once(op_server, host):
    host("UTC")
    op_server.is_enterprise = False
    slow = ["/projects/4", "/memberships", "/time_entries"]
    op_server.delays = {
        **dict.fromkeys(slow, 0.3),
        "/projects/4/work_packages": 0.05,
    }

    await _data()

    assert op_server.most_running == 5
