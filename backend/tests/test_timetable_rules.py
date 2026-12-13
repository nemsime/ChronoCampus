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


def busy_elsewhere(count):
    """`count` published lessons of teacher 1 in another cohort on the Monday."""
    return [
        {
            "teacher_id": 1,
            "day": "2026-09-07",
            "slot": 5 + index,
            "starts_at": "16:00",
            "ends_at": "17:20",
            "room_id": None,
            "cancelled": False,
            "course_group_id": 99,
            "small_group_id": None,
            "lab_group_id": None,
        }
        for index in range(count)
    ]


def test_external_lessons_over_a_must_teacher_limit_keep_the_model_solvable():
    rules = {"teacher_daily_max": {"limit": 1, "priority": "must"}}
    snapshot = one_day_snapshot([1, 2], rules)
    snapshot["external"] = busy_elsewhere(2)
    result = generate(snapshot, "cp_sat", seconds=3)
    assert result["status"] != "HEURISTIC_FALLBACK", result["phases"]
    assert [a["occurrence_id"] for a in result["assignments"]] == [2]


def test_external_lessons_over_a_try_teacher_limit_cost_only_own_lessons():
    rules = {"teacher_daily_max": {"limit": 1, "priority": "try"}}
    snapshot = one_day_snapshot([1, 2], rules)
    snapshot["external"] = busy_elsewhere(2)
    result = generate(snapshot, "cp_sat", seconds=3)
    assert result["report"]["complete"], result
    assert result["metrics"]["rule_penalty"] == 1
    assert all(p["status"] in {"OPTIMAL", "FEASIBLE"} for p in result["phases"]), (
        result["phases"]
    )


def test_pins_with_a_too_long_gap_are_reported():
    snapshot = gap_snapshot({"max_gap": {"limit": 0, "priority": "must"}})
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
            "slot": 4,
            "starts_at": "14:20",
            "ends_at": "15:40",
            "room_id": 1,
            "cancelled": False,
            "pinned": True,
        },
    ]
    result = generate(snapshot, "cp_sat", seconds=3)
    assert result["status"] == "INVALID_PINS"
    assert "rule_max_gap" in {i["code"] for i in result["report"]["issues"]}


def test_max_gap_issue_counts_the_too_long_gaps():
    snapshot = one_day_snapshot([1, 2], {"max_gap": {"limit": 0, "priority": "must"}})
    times = {1: ("09:30", "10:50"), 4: ("14:20", "15:40")}
    lessons = [
        {
            "occurrence_id": index,
            "day": "2026-09-07",
            "slot": slot,
            "starts_at": times[slot][0],
            "ends_at": times[slot][1],
            "room_id": 1,
            "cancelled": False,
        }
        for index, slot in enumerate((1, 4), start=1)
    ]
    issues = [
        i for i in validate(snapshot, lessons)["issues"] if i["code"] == "rule_max_gap"
    ]
    assert [(i["actual"], i["longest"]) for i in issues] == [(1, 2)]


def test_a_move_that_widens_a_gap_is_worse():
    from app.scheduling.moves import _worse

    before = {"code": "rule_max_gap", "actual": 1, "longest": 2}
    assert _worse({**before, "longest": 4}, before)
    assert _worse({**before, "actual": 2}, before)
    assert not _worse({**before, "longest": 1}, before)


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_pins_with_a_gap_other_lessons_can_fill_are_accepted(algorithm):
    snapshot = one_day_snapshot(
        [1, 2, 3, 4], {"max_gap": {"limit": 0, "priority": "must"}}
    )
    snapshot["pins"] = [
        {
            "occurrence_id": occurrence,
            "day": "2026-09-07",
            "slot": slot,
            "starts_at": start,
            "ends_at": end,
            "room_id": 1,
            "cancelled": False,
            "pinned": True,
        }
        for occurrence, slot, start, end in (
            (1, 1, "09:30", "10:50"),
            (2, 4, "14:20", "15:40"),
        )
    ]
    result = generate(snapshot, algorithm, seconds=3)
    assert result["status"] != "INVALID_PINS", result
    assert result["report"]["complete"], result
    assert not [i for i in result["report"]["issues"] if i["code"].startswith("rule_")]


def subgroup_snapshot(rules=None):
    """Lecture (teacher 1) for the whole group, then one lesson for each of two
    subgroups (teachers 2 and 3); the group has no students outside them."""
    snapshot = one_day_snapshot([1, 2, 3], rules)
    snapshot["subgroups"] = [
        {"id": 11, "course_group_id": 1, "capacity": 10},
        {"id": 12, "course_group_id": 1, "capacity": 10},
    ]
    snapshot["workloads"][1]["small_group_id"] = 11
    snapshot["workloads"][2]["small_group_id"] = 12
    return snapshot


def lesson(occurrence, slot):
    times = {
        1: ("09:30", "10:50"),
        2: ("11:00", "12:20"),
        3: ("12:50", "14:10"),
        4: ("14:20", "15:40"),
    }
    return {
        "occurrence_id": occurrence,
        "day": "2026-09-07",
        "slot": slot,
        "starts_at": times[slot][0],
        "ends_at": times[slot][1],
        "room_id": 1,
        "cancelled": False,
    }


def test_validator_checks_each_subgroup_day():
    snapshot = subgroup_snapshot({"max_gap": {"limit": 1, "priority": "must"}})
    # The group as a whole is taught in 1, 2, 4, but subgroup 12 waits from 1 to 4.
    issues = [
        i
        for i in validate(snapshot, [lesson(1, 1), lesson(2, 2), lesson(3, 4)])[
            "issues"
        ]
        if i["code"].startswith("rule_")
    ]
    assert [(i["code"], i["audience"], i["course_group_id"]) for i in issues] == [
        ("rule_max_gap", "student:small:12:rest", 1)
    ]


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_generation_keeps_each_subgroup_inside_the_gap_rule(algorithm):
    snapshot = subgroup_snapshot({"max_gap": {"limit": 1, "priority": "must"}})
    # The lecture can only be in period 1 and subgroup 12's lesson only in period 4.
    snapshot["availability"] = [
        unavailable(1, "11:00", "15:40"),
        unavailable(3, "09:30", "14:10"),
    ]
    result = generate(snapshot, algorithm, seconds=3)
    assert len(result["assignments"]) == 2
    assert not [i for i in result["report"]["issues"] if i["code"].startswith("rule_")]


def pins_at(*placements):
    return [
        {**lesson(occurrence, slot), "pinned": True} for occurrence, slot in placements
    ]


def test_pins_with_a_gap_that_needs_more_lessons_than_exist_are_reported():
    # Closing 1..4 with no gap needs lessons in 2 and 3, but only one lesson is left.
    snapshot = one_day_snapshot(
        [1, 2, 3], {"max_gap": {"limit": 0, "priority": "must"}}
    )
    snapshot["pins"] = pins_at((1, 1), (2, 4))
    result = generate(snapshot, "cp_sat", seconds=3)
    assert result["status"] == "INVALID_PINS"


def test_pins_with_a_gap_the_daily_limit_forbids_closing_are_reported():
    rules = {
        "max_gap": {"limit": 0, "priority": "must"},
        "group_daily_max": {"limit": 3, "priority": "must"},
    }
    snapshot = one_day_snapshot([1, 2, 3, 4], rules)
    snapshot["pins"] = pins_at((1, 1), (2, 4))
    result = generate(snapshot, "cp_sat", seconds=3)
    assert result["status"] == "INVALID_PINS"


def test_local_search_notices_a_gap_it_opens():
    from types import SimpleNamespace

    from app.scheduling.timetable_rules import RuleLimits

    rules = {"max_gap": {"limit": 0, "priority": "must"}}
    limits = RuleLimits(one_day_snapshot([1, 2, 3], rules), rules)
    lessons = [
        SimpleNamespace(
            occurrence_id=i, component_id=i, day="2026-09-07", slot=i, cancelled=False
        )
        for i in (1, 2, 3)
    ]
    slots, teachers = limits.state()
    for item in lessons:
        limits.add(item, slots, teachers)
    before = {}
    limits.remember_gaps([lessons[1]], slots, before)
    limits.add(lessons[1], slots, teachers, sign=-1)
    assert limits.gaps_grew(slots, before)
    limits.add(lessons[1], slots, teachers)
    assert not limits.gaps_grew(slots, before)


def test_greedy_local_search_keeps_a_must_gap_rule():
    snapshot = sample_snapshot()
    snapshot["rules"] = {"max_gap": {"limit": 0, "priority": "must"}}
    result = generate(snapshot, "greedy_local", seconds=3)
    assert result["assignments"]
    assert not [i for i in result["report"]["issues"] if i["code"].startswith("rule_")]


def test_pins_that_only_fail_together_are_reported_by_cp_sat():
    # Subgroup 11 is pinned to 1 and 3, subgroup 12 to 2 and 4. Each gap alone could
    # be closed by the whole-group lecture, but it clashes with a pin in both slots.
    snapshot = one_day_snapshot(
        [1, 2, 2, 3, 3], {"max_gap": {"limit": 0, "priority": "must"}}
    )
    snapshot["subgroups"] = [
        {"id": 11, "course_group_id": 1, "capacity": 10},
        {"id": 12, "course_group_id": 1, "capacity": 10},
    ]
    for index, small in ((1, 11), (2, 11), (3, 12), (4, 12)):
        snapshot["workloads"][index]["small_group_id"] = small
    snapshot["pins"] = pins_at((2, 1), (3, 3), (4, 2), (5, 4))
    result = generate(snapshot, "cp_sat", seconds=5)
    assert result["status"] == "INVALID_PINS", result["status"]
    assert result["assignments"] == []


def test_a_complete_incumbent_that_breaks_a_rule_is_not_trusted():
    import time

    from app.scheduling.solver import candidates_for, constraint_search

    # Period 1 and period 4 only: a complete timetable must leave a gap.
    snapshot = gap_snapshot({"max_gap": {"limit": 0, "priority": "must"}})
    snapshot["pins"] = pins_at((1, 1))
    pools, _, weights, _ = candidates_for(snapshot)
    incumbent = [pools[1][0], next(c for c in pools[2] if c.slot == 4)]
    selected, status, _ = constraint_search(
        pools, snapshot, weights, 1, time.monotonic() + 5, incumbent=incumbent
    )
    # The pin can hold on its own, so this is a partial timetable, not invalid pins.
    assert status not in {"INVALID_PINS", "HEURISTIC_FALLBACK"}, status
    assert [c.occurrence_id for c in selected] == [1]


def test_generation_run_names_the_rule_the_pins_break(admin_client, request):
    from test_workflow import detail, draft
    from test_workflow import generate as run_generation

    world = request.getfixturevalue("campus")
    client = admin_client
    version = draft(client, world)
    assert run_generation(client, version, world)["status"] == "complete"
    first, second = detail(client, version)["assignments"][:2]
    # Pin two lessons on one day, then allow only one lesson a day.
    for item, slot in ((first, first["slot"]), (second, first["slot"] % 4 + 1)):
        response = client.put(
            f"/api/admin/schedule/versions/{version['id']}/assignments/{item['occurrence_id']}",
            json={
                "revision": detail(client, version)["version"]["revision"],
                "day": first["day"],
                "slot": slot,
                "room_id": item["room_id"],
                "pinned": True,
            },
        )
        assert response.status_code == 200, response.text
    rules = {
        **RULES,
        "group_daily_max": {"limit": 1, "priority": "must"},
        "max_gap": None,
    }
    assert client.put("/api/admin/timetable-rules", json=rules).status_code == 200
    run = run_generation(client, detail(client, version)["version"], world)
    assert run["status"] == "rejected", run
    codes = {issue["code"] for issue in run["result"]["report"]["issues"]}
    assert "rule_group_daily_max" in codes, run["result"]["report"]
