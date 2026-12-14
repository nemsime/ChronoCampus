import json
from collections import defaultdict
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import HASH, PASSWORD
from sqlalchemy import event, func, select

from app import demo, itte_demo
from app.db import models as m
from app.db.utc import utc_now
from app.demo_synthetic import load_fixture as load_synthetic
from app.demo_synthetic import populate_synthetic_demo
from app.itte_groups import load_fixture as load_itte
from app.jobs import models as jobs
from app.jobs.generation import execute_run


@pytest.fixture
def fast_demo_credentials(monkeypatch):
    monkeypatch.setattr(
        demo, "secrets", SimpleNamespace(token_urlsafe=lambda _: PASSWORD)
    )
    monkeypatch.setattr(demo, "password_hash", lambda _: HASH)


@pytest.fixture
def development_database(database, monkeypatch):
    """The test engine, answering SELECT DB_NAME() as the development database."""
    engine = database.get_bind()

    def development_name(connection, cursor, statement, parameters, context, many):
        if statement == "SELECT DB_NAME()":
            return "SELECT 'ChronoCampus_Development'", parameters
        return statement, parameters

    event.listen(engine, "before_cursor_execute", development_name, retval=True)
    monkeypatch.setattr(demo, "get_engine", lambda: engine)
    monkeypatch.setattr(itte_demo, "get_engine", lambda: engine)
    yield database
    event.remove(engine, "before_cursor_execute", development_name)


def count(database, model, *conditions):
    return database.scalar(select(func.count()).select_from(model).where(*conditions))


def test_split_sizes_subgroups_evenly():
    assert itte_demo.split(76, 3) == [26, 25, 25]
    assert itte_demo.split(31, 1) == [31]
    assert sum(itte_demo.split(59, 2)) == 59


def test_curriculum_fits_the_itte_groups_into_the_synthetic_rooms():
    synthetic, itte = load_synthetic(), load_itte()
    curriculum = itte_demo.itte_curriculum(synthetic, itte)
    students = {row["group_code"]: row["students"] for row in itte["groups"]}
    assert [row["group_code"] for row in curriculum["groups"]] == list(
        itte_demo.SYNTHETIC_COHORTS.values()
    )
    largest = defaultdict(int)
    for room in synthetic["rooms"]:
        largest[room["room_type"]] = max(largest[room["room_type"]], room["capacity"])
    widest = {
        kind: max(row["capacity"] for row in synthetic[kind])
        for kind in ("subgroups", "lab_groups")
    }
    for group in curriculum["groups"]:
        assert group["capacity"] == students[group["group_code"]]
        assert group["capacity"] <= largest["lecture_hall"]
        for kind, room in (("subgroups", "classroom"), ("lab_groups", "lab")):
            sizes = [
                row["capacity"]
                for row in curriculum[kind]
                if row["course_group_id"] == group["id"]
            ]
            before = [
                row for row in synthetic[kind] if row["course_group_id"] == group["id"]
            ]
            # Full-time groups: only as many subgroups as keep them no larger than
            # the synthetic ones. Part-time groups keep all of theirs.
            needed = len(before)
            if group["study_form"] == "present":
                needed = min(needed, -(-group["capacity"] // widest[kind]))
            assert len(sizes) == needed
            assert sum(sizes) == group["capacity"]
            assert max(sizes) - min(sizes) <= 1
            assert max(sizes) <= min(widest[kind], largest[room]), (
                group["group_code"],
                kind,
            )
    kept = {row["id"] for row in curriculum["groups"]}
    practicals = {row["id"] for row in curriculum["subgroups"]}
    labs = {row["id"] for row in curriculum["lab_groups"]}
    assert curriculum["series"]
    assert curriculum["series"] == [
        row
        for row in synthetic["series"]
        if row["course_group_id"] in kept
        and row["small_group_id"] in practicals | {None}
        and row["lab_group_id"] in labs | {None}
    ]
    lessons = {row["series_id"] for row in curriculum["lessons"]}
    assert lessons == {row["id"] for row in curriculum["series"]}
    assert {row["role"] for row in curriculum["users"]} == {"lecturer"}


def test_replace_demo_keeps_lecturers_and_generates_itte_timetables(
    client, development_database, fast_demo_credentials, tmp_path
):
    database = development_database
    demo_credentials = tmp_path / ".demo-credentials.json"
    synthetic_credentials = tmp_path / ".synthetic-demo-credentials.json"
    itte_credentials = tmp_path / ".itte-credentials.json"
    demo.seed_demo(demo_credentials)
    credentials = {}
    populate_synthetic_demo(
        database, load_synthetic(), credentials, publish_reference=True
    )
    database.commit()
    synthetic_credentials.write_text(json.dumps(credentials), encoding="utf-8")
    assert count(database, m.ScheduleVersion) > 0

    # A student who registered on their own, and a demo student's sign-in and note.
    cohort = database.scalar(
        select(m.CourseGroup).where(m.CourseGroup.group_code == "SYN-CS-Y1")
    )
    registered = m.Account(
        email="registered.student@university.invalid",
        password_hash=HASH,
        display_name="Registered student",
        role="student",
        is_active=True,
        must_change_password=False,
        course_group_id=cohort.id,
    )
    database.add(registered)
    seeded = database.scalar(
        select(m.Account).where(
            m.Account.role == "student", m.Account.course_group_id == cohort.id
        )
    )
    occurrence = database.scalar(
        select(m.Occurrence.id)
        .join(m.Workload, m.Occurrence.component_id == m.Workload.id)
        .where(m.Workload.course_group_id == cohort.id)
        .limit(1)
    )
    database.add_all(
        [
            m.UserSession(
                user_id=seeded.id,
                session_token="demo-session",
                expires_at=utc_now() + timedelta(days=1),
            ),
            m.Note(
                user_id=seeded.id, occurrence_id=occurrence, content="Bring a laptop"
            ),
        ]
    )
    database.commit()
    lecturers = count(database, m.Account, m.Account.role == "lecturer")
    seeded_students = count(
        database,
        m.Account,
        m.Account.role == "student",
        m.Account.email.like("%@example.invalid"),
    )

    # A timetable of a demo cohort still being generated blocks the replacement.
    version = database.scalar(select(m.ScheduleVersion).limit(1))
    job = jobs.BackgroundJob(kind="generation")
    database.add(job)
    database.flush()
    database.add(jobs.ActiveGeneration(version_id=version.id, job_id=job.id))
    database.commit()
    with pytest.raises(RuntimeError, match="being generated"):
        itte_demo.seed_itte_demo(
            demo_credentials, synthetic_credentials, itte_credentials
        )
    database.execute(
        jobs.ActiveGeneration.__table__.delete().where(
            jobs.ActiveGeneration.version_id == version.id
        )
    )
    database.commit()
    assert json.loads(synthetic_credentials.read_text(encoding="utf-8")) == credentials
    assert not itte_credentials.exists()

    summary = itte_demo.seed_itte_demo(
        demo_credentials, synthetic_credentials, itte_credentials
    )
    database.expire_all()

    assert summary["removed_student_accounts"] == seeded_students
    assert summary["itte_groups"]["created"] == 114
    assert summary["itte_students"] == {"created": 2592, "students": 2592}
    assert summary["groups_with_lessons"] == list(itte_demo.SYNTHETIC_COHORTS.values())
    assert summary["created_lecturers"] == 0
    assert database.scalars(select(m.Faculty.code)).all() == ["ՏՀՏԷ"]
    faculty = database.scalar(select(m.Faculty.id))
    assert count(database, m.CourseGroup) == 114
    for model in (
        m.ScheduleVersion,
        m.Assignment,
        m.PublishedGroup,
        m.UserSession,
        m.Note,
    ):
        assert count(database, model) == 0, model
    students = (m.Account.role == "student", m.Account.email.like("%@example.invalid"))
    assert count(database, m.Account, *students, ~m.Account.email.like("itte.%")) == 0
    assert (
        count(database, m.Account, *students, m.Account.course_group_id.is_not(None))
        == 2592
    )
    assert count(database, m.Building, m.Building.building_number == 90) == 0
    assert count(database, m.Room, m.Room.room_number.like("D0%")) == 0
    assert count(database, m.Equipment, m.Equipment.name.like("Demo %")) == 0
    assert count(database, m.Account, m.Account.role == "lecturer") == lecturers
    assert database.get(m.Account, registered.id).course_group_id is None
    assert set(
        database.scalars(select(m.Account.faculty_id).where(m.Account.role == "dean"))
    ) == {None, faculty}

    groups = {
        group.group_code: group
        for group in database.scalars(
            select(m.CourseGroup).where(
                m.CourseGroup.group_code.in_(summary["groups_with_lessons"])
            )
        )
    }
    loaded = set(database.scalars(select(m.Workload.course_group_id).distinct()))
    assert loaded == {group.id for group in groups.values()}
    for group in groups.values():
        practicals = database.scalars(
            select(m.SmallGroup.capacity).where(
                m.SmallGroup.course_group_id == group.id
            )
        ).all()
        assert sum(practicals) == group.capacity

    for path in (demo_credentials, synthetic_credentials):
        roles = {
            row["role"] for row in json.loads(path.read_text(encoding="utf-8")).values()
        }
        assert "student" not in roles and roles, path
    created = json.loads(itte_credentials.read_text(encoding="utf-8"))
    assert len(created) == 2592
    assert {row["role"] for row in created.values()} == {"student"}

    again = itte_demo.seed_itte_demo(
        demo_credentials, synthetic_credentials, itte_credentials
    )
    assert again["removed"] == {}
    assert again["removed_student_accounts"] == 0
    assert again["itte_groups"]["created"] == 0
    assert again["itte_students"]["created"] == 0
    assert json.loads(itte_credentials.read_text(encoding="utf-8")) == created
    assert again["workloads"] == summary["workloads"]
    database.expire_all()
    assert count(database, m.Workload) == summary["workloads"]

    response = client.post(
        "/api/auth/login", json={"email": "admin@example.invalid", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    client.headers["x-csrf-token"] = response.json()["csrf_token"]
    for term_id in summary["terms"].values():
        database.get(m.Term, term_id).search_seconds = 60
    database.commit()
    for form, cohorts in (("present", 8), ("remote", 4)):
        cohort_ids = [
            group.id
            for group in groups.values()
            if database.get(m.Major, group.major_id).study_form == form
        ]
        assert len(cohort_ids) == cohorts
        response = client.post(
            "/api/admin/schedule/versions",
            json={
                "name": f"ITTE {form}",
                "term_id": summary["terms"][form],
                "cohort_ids": cohort_ids,
            },
        )
        assert response.status_code == 201, response.text
        version = response.json()
        response = client.post(
            f"/api/admin/schedule/versions/{version['id']}/generate",
            json={"revision": version["revision"]},
        )
        assert response.status_code == 202, response.text
        run_id = database.scalar(
            select(m.GenerationRun.id).where(
                m.GenerationRun.version_id == version["id"]
            )
        )
        execute_run(database.get_bind(), run_id)
        database.expire_all()
        run = client.get(f"/api/admin/schedule/runs/{run_id}").json()
        assert run["status"] == "complete", (form, run["status"], run["summary"])
        detail = client.get(f"/api/admin/schedule/versions/{version['id']}").json()
        assert detail["report"]["complete"], detail["report"]


def test_replace_demo_refuses_other_databases(monkeypatch, tmp_path):
    session = Mock()
    session.scalar.return_value = "ChronoCampus"
    manager = Mock()
    manager.__enter__ = Mock(return_value=session)
    manager.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(itte_demo, "Session", lambda *args, **kwargs: manager)
    monkeypatch.setattr(itte_demo, "get_engine", lambda: None)
    credentials = tmp_path / ".itte-credentials.json"
    with pytest.raises(RuntimeError, match="isolated"):
        itte_demo.seed_itte_demo(
            tmp_path / ".demo-credentials.json",
            tmp_path / ".synthetic-demo-credentials.json",
            credentials,
        )
    session.commit.assert_not_called()
    assert not credentials.exists()
