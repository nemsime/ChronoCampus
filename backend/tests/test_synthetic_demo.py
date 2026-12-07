import re
from collections import Counter, defaultdict
from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest
from conftest import HASH, PASSWORD
from sqlalchemy import func, select

from app import demo
from app.calendar.rules import week_index
from app.db import models as m
from app.demo_synthetic import load_fixture, populate_synthetic_demo
from app.jobs.generation import execute_run


@pytest.fixture
def fast_demo_credentials(monkeypatch):
    # Reuse the suite's valid test password so hashing demo users does not
    # dominate this round trip. Sign-in still uses the emitted seed credentials.
    monkeypatch.setattr(demo, "secrets", SimpleNamespace(token_urlsafe=lambda _: PASSWORD))
    monkeypatch.setattr(demo, "password_hash", lambda _: HASH)


def test_reference_schedule_covers_all_weeks_and_only_cancels_independence_day():
    fixture = load_fixture()
    start, end = date(2026, 9, 1), date(2026, 12, 25)
    first_monday = date(2026, 8, 31)
    independence_day = date(2026, 9, 21)
    assert fixture["term"]["starts_on"] == start.isoformat()
    assert fixture["term"]["ends_on"] == end.isoformat()
    assert fixture["term"]["teaching_weeks"] == 17
    assert set(fixture["term"]["holidays"]) == {independence_day.isoformat()}

    taught_weeks = defaultdict(set)
    series = {row["id"]: row for row in fixture["series"]}
    actual = Counter()
    for lesson in fixture["lessons"]:
        day = date.fromisoformat(lesson["day"])
        pattern = series[lesson["series_id"]]
        actual[pattern["id"], day, lesson["cancelled"]] += 1
        if not lesson["cancelled"]:
            taught_weeks[pattern["course_group_id"]].add((day - first_monday).days // 7)

    expected = Counter()
    for week in range(17):
        parity = "numerator" if week % 2 == 0 else "denominator"
        for pattern in series.values():
            if pattern["parity"] in {"both", parity}:
                day = first_monday + timedelta(weeks=week, days=pattern["weekday"])
                if day >= start:
                    expected[pattern["id"], day, day == independence_day] += 1
    assert actual == expected
    assert taught_weeks == {group["id"]: set(range(17)) for group in fixture["groups"]}


def test_synthetic_demo_generates_both_timetables(client, database, fast_demo_credentials):
    fixture = load_fixture()
    credentials = {}
    summary = populate_synthetic_demo(database, fixture, credentials)
    database.commit()

    assert summary["created_accounts"] == 870
    assert Counter(row["role"] for row in credentials.values()) == {
        "student": 840, "lecturer": 26, "dean": 2, "admin": 2,
    }
    assert {row["name"] for row in credentials.values()} == {
        row["display_name"] for row in fixture["users"]
    }
    assert database.scalar(select(func.count()).select_from(m.ScheduleVersion)) == 0
    assert database.scalar(select(func.count()).select_from(m.Assignment)) == 0

    first_passwords = credentials.copy()
    again = populate_synthetic_demo(database, fixture, credentials)
    database.commit()
    assert again["created_accounts"] == 0
    assert credentials == first_passwords
    assert database.scalar(select(func.count()).select_from(m.Account)) == 871

    email = next(email for email, record in credentials.items() if record["role"] == "admin")
    password = credentials[email]["password"]
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    client.headers["x-csrf-token"] = response.json()["csrf_token"]

    cohorts = {
        group.group_code: group.id for group in database.scalars(select(m.CourseGroup))
    }
    lecturers = {
        account.display_name: account.id
        for account in database.scalars(select(m.Account).where(m.Account.role == "lecturer"))
    }
    components = list(database.scalars(select(m.Workload)))
    for course in fixture["groups"]:
        key = cohorts[course["group_code"]]
        loads = [row for row in components if row.course_group_id == key]
        pe = [row for row in loads if row.lesson_type == "pe"]
        assert len(pe) == (1 if course["year"] <= 2 else 0)
        if pe:
            assert pe[0].teacher_id is None and pe[0].semester_hours == 68
        hands_on = [row for row in loads if row.lesson_type in {"practical", "lab"}]
        assert {row.lesson_type for row in hands_on} == {"practical", "lab"}
        reference = next(
            row for row in fixture["series"]
            if row["course_group_id"] == course["id"] and row["lesson_type"] == "lab"
        )
        teacher = next(row for row in fixture["teachers"] if row["id"] == reference["teacher_id"])
        assert {row.teacher_id for row in hands_on} == {lecturers[teacher["display_name"]]}
        assert database.scalar(select(func.count()).select_from(m.Account).where(
            m.Account.course_group_id == key
        )) == course["capacity"]

    for term_id in summary["terms"].values():
        database.get(m.Term, term_id).search_seconds = 22
    database.commit()

    total_assignments = 0
    for form, cohort_count in (("present", 8), ("remote", 5)):
        group_ids = [
            cohorts[row["group_code"]] for row in fixture["groups"] if row["study_form"] == form
        ]
        assert len(group_ids) == cohort_count
        term_id = summary["terms"][form]
        response = client.post("/api/admin/schedule/versions", json={
            "name": f"Synthetic {form}",
            "term_id": term_id,
            "cohort_ids": group_ids,
        })
        assert response.status_code == 201, response.text
        version = response.json()
        response = client.post(f"/api/admin/schedule/versions/{version['id']}/generate", json={
            "revision": version["revision"],
        })
        assert response.status_code == 202, response.text
        run_id = database.scalar(select(m.GenerationRun.id).where(
            m.GenerationRun.version_id == version["id"]
        ))
        execute_run(database.get_bind(), run_id)
        database.expire_all()

        run = client.get(f"/api/admin/schedule/runs/{run_id}").json()
        assert run["status"] == "complete", (form, run["status"], run["summary"], run["result"])
        response = client.get(f"/api/admin/schedule/versions/{version['id']}")
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["report"]["complete"], detail["report"]

        assignments = database.execute(
            select(m.Assignment, m.Workload)
            .join(m.Occurrence, m.Assignment.occurrence_id == m.Occurrence.id)
            .join(m.Workload, m.Occurrence.component_id == m.Workload.id)
            .where(m.Assignment.version_id == version["id"])
        ).all()
        assert len(assignments) == (
            sum(row.semester_hours for row in components if row.term_id == term_id) // 2
        )
        total_assignments += len(assignments)
        pe_weeks = defaultdict(list)
        taught_weeks = defaultdict(set)
        hands_on_slots = defaultdict(list)
        start = date.fromisoformat(fixture["term"]["starts_on"])
        for assignment, workload in assignments:
            week = week_index(start, assignment.day)
            if not assignment.cancelled:
                taught_weeks[workload.course_group_id].add(week)
            if workload.lesson_type == "pe":
                assert assignment.room_id is None
                pe_weeks[(workload.course_group_id, week)].append(assignment.day)
            elif workload.lesson_type in {"practical", "lab"}:
                assert assignment.room_id is not None
                if not assignment.cancelled:
                    hands_on_slots[(workload.course_group_id, week)].append(
                        (assignment.day, assignment.slot)
                    )
            else:
                assert assignment.room_id is not None
        eligible = {cohorts[row["group_code"]] for row in fixture["groups"]
                    if row["study_form"] == form and row["year"] <= 2}
        assert pe_weeks.keys() == {
            (group, week) for group in eligible for week in range(17)
        }
        assert all(len(days) == len(set(days)) == 2 for days in pe_weeks.values())
        assert all(len(slots) == len(set(slots)) for slots in hands_on_slots.values())
        assert taught_weeks == {group: set(range(17)) for group in group_ids}

    assert total_assignments == 2599


@pytest.mark.parametrize(("form", "year", "stage"), [
    ("present", 1, "draft"),
    ("remote", 2, "draft"),
    ("present", 1, "publication"),
])
def test_synthetic_demo_reports_missing_pe(
    admin_client, database, fast_demo_credentials, form, year, stage,
):
    fixture = load_fixture()
    summary = populate_synthetic_demo(database, fixture, {})
    group_code = next(
        group["group_code"] for group in fixture["groups"]
        if group["study_form"] == form and group["year"] == year
    )
    group = database.scalars(select(m.CourseGroup).where(
        m.CourseGroup.group_code == group_code
    )).one()
    group_id = group.id
    admission_year = group.admission_year
    term_id = summary["terms"][form]
    pe = database.scalars(select(m.Workload).where(
        m.Workload.term_id == term_id,
        m.Workload.course_group_id == group_id,
        m.Workload.lesson_type == "pe",
    )).one()
    database.delete(pe)
    database.get(m.Term, term_id).search_seconds = 6
    database.commit()

    response = admin_client.post("/api/admin/schedule/versions", json={
        "name": "Synthetic cohort with missing Physical Education",
        "term_id": term_id,
        "cohort_ids": [group_id],
    })
    assert response.status_code == 201, response.text
    version = response.json()
    path = f"/api/admin/schedule/versions/{version['id']}"
    expected_issue = {"code": "pe_missing", "course_group_id": group_id}
    if stage == "draft":
        response = admin_client.get(path)
        assert response.status_code == 200, response.text
        assert expected_issue in response.json()["report"]["issues"]
        return

    # Generate under an older cohort year to reproduce an otherwise complete draft
    # that becomes ineligible for publication when the catalog year is corrected.
    group.admission_year = admission_year - 2
    database.commit()
    response = admin_client.post(f"{path}/generate", json={
        "revision": version["revision"], "algorithm": "greedy_local",
    })
    assert response.status_code == 202, response.text
    execute_run(database.get_bind(), response.json()["id"])
    group.admission_year = admission_year
    database.commit()

    response = admin_client.get(path)
    assert response.status_code == 200, response.text
    report = response.json()["report"]
    assert report["unplaced_occurrences"] == [], report
    response = admin_client.post(f"{path}/publish", json={
        "revision": response.json()["version"]["revision"],
    })
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["report"]["issues"] == [expected_issue]


def test_reseeding_expands_existing_demo_without_replacing_publications(
    database, fast_demo_credentials,
):
    legacy = load_fixture()
    legacy["users"] = [row for row in legacy["users"] if row["id"] <= 524]
    members = [row for row in legacy["users"] if row["role"] == "student"]
    for table, membership in (
        ("groups", "course_group_id"), ("subgroups", "small_group_id"), ("lab_groups", "lab_group_id"),
    ):
        sizes = Counter(row[membership] for row in members)
        for row in legacy[table]:
            row["capacity"] = sizes[row["id"]]
    legacy["rooms"][0]["capacity"] = 16

    credentials = {}
    first = populate_synthetic_demo(database, legacy, credentials, publish_reference=True)
    database.commit()
    original_credentials = credentials.copy()
    assert first["created_accounts"] == 524
    assert len(first["published_versions"]) == 2

    expanded = populate_synthetic_demo(database, load_fixture(), credentials, publish_reference=True)
    database.commit()
    assert expanded["created_accounts"] == 346
    assert expanded["published_versions"] == first["published_versions"]
    assert all(credentials[email] == value for email, value in original_credentials.items())
    assert database.scalar(select(func.count()).select_from(m.Assignment)) == 2599

    assert database.scalar(select(m.CourseGroup.capacity).where(m.CourseGroup.group_code == "SYN-CS-Y1")) == 112
    for model, membership in (
        (m.CourseGroup, m.Account.course_group_id),
        (m.SmallGroup, m.Account.small_group_id),
        (m.LabGroup, m.Account.lab_group_id),
    ):
        capacity_and_enrollment = database.execute(
            select(model.capacity, func.count(m.Account.id)).join(
                m.Account, (membership == model.id) & (m.Account.role == "student")
            ).group_by(model.id, model.capacity)
        ).all()
        assert sum(enrolled for _, enrolled in capacity_and_enrollment) == 840
        assert all(capacity == enrolled for capacity, enrolled in capacity_and_enrollment)
    room_capacity, equipment_count = database.execute(
        select(m.Room.capacity, m.RoomEquipment.quantity)
        .join(m.RoomEquipment).where(m.Room.room_number == "SYN-R01")
    ).one()
    assert room_capacity == equipment_count == 28


@pytest.mark.parametrize("publish_reference", [True, False])
def test_reseeding_corrects_old_demo_holiday_without_moving_published_lessons(
    database, fast_demo_credentials, publish_reference,
):
    legacy = load_fixture()
    old_closure = date(2026, 10, 14)
    new_holiday = date(2026, 9, 21)
    legacy["term"]["holidays"] = [old_closure.isoformat()]
    for lesson in legacy["lessons"]:
        lesson["cancelled"] = lesson["day"] == old_closure.isoformat()
    original = populate_synthetic_demo(database, legacy, {}, publish_reference=True)
    database.commit()

    def placements():
        return {
            (row.id, row.version_id, row.occurrence_id, row.day, row.slot,
             row.starts_at, row.ends_at, row.room_id): row.cancelled
            for row in database.scalars(select(m.Assignment))
        }

    before = placements()
    assert {key[3] for key, cancelled in before.items() if cancelled} == {old_closure}

    for _ in range(2):
        populate_synthetic_demo(database, load_fixture(), {}, publish_reference=publish_reference)
        database.commit()

    after = placements()
    assert after == {key: key[3] == new_holiday for key in before}
    assert {(row.day, row.name) for row in database.scalars(select(m.Holiday))} == {
        (new_holiday, "Անկախության տոն"),
    }
    assert {row.version_id for row in database.scalars(select(m.PublishedGroup))} == set(
        original["published_versions"].values()
    )
    reports = [version.report for version in database.scalars(select(m.ScheduleVersion))]
    assert len(reports) == 2 and all(report["complete"] for report in reports)
    assert sum(hours["cancelled_hours"] for report in reports for hours in report["hours"]) == 38


def test_reseeding_preserves_old_calendar_when_a_custom_schedule_uses_it(database, fast_demo_credentials):
    legacy = load_fixture()
    old_closure = date(2026, 10, 14)
    legacy["term"]["holidays"] = [old_closure.isoformat()]
    summary = populate_synthetic_demo(database, legacy, {})
    custom = m.ScheduleVersion(term_id=summary["terms"]["present"], name="Custom draft", cohort_ids=[])
    database.add(custom)
    database.commit()

    with pytest.raises(RuntimeError, match="the term has custom schedules"):
        populate_synthetic_demo(database, load_fixture(), {})
    database.rollback()

    assert {row.day for row in database.scalars(select(m.Holiday))} == {old_closure}
    assert database.get(m.ScheduleVersion, custom.id).name == "Custom draft"


@pytest.mark.parametrize(("publish_reference", "legacy_holiday"), [(True, False), (False, True)])
def test_reseeding_adds_partial_week_without_moving_published_lessons(
    database, fast_demo_credentials, publish_reference, legacy_holiday,
):
    fixture = load_fixture()
    legacy_start = date(2026, 9, 7)
    legacy_lessons = [row for row in fixture["lessons"] if row["day"] >= legacy_start.isoformat()]
    legacy_counts = Counter(row["series_id"] for row in legacy_lessons)
    legacy = {
        **fixture,
        "term": {**fixture["term"], "starts_on": legacy_start.isoformat(), "teaching_weeks": 16},
        "lessons": legacy_lessons,
        "series": [{**row, "semester_hours": 2 * legacy_counts[row["id"]]} for row in fixture["series"]],
    }
    if legacy_holiday:
        closure = "2026-10-14"
        legacy["term"]["holidays"] = [closure]
        legacy["lessons"] = [{**row, "cancelled": row["day"] == closure} for row in legacy_lessons]
    original = populate_synthetic_demo(database, legacy, {}, publish_reference=True)
    database.commit()

    def placements():
        return {
            row.id: (row.version_id, row.occurrence_id, row.day, row.slot,
                     row.starts_at, row.ends_at, row.room_id, row.cancelled)
            for row in database.scalars(select(m.Assignment))
        }

    before = placements()
    assert len(before) == 2464
    for _ in range(2):
        populate_synthetic_demo(database, fixture, {}, publish_reference=publish_reference)
        database.commit()

    after = placements()
    assert {key: value for key, value in after.items() if value[2] >= legacy_start} == {
        key: (*value[:-1], value[2] == date(2026, 9, 21)) for key, value in before.items()
    }
    assert {value[2] for value in after.values() if value[2] < legacy_start} == {
        date(2026, 9, day) for day in range(1, 5)
    }
    assert len(after) == len(fixture["lessons"])
    assert {term.starts_on for term in database.scalars(select(m.Term))} == {date(2026, 9, 1)}
    assert [period.starts_on for period in database.scalars(select(m.TeachingPeriod))] == [date(2026, 9, 1)] * 2
    versions = {version.id: version for version in database.scalars(select(m.ScheduleVersion))}
    assert set(versions) == set(original["published_versions"].values())
    assert all(version.report["complete"] and version.configuration["term"]["starts_on"] == "2026-09-01"
               for version in versions.values())


@pytest.mark.parametrize("preexisting_rooms", [0, 1, 2])
def test_reference_publication_matches_fixture_on_separate_local_databases(
    database, client, fast_demo_credentials, preexisting_rooms,
):
    # Different installations may have different catalog primary keys.
    building = m.Building(building_number=1)
    database.add(building)
    database.flush()
    database.add_all(
        m.Room(
            building_id=building.id, room_number=f"LOCAL-{index}", floor_number=1,
            room_on_floor=index, capacity=10, room_type="classroom",
        )
        for index in range(1, preexisting_rooms + 1)
    )
    database.commit()
    fixture = load_fixture()
    credentials = {}
    first = populate_synthetic_demo(database, fixture, credentials, publish_reference=True)
    database.commit()
    again = populate_synthetic_demo(database, fixture, credentials, publish_reference=True)
    database.commit()

    versions = first["published_versions"]
    assert versions.keys() == {"present", "remote"}
    assert again["published_versions"] == versions
    assert again["created_accounts"] == 0
    assert database.scalar(select(func.count()).select_from(m.ScheduleVersion)) == 2
    assert database.scalar(select(func.count()).select_from(m.PublishedGroup)) == 13

    stored = database.execute(
        select(
            m.CourseGroup.group_code, m.Assignment.day, m.Assignment.slot,
            m.Room.room_number, m.Workload.lesson_type, m.Assignment.cancelled,
            m.Assignment.starts_at, m.Assignment.ends_at,
        ).select_from(m.Assignment)
        .join(m.Occurrence, m.Assignment.occurrence_id == m.Occurrence.id)
        .join(m.Workload, m.Occurrence.component_id == m.Workload.id)
        .join(m.CourseGroup, m.Workload.course_group_id == m.CourseGroup.id)
        .outerjoin(m.Room, m.Assignment.room_id == m.Room.id)
    ).all()
    series = {row["id"]: row for row in fixture["series"]}
    groups = {row["id"]: row["group_code"] for row in fixture["groups"]}
    rooms = {row["id"]: row["room_number"] for row in fixture["rooms"]}
    pairs = {row["slot"]: row for row in fixture["pairs"]}
    expected = []
    for lesson in fixture["lessons"]:
        recurrence = series[lesson["series_id"]]
        pair = pairs[recurrence["slot"]]
        expected.append((
            groups[recurrence["course_group_id"]], date.fromisoformat(lesson["day"]),
            recurrence["slot"], rooms.get(recurrence["room_id"]),
            recurrence["lesson_type"], lesson["cancelled"],
            time.fromisoformat(pair["starts_at"]), time.fromisoformat(pair["ends_at"]),
        ))
    assert Counter(stored) == Counter(expected)

    email = "synthetic-admin-523@example.invalid"
    login = client.post("/api/auth/login", json={"email": email, "password": credentials[email]["password"]})
    assert login.status_code == 200, login.text
    response = client.get("/api/schedule/template")
    assert response.status_code == 200, response.text
    semesters = response.json()["semesters"]
    assert {semester["version_id"] for semester in semesters} == set(versions.values())
    notices = Counter(
        (item["group"], date.fromisoformat(item["day"]), item["slot"], item["room"], item["lesson_type"], True)
        for semester in semesters for item in semester["exceptions"]
        if item["reason"] == "holiday_cancelled" and not item.get("unresolved")
    )
    assert notices
    assert notices == Counter(row[:6] for row in expected if row[5])


def test_campus_copies_add_independent_faculties_rooms_and_workloads(
    database, fast_demo_credentials
):
    from app.demo_synthetic import scale_fixture

    fixture = load_fixture()
    scaled = scale_fixture(fixture, 3)
    assert len(scaled["groups"]) == 3 * len(fixture["groups"])
    assert len({row["group_code"] for row in scaled["groups"]}) == len(scaled["groups"])
    assert len({row["room_number"] for row in scaled["rooms"]}) == len(scaled["rooms"])
    # Copies get lecturers but no student accounts unless asked for.
    assert Counter(row["role"] for row in scaled["users"]
                   if row.get("copy"))["student"] == 0
    assert sum(row["role"] == "student" for row in scale_fixture(fixture, 2, students=True)["users"]) == 1680

    summary = populate_synthetic_demo(database, scaled, {})
    database.commit()
    assert summary["cohorts"] == 3 * len(fixture["groups"])
    count = lambda model: database.scalar(select(func.count()).select_from(model))  # noqa: E731
    assert count(m.Room) == 3 * len(fixture["rooms"])
    assert count(m.Faculty) == 6 and count(m.Building) == 3
    lecturers = list(database.scalars(select(m.Account).where(m.Account.role == "lecturer")))
    assert len(lecturers) == 3 * 26
    # Every copy's workloads use only its own lecturers and cohorts, in its own faculties.
    faculty_of = {group.id: database.get(m.Major, group.major_id).faculty_id
                  for group in database.scalars(select(m.CourseGroup))}
    code_of = {group.id: group.group_code for group in database.scalars(select(m.CourseGroup))}
    email_of = {account.id: account.email for account in lecturers}
    for workload in database.scalars(select(m.Workload)):
        suffix = re.search(r"-C(\d+)$", code_of[workload.course_group_id])
        copy = suffix.group(1) if suffix else "1"
        faculty = database.get(m.Faculty, faculty_of[workload.course_group_id])
        assert faculty.code.endswith(f"-C{copy}") == (copy != "1")
        if workload.teacher_id is not None:
            identifier = int(email_of[workload.teacher_id].split("-")[2].split("@")[0])
            assert identifier // 100_000 == int(copy) - 1
    assert count(m.Workload) == 3 * len({
        (row["course_group_id"], row["subject_id"], row["teacher_id"], row["lesson_type"],
         row["small_group_id"], row["lab_group_id"]) for row in fixture["series"]})
    # Seeding again changes nothing.
    assert populate_synthetic_demo(database, scaled, {})["created_accounts"] == 0
