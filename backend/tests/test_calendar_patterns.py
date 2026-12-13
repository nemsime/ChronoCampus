from datetime import date

import pytest
from test_logic_regressions import lesson, weekly_lectures
from test_template import identity

from app.calendar.rules import teaching_dates
from app.scheduling.solver import generate
from app.scheduling.template import derive_template, expand_template
from app.scheduling.validation import validate

ODD = ["2026-09-01", "2026-09-29"]
EVEN = ["2026-09-08", "2026-09-22", "2026-10-06"]


def tuesdays(weeks, pattern, first_week="odd"):
    # Week one starts midweek. Exam week three must not shift parity afterwards.
    snapshot = weekly_lectures("2026-09-01", "2026-10-09", weeks, series=1)
    snapshot["calendar"]["weekdays"] = [1]
    snapshot["term"].update(
        week_pattern=pattern,
        first_week=first_week,
        exam_weeks=[{"starts_on": "2026-09-14", "ends_on": "2026-09-18"}],
    )
    return snapshot


def template(snapshot, assignments):
    term, holidays = snapshot["term"], snapshot["holidays"]
    config = {**snapshot["calendar"], "periods": snapshot["periods"]}
    rows = [dict(row, course_group_id=1, component_id=1) for row in assignments]
    derived = derive_template(rows, term, holidays, config)
    assert identity(expand_template(derived, term, holidays, config)) == identity(rows)
    assert not derived["irregular"]
    return {r["parity"]: r["slot"] for r in derived["template_rows"]}


@pytest.mark.parametrize("algorithm", ["greedy_local", "cp_sat"])
@pytest.mark.parametrize("first,dates,kind", [
    ("odd", ODD, "numerator"),
    ("even", EVEN, "denominator"),
])
def test_every_other_excludes_exams_and_keeps_holidays(algorithm, first, dates, kind):
    snapshot = tuesdays(len(dates), "every_other", first)
    snapshot["holidays"] = [{"day": dates[-1]}]
    result = generate(snapshot, algorithm=algorithm, seconds=3)
    assert result["report"]["complete"], result
    rows = sorted(result["assignments"], key=lambda row: row["day"])
    assert [row["day"] for row in rows] == dates
    assert [row["day"] for row in rows if row["cancelled"]] == [dates[-1]]
    assert template(snapshot, rows) == {kind: rows[0]["slot"]}


@pytest.mark.parametrize("algorithm", ["greedy_local", "cp_sat"])
def test_alternating_uses_independent_slots_and_preserves_ordinals(algorithm):
    dates = sorted(ODD + EVEN)
    snapshot = tuesdays(len(dates), "alternating")
    snapshot["availability"] = [
        dict(teacher_id=1, room_id=None, starts_on=dates[0], ends_on=dates[-1],
             weekday=1, kind="unavailable", parity=kind, from_time=start, until_time=end)
        for kind, start, end in [
            ("numerator", "11:00", "12:20"),
            ("denominator", "09:30", "10:50"),
        ]
    ]
    result = generate(snapshot, algorithm=algorithm, seconds=3)
    assert result["report"]["complete"], result
    rows = sorted(result["assignments"], key=lambda row: row["occurrence_id"])
    assert [row["day"] for row in rows] == dates
    assert [row["slot"] for row in rows] == [1, 2, 2, 1, 2]
    assert template(snapshot, rows) == {"numerator": 1, "denominator": 2}


def test_alternating_keeps_two_templates_even_when_slots_coincide():
    snapshot = tuesdays(5, "alternating")
    rows = [lesson(100 + i, day) for i, day in enumerate(sorted(ODD + EVEN))]
    assert template(snapshot, rows) == {"numerator": 1, "denominator": 1}


def test_validator_rejects_inactive_and_exam_days_including_boundaries():
    snapshot = tuesdays(2, "every_other")
    snapshot["calendar"]["weekdays"] = [0, 1, 2, 3, 4]
    dates = teaching_dates(snapshot, 1)
    assert date(2026, 9, 1) in dates and date(2026, 10, 2) in dates
    for day in ("2026-09-08", "2026-09-14", "2026-09-15", "2026-09-18"):
        report = validate(snapshot, [lesson(100, day)])
        assert {"occurrence_id": 100, "code": "outside_teaching_period"} in report["issues"]


def test_weekly_retains_all_non_exam_weeks():
    snapshot = tuesdays(5, "every")
    assert [str(day) for day in teaching_dates(snapshot, 1)] == sorted(ODD + EVEN)
