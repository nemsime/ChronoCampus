"""Regression tests for calendar and visibility rules that once produced wrong results."""

from collections import Counter
from datetime import date

import pytest
from test_scheduling import sample_snapshot
from test_workflow import campus as campus  # noqa: F401  (fixture)

from app.scheduling.solver import generate
from app.scheduling.validation import validate


def weekly_lectures(start, end, weeks, series=6, policy="exempt", holidays=()):
    """One cohort, `series` weekly lectures with their own lecturers, two pairs a day.

    Five weekdays x two pairs hold ten lessons a week, so six series fit only if
    every weekday is usable for the recurring patterns.
    """
    snapshot = sample_snapshot()
    snapshot.update(closures=[], overrides=[], external=[], pins=[],
                    holidays=[{"day": day} for day in holidays])
    snapshot["term"].update(starts_on=start, ends_on=end, holiday_policy=policy)
    snapshot["periods"] = [{"course_group_id": None, "starts_on": start, "ends_on": end}]
    snapshot["calendar"].update(teaching_weeks=weeks, ordinary_slots=2)
    snapshot["teachers"] = [{"id": t, "is_active": True} for t in range(1, series + 1)]
    snapshot["workloads"] = [
        {"id": c, "course_group_id": 1, "small_group_id": None, "lab_group_id": None,
         "subject_id": c, "teacher_id": c, "lesson_type": "lecture",
         "semester_hours": 2 * weeks, "equipment_ids": [], "preferred_daily_max": None}
        for c in range(1, series + 1)
    ]
    snapshot["occurrences"] = [{"id": c * 100 + i, "component_id": c, "ordinal": i}
                               for c in range(1, series + 1) for i in range(weeks)]
    return snapshot


@pytest.mark.parametrize("algorithm", ["cp_sat", "greedy_local"])
def test_term_starting_mid_week_keeps_every_weekday(algorithm):
    # 1 Sep 2027 is a Wednesday: week 1 has no Monday or Tuesday.
    snapshot = weekly_lectures("2027-09-01", "2027-09-17", 3)
    result = generate(snapshot, algorithm=algorithm, seconds=10)
    report = validate(snapshot, result["assignments"])
    assert not report["unplaced_occurrences"] and not report["issues"]
    weekdays = Counter(date.fromisoformat(a["day"]).weekday() for a in result["assignments"])
    assert weekdays[0] and weekdays[1]  # Monday and Tuesday are used in full weeks


@pytest.mark.parametrize("algorithm", ["cp_sat", "greedy_local"])
def test_moved_holiday_only_releases_its_own_week(algorithm):
    # With a non-exempt policy a holiday Monday cannot hold a lesson; the series
    # keeps Monday in the other weeks and that week's lesson moves within the week.
    snapshot = weekly_lectures("2026-09-07", "2026-09-25", 3, policy="strict",
                               holidays=["2026-09-14"])
    result = generate(snapshot, algorithm=algorithm, seconds=10)
    report = validate(snapshot, result["assignments"])
    assert not report["unplaced_occurrences"] and not report["issues"]
    days = {a["day"] for a in result["assignments"]}
    assert "2026-09-14" not in days and {"2026-09-07", "2026-09-21"} & days


def lesson(identifier, day, slot=1, room_id=1, cancelled=False):
    start, end = {1: ("09:30", "10:50"), 2: ("11:00", "12:20")}[slot]
    return {"occurrence_id": identifier, "day": day, "slot": slot, "starts_at": start,
            "ends_at": end, "room_id": room_id, "cancelled": cancelled}


def test_closure_over_a_holiday_does_not_block_the_cancelled_lesson():
    snapshot = sample_snapshot()
    snapshot["holidays"] = [{"day": "2026-09-08"}]
    snapshot["closures"] = [{"kind": "closure", "cohort_ids": [1],
                             "starts_on": "2026-09-07", "ends_on": "2026-09-11"}]
    snapshot["overrides"] = [{"occurrence_id": 2, "event_kind": "closure"}]
    assignments = [
        lesson(1, "2026-09-08", cancelled=True),   # holiday: no makeup needed
        lesson(2, "2026-09-14"),                    # closure makeup
        lesson(3, "2026-09-15", room_id=2),
        lesson(4, "2026-09-16", room_id=2),
    ]
    report = validate(snapshot, assignments)
    assert report["issues"] == [] and report["complete"]
    # A regular lesson inside the closure is still rejected.
    assignments[1] = lesson(2, "2026-09-09")
    assert {"occurrence_id": 2, "code": "teaching_closed"} in validate(snapshot, assignments)["issues"]


def test_pe_closure_makeups_may_exceed_two_lessons_a_week_on_separate_days():
    from test_physical_education import pe_snapshot

    snapshot = pe_snapshot()
    snapshot["closures"] = [{"kind": "closure", "cohort_ids": [1],
                             "starts_on": "2026-09-07", "ends_on": "2026-09-11"}]
    snapshot["overrides"] = [{"occurrence_id": i, "event_kind": "closure"} for i in (1, 2)]
    week_two = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    assignments = [lesson(i, day, room_id=None) for i, day in zip((3, 4, 1, 2), week_two, strict=True)]
    report = validate(snapshot, assignments)
    assert [i for i in report["issues"] if i.get("occurrence_id") in {1, 2, 3, 4}] == []
    # Two PE lessons of one cohort on the same day stay forbidden.
    assignments[3] = lesson(2, "2026-09-14", slot=2, room_id=None)
    codes = {i["code"] for i in validate(snapshot, assignments)["issues"]}
    assert "pe_same_day" in codes and "pe_weekly_frequency" not in codes


def test_catalog_level_issue_does_not_block_manual_moves(admin_client, campus):
    from test_workflow import detail, draft
    from test_workflow import generate as run_generation

    client = admin_client
    version = draft(client, campus)
    assert run_generation(client, version, campus)["status"] == "complete"
    # A first-year cohort without a PE workload: the draft reports pe_missing, which
    # no lesson move can cause or repair.
    campus["group"].admission_year = campus["term"].starts_on.year
    campus["db"].commit()
    current = detail(client, version)
    lesson = current["assignments"][0]
    response = client.put(
        f"/api/admin/schedule/versions/{version['id']}/assignments/{lesson['occurrence_id']}",
        json={"revision": current["version"]["revision"], "day": lesson["day"],
              "slot": lesson["slot"], "room_id": lesson["room_id"]},
    )
    assert response.status_code == 200, response.text
    assert {"code": "pe_missing", "course_group_id": campus["group"].id} in \
        response.json()["report"]["issues"]
