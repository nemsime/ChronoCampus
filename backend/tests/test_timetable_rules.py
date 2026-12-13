import pytest
from conftest import HASH, PASSWORD
from sqlalchemy import select
from test_scheduling import sample_snapshot
from test_workflow import campus  # noqa: F401

from app.db.models import Account, AuditEvent, DataRevision
from app.scheduling.solver import generate
from app.scheduling.timetable_rules import rule_costs, too_long_gaps
from app.scheduling.validation import validate

EMPTY = {"group_daily_max": None, "teacher_daily_max": None, "max_gap": None}


def one_day_snapshot(teachers, rules=None):
    """One Monday, four periods and one lesson per listed teacher for one group."""
    snapshot = sample_snapshot()
    day = {"starts_on": "2026-09-07", "ends_on": "2026-09-07"}
    snapshot["term"].update(day)
    snapshot["periods"][0].update(day)
    snapshot["calendar"].update(teaching_weeks=1, weekdays=[0])
    snapshot["teachers"] = [{"id": t, "is_active": True} for t in sorted(set(teachers))]
    snapshot["workloads"] = [
        {
            "id": index,
            "course_group_id": 1,
            "small_group_id": None,
            "lab_group_id": None,
            "subject_id": index,
            "teacher_id": teacher,
            "lesson_type": "lecture",
            "semester_hours": 2,
            "equipment_ids": [],
            "preferred_daily_max": None,
        }
        for index, teacher in enumerate(teachers, start=1)
    ]
    snapshot["occurrences"] = [
        {"id": index, "component_id": index, "ordinal": 0}
        for index in range(1, len(teachers) + 1)
    ]
    if rules:
        snapshot["rules"] = rules
    return snapshot


def unavailable(teacher_id, start, end):
    return {
        "teacher_id": teacher_id,
        "room_id": None,
        "starts_on": "2026-09-07",
        "ends_on": "2026-09-07",
        "weekday": None,
        "parity": "every",
        "from_time": start,
        "until_time": end,
        "kind": "unavailable",
        "reason": "",
    }


ALGORITHMS = ["cp_sat", "greedy_local"]


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_without_rules_every_lesson_fits_on_one_day(algorithm):
    result = generate(one_day_snapshot([1, 2, 3]), algorithm, seconds=3)
    assert result["report"]["complete"], result
    assert result["metrics"]["rule_penalty"] == 0


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_group_daily_max_must_is_a_hard_limit(algorithm):
    rules = {"group_daily_max": {"limit": 2, "priority": "must"}}
    result = generate(one_day_snapshot([1, 2, 3], rules), algorithm, seconds=3)
    assert len(result["assignments"]) == 2
    assert result["report"]["unplaced_occurrences"]
    assert not [i for i in result["report"]["issues"] if i["code"].startswith("rule_")]


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_group_daily_max_try_only_costs(algorithm):
    rules = {"group_daily_max": {"limit": 2, "priority": "try"}}
    result = generate(one_day_snapshot([1, 2, 3], rules), algorithm, seconds=3)
    assert result["report"]["complete"], result
    assert result["metrics"]["rule_penalty"] == 1


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_teacher_daily_max_must_is_a_hard_limit(algorithm):
    rules = {"teacher_daily_max": {"limit": 1, "priority": "must"}}
    result = generate(one_day_snapshot([1, 1, 2], rules), algorithm, seconds=3)
    assert len(result["assignments"]) == 2
    teachers = [
        next(
            w["teacher_id"]
            for w in one_day_snapshot([1, 1, 2])["workloads"]
            if w["id"] == a["occurrence_id"]
        )
        for a in result["assignments"]
    ]
    assert sorted(teachers) == [1, 2]


def gap_snapshot(rules=None):
    # Teacher 1 can only teach period 1 and teacher 2 only period 4.
    snapshot = one_day_snapshot([1, 2], rules)
    snapshot["availability"] = [
        unavailable(1, "11:00", "15:40"),
        unavailable(2, "09:30", "14:10"),
    ]
    return snapshot


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_max_gap_must_and_try(algorithm):
    assert generate(gap_snapshot(), algorithm, seconds=3)["report"]["complete"]
    hard = generate(
        gap_snapshot({"max_gap": {"limit": 1, "priority": "must"}}),
        algorithm,
        seconds=3,
    )
    assert len(hard["assignments"]) == 1
    soft = generate(
        gap_snapshot({"max_gap": {"limit": 1, "priority": "try"}}), algorithm, seconds=3
    )
    assert soft["report"]["complete"], soft
    assert soft["metrics"]["rule_penalty"] == 1


def test_validator_reports_broken_must_rules():
    rules = {
        "group_daily_max": {"limit": 1, "priority": "must"},
        "teacher_daily_max": {"limit": 1, "priority": "must"},
        "max_gap": {"limit": 1, "priority": "must"},
    }
    snapshot = one_day_snapshot([1, 1], rules)
    snapshot["calendar"]["ordinary_slots"] = 4
    assignments = [
        {
            "occurrence_id": 1,
            "day": "2026-09-07",
            "slot": 1,
            "starts_at": "09:30",
            "ends_at": "10:50",
            "room_id": 1,
            "cancelled": False,
        },
        {
            "occurrence_id": 2,
            "day": "2026-09-07",
            "slot": 4,
            "starts_at": "14:20",
            "ends_at": "15:40",
            "room_id": 1,
            "cancelled": False,
        },
    ]
    codes = {issue["code"] for issue in validate(snapshot, assignments)["issues"]}
    assert {"rule_group_daily_max", "rule_teacher_daily_max", "rule_max_gap"} <= codes
    snapshot["rules"] = {
        name: {**rule, "priority": "try"} for name, rule in rules.items()
    }
    codes = {issue["code"] for issue in validate(snapshot, assignments)["issues"]}
    assert not {code for code in codes if code.startswith("rule_")}


def test_rule_cost_helpers():
    assert too_long_gaps({1, 2, 5, 8}, 1) == 2
    assert too_long_gaps({1, 3}, 1) == 0
    costs = rule_costs(
        {
            "group_daily_max": {"limit": 2, "priority": "try"},
            "teacher_daily_max": {"limit": 1, "priority": "try"},
            "max_gap": {"limit": 0, "priority": "try"},
        },
        {(1, "d"): {1, 2, 4}},
        {(7, "d"): 3},
    )
    assert costs == {"group_daily_max": 1, "teacher_daily_max": 2, "max_gap": 1}


def _account(database, role):
    account = Account(
        email=f"{role}-rules@example.invalid",
        display_name=role,
        role=role,
        password_hash=HASH,
        is_active=True,
        must_change_password=False,
        email_verified=True,
    )
    database.add(account)
    database.commit()
    return account


def _login(client, email):
    response = client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    client.headers["x-csrf-token"] = response.json()["csrf_token"]


RULES = {
    "group_daily_max": {"limit": 4, "priority": "must"},
    "teacher_daily_max": None,
    "max_gap": {"limit": 1, "priority": "try"},
}


def test_only_admins_read_and_change_rules(client, database):
    assert client.get("/api/admin/timetable-rules").status_code == 401
    for role in ("dean", "student"):
        _account(database, role)
        _login(client, f"{role}-rules@example.invalid")
        assert client.get("/api/admin/timetable-rules").status_code == 403
        assert client.put("/api/admin/timetable-rules", json=RULES).status_code == 403
        client.post("/api/auth/logout")
        client.cookies.clear()
        client.headers.pop("x-csrf-token", None)


def test_admin_saves_rules_with_audit_and_revision(admin_client, database):
    assert admin_client.get("/api/admin/timetable-rules").json() == EMPTY
    revision = database.get(DataRevision, 1).revision
    response = admin_client.put("/api/admin/timetable-rules", json=RULES)
    assert response.status_code == 200, response.text
    assert response.json() == RULES
    assert admin_client.get("/api/admin/timetable-rules").json() == RULES
    database.expire_all()
    assert database.get(DataRevision, 1).revision == revision + 1
    event = database.scalars(
        select(AuditEvent).where(AuditEvent.action == "timetable_rules.updated")
    ).one()
    assert event.changes["group_daily_max"] == {
        "before": None,
        "after": RULES["group_daily_max"],
    }
    assert event.changes["max_gap"]["after"] == RULES["max_gap"]
    assert "teacher_daily_max" not in event.changes
    cleared = admin_client.put("/api/admin/timetable-rules", json={})
    assert cleared.json() == EMPTY


@pytest.mark.parametrize(
    "body",
    [
        {"group_daily_max": {"limit": 0, "priority": "must"}},
        {"teacher_daily_max": {"limit": 25, "priority": "must"}},
        {"max_gap": {"limit": -1, "priority": "must"}},
        {"max_gap": {"limit": 1, "priority": "sometimes"}},
        {"unknown_rule": {"limit": 1, "priority": "must"}},
        {"group_daily_max": {"limit": "four", "priority": "must"}},
    ],
)
def test_invalid_rules_are_rejected(admin_client, body):
    assert admin_client.put("/api/admin/timetable-rules", json=body).status_code == 422
    assert admin_client.get("/api/admin/timetable-rules").json() == EMPTY


def test_unreadable_stored_rules_mean_no_rules(database):
    from app.db.models import SystemSetting
    from app.scheduling.timetable_rules import RULES_KEY, timetable_rules

    database.add(SystemSetting(key=RULES_KEY, value='{"max_gap": {"limit": 99}}'))
    database.commit()
    assert timetable_rules(database) == {}
    database.get(SystemSetting, RULES_KEY).value = "not json"
    database.commit()
    assert timetable_rules(database) == {}


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_teacher_daily_max_counts_published_lessons_of_other_cohorts(algorithm):
    rules = {"teacher_daily_max": {"limit": 2, "priority": "must"}}
    snapshot = one_day_snapshot([1, 1], rules)
    snapshot["external"] = [
        {
            "teacher_id": 1,
            "day": "2026-09-07",
            "slot": 4,
            "starts_at": "14:20",
            "ends_at": "15:40",
            "room_id": None,
            "cancelled": False,
            "course_group_id": 99,
            "small_group_id": None,
            "lab_group_id": None,
        },
    ]
    result = generate(snapshot, algorithm, seconds=3)
    assert len(result["assignments"]) == 1
    assert not [i for i in result["report"]["issues"] if i["code"].startswith("rule_")]


def test_validator_counts_published_lessons_only_on_shared_days():
    rules = {"teacher_daily_max": {"limit": 1, "priority": "must"}}
    snapshot = one_day_snapshot([1], rules)
    external = {
        "teacher_id": 1,
        "slot": 4,
        "starts_at": "14:20",
        "ends_at": "15:40",
        "room_id": None,
        "cancelled": False,
        "course_group_id": 99,
        "small_group_id": None,
        "lab_group_id": None,
    }
    lesson = {
        "occurrence_id": 1,
        "day": "2026-09-07",
        "slot": 1,
        "starts_at": "09:30",
        "ends_at": "10:50",
        "room_id": 1,
        "cancelled": False,
    }
    snapshot["external"] = [{**external, "day": "2026-09-08"}]
    assert not validate(snapshot, [lesson])["issues"]
    snapshot["external"] = [{**external, "day": "2026-09-07"}]
    codes = {i["code"] for i in validate(snapshot, [lesson])["issues"]}
    assert "rule_teacher_daily_max" in codes


def test_pins_that_break_a_daily_limit_are_reported():
    rules = {"group_daily_max": {"limit": 1, "priority": "must"}}
    snapshot = one_day_snapshot([1, 2], rules)
    snapshot["pins"] = [
        {
            "occurrence_id": 1,
            "day": "2026-09-07",
            "slot": 1,
            "starts_at": "09:30",
            "ends_at": "10:50",
            "room_id": 1,
            "cancelled": False,
            "pinned": True,
        },
        {
            "occurrence_id": 2,
            "day": "2026-09-07",
            "slot": 2,
            "starts_at": "11:00",
            "ends_at": "12:20",
            "room_id": 1,
            "cancelled": False,
            "pinned": True,
        },
    ]
    result = generate(snapshot, "cp_sat", seconds=3)
    assert result["status"] == "INVALID_PINS"
    codes = {i["code"] for i in result["report"]["issues"]}
    assert "rule_group_daily_max" in codes


def test_manual_move_cannot_break_a_must_rule(admin_client, request):
    from test_workflow import detail, draft
    from test_workflow import generate as run_generation

    world = request.getfixturevalue("campus")
    client = admin_client
    version = draft(client, world)
    assert run_generation(client, version, world)["status"] == "complete"
    lessons = detail(client, version)["assignments"]
    by_day = {}
    for lesson in lessons:
        by_day.setdefault(lesson["day"], []).append(lesson)
    busiest = max(by_day, key=lambda day: len(by_day[day]))
    limit = len(by_day[busiest])
    other = next((item for item in lessons if item["day"] != busiest), None)
    if other is None:
        pytest.skip("the generated timetable uses a single day")
    free = min({1, 2, 3, 4} - {item["slot"] for item in by_day[busiest]}, default=None)
    if free is None:
        pytest.skip("the busiest day has no free period")
    rules = {"group_daily_max": {"limit": limit, "priority": "must"}}
    assert client.put("/api/admin/timetable-rules", json=rules).status_code == 200
    response = client.put(
        f"/api/admin/schedule/versions/{version['id']}/assignments/{other['occurrence_id']}",
        json={
            "revision": detail(client, version)["version"]["revision"],
            "day": busiest,
            "slot": free,
            "room_id": other["room_id"],
        },
    )
    assert response.status_code == 409, response.text
    assert any(
        i["code"] == "rule_group_daily_max" for i in response.json()["detail"]["issues"]
    )
