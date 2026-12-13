from datetime import date

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from conftest import HASH
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from test_alignment_migrations import migration
from test_workflow import campus as campus
from test_workflow import detail, draft, generate, login, publish

from app.db import models as m
from app.scheduling.snapshot import build_snapshot, comparison_hash, record

URL = "/api/admin/academic-calendar/1"
DEFAULT = {
    "starts_on": "2026-09-07", "ends_on": "2026-09-18",
    "week_pattern": "every", "first_week": "odd",
    "holidays": [], "exam_weeks": [],
}
EXAM = {"starts_on": "2026-09-14", "ends_on": "2026-09-18"}
HOLIDAY = {"day": "2026-09-09", "name": "Համալսարանի օր"}


@pytest.mark.parametrize("role", [None, "student", "dean", "lecturer"])
def test_calendar_is_admin_only(client, campus, role):
    if role:
        if role == "dean":
            campus["db"].add(m.Account(
                email="dean@example.invalid", display_name="Dean", role=role,
                password_hash=HASH, must_change_password=False,
            ))
            campus["db"].commit()
        login(client, ("teacher" if role == "lecturer" else role) + "@example.invalid")
    status = 403 if role else 401
    assert client.get(URL).status_code == status
    assert client.put(URL, json=DEFAULT).status_code == status


def test_defaults_and_invalid_stored_value_keep_legacy_snapshot(admin_client, campus):
    db = campus["db"]
    version = db.get(m.ScheduleVersion, draft(admin_client, campus)["id"])
    initial = build_snapshot(db, version)
    assert initial["term"] == record(campus["term"])
    assert initial["calendar"] == record(campus["calendar"])
    assert admin_client.get(URL).json() == DEFAULT
    assert not db.scalar(select(m.SystemSetting))
    db.add(m.SystemSetting(key="academic_calendar.1", value='{"week_pattern":"monthly"}'))
    db.commit()
    assert admin_client.get(URL).json() == DEFAULT
    assert comparison_hash(build_snapshot(db, version)) == comparison_hash(initial)
    assert admin_client.get(URL + "0").status_code == 404
    assert admin_client.put(URL + "0", json=DEFAULT).status_code == 404


def test_round_trip_reuses_term_and_holidays_and_audits_changes(admin_client, campus):
    db = campus["db"]
    revision = db.get(m.DataRevision, 1).revision
    body = dict(DEFAULT, ends_on="2026-09-25", holidays=[HOLIDAY],
                exam_weeks=[EXAM], week_pattern="alternating")
    response = admin_client.put(URL, json=body)
    assert response.status_code == 200, response.text
    assert response.json() == admin_client.get(URL).json() == body
    assert db.get(m.DataRevision, 1).revision == revision + 1
    assert campus["term"].ends_on == date(2026, 9, 25)
    assert db.scalar(select(m.TeachingPeriod)).ends_on == campus["term"].ends_on
    assert db.scalar(select(m.Holiday)).name == HOLIDAY["name"]
    assert db.scalar(select(m.ExamWeek)).starts_on.isoformat() == EXAM["starts_on"]
    setting = db.get(m.SystemSetting, "academic_calendar.1")
    audit = db.scalars(select(m.AuditEvent).where(
        m.AuditEvent.action == "academic_calendar.updated")).one()
    assert setting.updated_by == audit.actor_id == 1 and setting.updated_at
    assert audit.entity_id == campus["term"].id
    for field in ("ends_on", "holidays", "week_pattern", "exam_weeks"):
        assert audit.changes[field] == {"before": DEFAULT[field], "after": body[field]}
    assert admin_client.put(URL, json=DEFAULT).json() == DEFAULT
    assert not db.scalar(select(m.Holiday))
    assert not db.scalar(select(m.ExamWeek))
    assert admin_client.get(URL).json() == DEFAULT


@pytest.mark.parametrize(("change", "code"), [
    ({"ends_on": "2026-09-01"}, "invalid_dates"),
    ({"ends_on": "2028-09-18"}, "invalid_dates"),
    ({"holidays": [dict(HOLIDAY, day="2026-09-01")]}, "outside_term"),
    ({"holidays": [HOLIDAY, HOLIDAY]}, "duplicate_holiday"),
    ({"holidays": [dict(HOLIDAY, name="  ")]}, None),
    ({"exam_weeks": [dict(EXAM, starts_on="2026-09-19")]}, "invalid_dates"),
    ({"exam_weeks": [dict(EXAM, ends_on="2026-09-19")]}, "outside_term"),
    ({"exam_weeks": [EXAM, dict(EXAM, ends_on="2026-09-15")]}, "overlapping_exam_weeks"),
    ({"exam_weeks": [dict(EXAM, starts_on=DEFAULT["starts_on"])]}, "no_teaching_dates"),
    ({"week_pattern": "monthly"}, None),
    ({"first_week": "even"}, "invalid_week_pattern"),
    ({"search_seconds": 3600}, None),
])
def test_rejected_changes_are_atomic(admin_client, campus, change, code):
    db = campus["db"]
    revision = db.get(m.DataRevision, 1).revision
    response = admin_client.put(URL, json={**DEFAULT, **change})
    assert response.status_code == 422, response.text
    if code:
        assert response.json()["detail"] == code
    assert admin_client.get(URL).json() == DEFAULT
    assert db.get(m.DataRevision, 1).revision == revision
    assert not db.scalar(select(m.AuditEvent).where(m.AuditEvent.action == "academic_calendar.updated"))


def test_group_periods_and_other_terms_are_preserved(admin_client, campus):
    db = campus["db"]
    other = m.Term(name="Other", academic_year="2026", starts_on=campus["term"].starts_on,
                   ends_on=campus["term"].ends_on, calendar_id=campus["calendar"].id)
    custom = m.TeachingPeriod(term_id=1, course_group_id=campus["group"].id,
                              starts_on=date(2026, 9, 8), ends_on=date(2026, 9, 16))
    db.add_all([other, custom])
    db.commit()
    bad = admin_client.put(URL, json=dict(DEFAULT, starts_on="2026-09-09"))
    assert bad.status_code == 422 and bad.json()["detail"] == "calendar_period_outside_term"
    body = dict(DEFAULT, week_pattern="every_other", first_week="even", holidays=[HOLIDAY])
    assert admin_client.put(URL, json=body).json() == body
    assert admin_client.get("/api/admin/academic-calendar/2").json() == DEFAULT
    assert custom.starts_on == date(2026, 9, 8)
    assert campus["calendar"].teaching_weeks == 2
    version = draft(admin_client, campus)
    assert generate(admin_client, version, campus)["status"] == "complete"
    rows = detail(admin_client, version)["assignments"]
    assert len(rows) == 4 and all("2026-09-14" <= r["day"] <= "2026-09-16" for r in rows)


def test_period_edits_refresh_the_terms_biweekly_count(admin_client, campus):
    db = campus["db"]
    body = dict(DEFAULT, ends_on="2026-10-16", week_pattern="every_other")
    assert admin_client.put(URL, json=body).json() == body
    version = db.get(m.ScheduleVersion, draft(admin_client, campus)["id"])
    assert build_snapshot(db, version)["calendar"]["teaching_weeks"] == 3
    period = db.scalar(select(m.TeachingPeriod))
    response = admin_client.put(f"/api/admin/catalog/periods/{period.id}", json={
        "term_id": 1, "starts_on": body["starts_on"], "ends_on": "2026-09-18",
    })
    assert response.status_code == 200, response.text
    assert build_snapshot(db, version)["calendar"]["teaching_weeks"] == 1
    assert campus["calendar"].teaching_weeks == 2
    latest = db.scalar(select(m.AuditEvent).where(
        m.AuditEvent.action == "academic_calendar.updated").order_by(m.AuditEvent.id.desc()))
    assert latest.changes["teaching_weeks"] == {"before": 3, "after": 1}
    assert admin_client.put(URL, json=body).json() == body
    assert build_snapshot(db, version)["calendar"]["teaching_weeks"] == 1


def test_exams_block_moves_and_publication_until_regenerated(admin_client, campus):
    version = draft(admin_client, campus)
    assert generate(admin_client, version, campus)["status"] == "complete"
    current = detail(admin_client, version)
    version = current["version"]
    row = current["assignments"][0]
    body = dict(DEFAULT, exam_weeks=[EXAM])
    assert admin_client.put(URL, json=body).json() == body
    path = f"/api/admin/schedule/versions/{version['id']}"
    revision = {"revision": version["revision"]}
    moved = admin_client.put(path + f"/assignments/{row['occurrence_id']}", json={
        **revision, "day": EXAM["starts_on"], "slot": 1, "room_id": row["room_id"],
    })
    assert moved.status_code == 409
    assert "outside_teaching_period" in {i["code"] for i in moved.json()["detail"]["issues"]}
    assert admin_client.post(path + "/publish", json=revision).status_code == 409
    assert generate(admin_client, version, campus)["status"] == "complete"
    changed = detail(admin_client, version)
    assert len(changed["assignments"]) == 4
    assert all(a["day"] < EXAM["starts_on"] for a in changed["assignments"])
    publish(admin_client, changed["version"])
    published = admin_client.get("/api/schedule").json()
    assert admin_client.put(URL, json=DEFAULT).json() == DEFAULT
    assert published == admin_client.get("/api/schedule").json()


def test_published_template_keeps_its_calendar(admin_client, campus):
    version = draft(admin_client, campus)
    assert generate(admin_client, version, campus)["status"] == "complete"
    publish(admin_client, detail(admin_client, version)["version"])
    endpoint = "/api/schedule/template"
    before = admin_client.get(endpoint).json()["semesters"]
    holiday = dict(HOLIDAY, day=admin_client.get("/api/schedule").json()[0]["day"])
    body = dict(DEFAULT, holidays=[holiday], ends_on="2026-09-25")
    assert admin_client.put(URL, json=body).json() == body
    assert admin_client.get(endpoint).json()["semesters"] == before


def test_holiday_edit_preserves_configured_week_count_and_audits_full_names(admin_client, campus):
    db = campus["db"]
    campus["calendar"].teaching_weeks = 16
    db.commit()
    body = dict(DEFAULT, holidays=[dict(HOLIDAY, name="Ա" * 150)])
    assert admin_client.put(URL, json=body).json() == body
    version = db.get(m.ScheduleVersion, draft(admin_client, campus)["id"])
    assert build_snapshot(db, version)["calendar"]["teaching_weeks"] == 16
    event = db.scalar(select(m.AuditEvent).where(m.AuditEvent.action == "academic_calendar.updated"))
    assert event.changes["holidays"]["after"] == body["holidays"]


def test_calendar_edits_respect_the_pe_groups_own_periods(admin_client, campus):
    db = campus["db"]
    campus["term"].holiday_policy = "strict"
    campus["group"].admission_year = 2026
    other = m.CourseGroup(major_id=campus["major"].id, group_code="T2", admission_year=2024, capacity=10)
    db.add(other)
    db.flush()
    db.add(m.TeachingPeriod(term_id=1, course_group_id=other.id,
                            starts_on=date(2026, 9, 11), ends_on=date(2026, 9, 18)))
    db.add(m.Workload(term_id=1, course_group_id=1, subject_id=campus["subject"].id,
                      lesson_type="pe", semester_hours=8, equipment_ids=[]))
    db.commit()
    body = dict(DEFAULT, week_pattern="alternating")
    assert admin_client.put(URL, json=body).json() == body
    holidays = [dict(HOLIDAY, day=f"2026-09-{i:02}") for i in range(7, 11)]
    response = admin_client.put(URL, json=dict(body, holidays=holidays))
    assert response.status_code == 422
    assert response.json()["detail"] == "pe_insufficient_teaching_weeks"


def test_catalog_cannot_strand_an_exam_or_holiday_outside_term(admin_client, campus):
    body = dict(DEFAULT, holidays=[HOLIDAY], exam_weeks=[EXAM])
    assert admin_client.put(URL, json=body).json() == body
    term = record(campus["term"])
    del term["id"]
    for change in ({"starts_on": "2026-09-10"}, {"ends_on": "2026-09-16"}):
        response = admin_client.put("/api/admin/catalog/terms/1", json={**term, **change})
        assert response.status_code == 422
        assert admin_client.get(URL).json() == body


def test_no_silent_reduction_of_pe_curriculum(admin_client, campus):
    db = campus["db"]
    campus["group"].admission_year = 2026
    db.add(m.Workload(term_id=1, course_group_id=1, subject_id=campus["subject"].id,
                      lesson_type="pe", semester_hours=8, equipment_ids=[]))
    db.commit()
    response = admin_client.put(URL, json=dict(DEFAULT, exam_weeks=[EXAM]))
    assert response.status_code == 422
    assert response.json()["detail"] == "pe_insufficient_teaching_weeks"
    assert admin_client.get(URL).json() == DEFAULT


def test_exam_week_migration():
    rev = migration("0014_academic_calendar")
    with (create_engine("sqlite://").begin() as conn,
          Operations.context(MigrationContext.configure(conn))):
        conn.execute(text("CREATE TABLE AcademicTerm (id INTEGER PRIMARY KEY)"))
        conn.execute(text("INSERT INTO AcademicTerm VALUES (1)"))
        rev.upgrade()
        assert inspect(conn).get_foreign_keys("ExamWeek")[0]["referred_table"] == "AcademicTerm"
        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO ExamWeek (term_id, starts_on, ends_on) "
                              "VALUES (1, '2026-12-18', '2026-12-14')"))
        rev.downgrade()
        assert not inspect(conn).has_table("ExamWeek")
        assert conn.scalar(text("SELECT id FROM AcademicTerm")) == 1
