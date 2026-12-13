import pytest
from conftest import HASH
from sqlalchemy import select
from test_student_roster import CSV_HEADER, login, roster_context  # noqa: F401

from app.accounts.roster_models import StudentRoster, StudentTransfer
from app.db.models import Account, AuditEvent, SmallGroup, SystemSetting


@pytest.fixture
def context(request):
    return request.getfixturevalue("roster_context")


DEFAULTS = {
    "grouping_mode": "auto",
    "subgroup_max_size": 3,
    "course_sizes": {},
    "transfers_enabled": True,
    "transfers_need_approval": True,
    "customized": False,
}


def _student(database, local_part, course_id, surname):
    from app.accounts.roster import confirm_enrollment, stage_enrollment

    account = Account(
        email=f"{local_part}@example.invalid",
        display_name=surname,
        role="student",
        password_hash=HASH,
        must_change_password=False,
        email_verified=True,
    )
    database.add(account)
    database.flush()
    stage_enrollment(
        database,
        account,
        course_group_id=course_id,
        surname=surname,
        given_name="Alex",
        patronymic=None,
    )
    confirm_enrollment(database, account)
    database.commit()
    return account


def _save(client, **values):
    body = {"grouping_mode": "auto", "subgroup_max_size": 3, **values}
    response = client.put("/api/student-roster/settings", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _placed_students(client, database, term_id, course_id, names):
    """Import in auto mode, so each listed student is confirmed on email match."""
    csv = "".join(f"C1,{name},Alex,,{name.lower()}@example.invalid\n" for name in names)
    result = client.post(
        "/api/student-roster/import",
        json={"term_id": term_id, "csv": CSV_HEADER + csv},
    )
    assert result.json()["imported"] == len(names), result.text
    students = [_student(database, name.lower(), course_id, name) for name in names]
    assert all(student.small_group_id is not None for student in students)
    return students


def test_settings_default_to_environment_and_only_admin_changes_them(context, database):
    client, _, (course_id, _) = context
    login(client, "dean1")
    assert client.get("/api/student-roster/settings").json() == DEFAULTS
    denied = client.put(
        "/api/student-roster/settings",
        json={"grouping_mode": "manual", "subgroup_max_size": 2},
    )
    assert denied.status_code == 403, denied.text

    login(client, "admin")
    for body in (
        {"grouping_mode": "random", "subgroup_max_size": 2},
        {"grouping_mode": "manual", "subgroup_max_size": 0},
        {"grouping_mode": "manual", "subgroup_max_size": 501},
        {"grouping_mode": "manual", "subgroup_max_size": 2, "extra": 1},
        {"grouping_mode": "manual", "subgroup_max_size": 2, "course_sizes": {"x": 2}},
        {
            "grouping_mode": "manual",
            "subgroup_max_size": 2,
            "course_sizes": {str(course_id): 0},
        },
    ):
        invalid = client.put("/api/student-roster/settings", json=body)
        assert invalid.status_code == 422, body
    unknown = client.put(
        "/api/student-roster/settings",
        json={
            "grouping_mode": "manual",
            "subgroup_max_size": 2,
            "course_sizes": {"9999": 2},
        },
    )
    assert unknown.status_code == 422
    assert unknown.json()["detail"] == "invalid_course_group"

    saved = _save(
        client,
        grouping_mode="manual",
        subgroup_max_size=2,
        course_sizes={str(course_id): 4},
        transfers_enabled=False,
        transfers_need_approval=False,
    )
    assert saved == {
        "grouping_mode": "manual",
        "subgroup_max_size": 2,
        "course_sizes": {str(course_id): 4},
        "transfers_enabled": False,
        "transfers_need_approval": False,
        "customized": True,
    }
    assert client.get("/api/student-roster/options").json()["grouping"] == saved
    event = database.scalar(
        select(AuditEvent).where(AuditEvent.action == "student_roster.settings_updated")
    )
    assert event is not None


def test_invalid_stored_values_fall_back_to_environment(context, database):
    client, _, _ = context
    database.add_all(
        [
            SystemSetting(key="student_grouping_mode", value='"random"'),
            SystemSetting(key="student_subgroup_max_size", value="not json"),
            SystemSetting(key="student_subgroup_course_sizes", value='{"1": -4}'),
            SystemSetting(key="student_transfers_enabled", value='"yes"'),
        ]
    )
    database.commit()
    login(client, "admin")
    assert client.get("/api/student-roster/settings").json() == DEFAULTS


def test_auto_mode_uses_saved_size_and_per_intake_override(context, database):
    client, term_id, (course_id, other_id) = context
    login(client, "admin")
    _save(client, subgroup_max_size=4, course_sizes={str(course_id): 2})
    result = client.post(
        "/api/student-roster/import",
        json={"term_id": term_id, "csv": CSV_HEADER + "C1,A,X,,\nC1,B,X,,\nC1,C,X,,\n"},
    )
    assert result.json()["imported"] == 3, result.text
    groups = database.scalars(
        select(SmallGroup).where(SmallGroup.course_group_id == course_id)
    ).all()
    assert [group.capacity for group in groups] == [2, 2]
    result = client.post(
        "/api/student-roster/import",
        json={"term_id": term_id, "csv": CSV_HEADER + "C2,A,X,,\nC2,B,X,,\nC2,C,X,,\n"},
    )
    assert result.json()["imported"] == 3, result.text
    groups = database.scalars(
        select(SmallGroup).where(SmallGroup.course_group_id == other_id)
    ).all()
    assert [group.capacity for group in groups] == [4]


def test_manual_mode_leaves_students_for_staff_to_place(context, database):
    client, term_id, (course_id, _) = context
    login(client, "admin")
    _save(client, grouping_mode="manual", subgroup_max_size=2)
    result = client.post(
        "/api/student-roster/import",
        json={
            "term_id": term_id,
            "csv": CSV_HEADER + "C1,Adams,Alex,,adams@example.invalid\n"
            "C1,Brown,Alex,,brown@example.invalid\n"
            "C1,Clark,Alex,,clark@example.invalid\n",
        },
    )
    assert result.json()["imported"] == 3, result.text
    assert database.scalars(select(SmallGroup)).all() == []
    assert {row.small_group_id for row in database.scalars(select(StudentRoster))} == {
        None
    }

    # A listed student with a matching email is not placed automatically.
    students = [
        _student(database, local_part, course_id, surname)
        for local_part, surname in (
            ("adams", "Adams"),
            ("brown", "Brown"),
            ("clark", "Clark"),
        )
    ]
    assert all(student.small_group_id is None for student in students)

    group = SmallGroup(course_group_id=course_id, label="Chosen", capacity=5)
    database.add(group)
    database.commit()
    # The administrator can place students too, not only the dean.
    pending = client.get("/api/student-roster/requests").json()["enrollments"]
    assert {row["id"] for row in pending} == {student.id for student in students}
    placed = client.post(
        f"/api/student-roster/enrollments/{students[0].id}",
        json={"small_group_id": group.id},
    )
    assert placed.status_code == 200, placed.text
    login(client, "dean1")
    placed = client.post(
        f"/api/student-roster/enrollments/{students[1].id}",
        json={"small_group_id": group.id},
    )
    assert placed.status_code == 200, placed.text
    for student in students[:2]:
        database.refresh(student)
        assert student.small_group_id == group.id
    # The saved size (2) caps the subgroup even though its capacity is 5.
    full = client.post(
        f"/api/student-roster/enrollments/{students[2].id}",
        json={"small_group_id": group.id},
    )
    assert full.status_code == 409
    assert full.json()["detail"] == "subgroup_full"
    rows = database.scalars(select(StudentRoster).order_by(StudentRoster.id)).all()
    assert [row.small_group_id for row in rows] == [group.id, group.id, None]


def test_staff_move_students_directly_and_see_the_board(context, database):
    client, term_id, (course_id, _) = context
    login(client, "admin")
    students = _placed_students(
        client, database, term_id, course_id, ["Adams", "Brown", "Clark", "Davis"]
    )
    groups = database.scalars(
        select(SmallGroup)
        .where(SmallGroup.course_group_id == course_id)
        .order_by(SmallGroup.id)
    ).all()
    first, second = groups
    mover = next(student for student in students if student.small_group_id == first.id)

    # A pending request is superseded by the staff placement.
    login(client, mover.email.split("@")[0])
    requested = client.post(
        "/api/student-groups/transfers",
        json={"small_group_id": second.id, "reason": "Schedule"},
    )
    assert requested.status_code == 200, requested.text

    login(client, "dean2")
    denied = client.post(
        f"/api/student-roster/students/{mover.id}/subgroup",
        json={"small_group_id": second.id},
    )
    assert denied.status_code == 403
    assert (
        client.get(f"/api/student-roster/courses/{course_id}/students").status_code
        == 403
    )

    login(client, "dean1")
    moved = client.post(
        f"/api/student-roster/students/{mover.id}/subgroup",
        json={"small_group_id": second.id},
    )
    assert moved.status_code == 200, moved.text
    database.refresh(mover)
    assert mover.small_group_id == second.id
    transfer = database.scalar(
        select(StudentTransfer).where(StudentTransfer.account_id == mover.id)
    )
    # The move fulfils the request for this very subgroup.
    assert transfer.status == "approved"
    moves = select(AuditEvent).where(AuditEvent.action == "student_group.moved")
    assert len(database.scalars(moves).all()) == 1
    same = client.post(
        f"/api/student-roster/students/{mover.id}/subgroup",
        json={"small_group_id": second.id},
    )
    assert same.status_code == 200, same.text
    assert len(database.scalars(moves).all()) == 1
    roster_row = database.scalar(
        select(StudentRoster).where(StudentRoster.email == mover.email)
    )
    assert roster_row.small_group_id == second.id

    board = client.get(f"/api/student-roster/courses/{course_id}/students").json()
    assert {row["id"]: row["small_group_id"] for row in board["students"]} == {
        student.id: database.get(Account, student.id).small_group_id
        for student in students
    }
    occupied = {group["id"]: group["occupied"] for group in board["subgroups"]}
    assert occupied == {first.id: 1, second.id: 3}
    assert {group["limit"] for group in board["subgroups"]} == {3}

    # The second subgroup is now at its 3-seat limit, so another move must fail.
    login(client, "admin")
    other = next(student for student in students if student.small_group_id == first.id)
    database.refresh(other)
    full = client.post(
        f"/api/student-roster/students/{other.id}/subgroup",
        json={"small_group_id": second.id},
    )
    assert full.status_code == 409
    assert full.json()["detail"] == "subgroup_full"
    wrong = client.post(
        f"/api/student-roster/students/{other.id}/subgroup",
        json={"small_group_id": 9999},
    )
    assert wrong.status_code == 400


def test_transfer_switches(context, database):
    client, term_id, (course_id, _) = context
    login(client, "admin")
    _save(client, subgroup_max_size=3)
    students = _placed_students(
        client, database, term_id, course_id, ["Adams", "Brown", "Clark", "Davis"]
    )
    first, second = database.scalars(
        select(SmallGroup)
        .where(SmallGroup.course_group_id == course_id)
        .order_by(SmallGroup.id)
    ).all()
    student = next(row for row in students if row.small_group_id == first.id)

    _save(client, subgroup_max_size=3, transfers_enabled=False)
    login(client, student.email.split("@")[0])
    assert client.get("/api/student-groups/me").json()["transfers_enabled"] is False
    blocked = client.post(
        "/api/student-groups/transfers",
        json={"small_group_id": second.id, "reason": "Schedule"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == "transfers_disabled"

    login(client, "admin")
    _save(client, subgroup_max_size=3, transfers_need_approval=False)
    login(client, student.email.split("@")[0])
    applied = client.post(
        "/api/student-groups/transfers",
        json={"small_group_id": second.id, "reason": "Schedule"},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "approved"
    database.refresh(student)
    assert student.small_group_id == second.id

    # With no free seat the request waits for the dean instead.
    login(client, "admin")
    _save(client, subgroup_max_size=1, transfers_need_approval=False)
    login(client, student.email.split("@")[0])
    waiting = client.post(
        "/api/student-groups/transfers",
        json={"small_group_id": first.id, "reason": "Back"},
    )
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()["status"] == "pending"
    database.refresh(student)
    assert student.small_group_id == second.id


def test_catalog_keeps_subgroups_with_students(context, database):
    client, term_id, (course_id, _) = context
    login(client, "admin")
    _placed_students(client, database, term_id, course_id, ["Adams", "Brown"])
    group = database.scalar(
        select(SmallGroup).where(SmallGroup.course_group_id == course_id)
    )
    shrink = client.put(
        f"/api/admin/catalog/subgroups/{group.id}",
        json={"course_group_id": course_id, "label": group.label, "capacity": 1},
    )
    assert shrink.status_code == 422, shrink.text
    assert shrink.json()["detail"] == "subgroup_below_members"
    rename = client.put(
        f"/api/admin/catalog/subgroups/{group.id}",
        json={"course_group_id": course_id, "label": "Renamed", "capacity": 2},
    )
    assert rename.status_code == 200, rename.text
    removed = client.delete(f"/api/admin/catalog/subgroups/{group.id}")
    assert removed.status_code == 409
    assert removed.json()["detail"] == "subgroup_has_students"
    empty = client.post(
        "/api/admin/catalog/subgroups",
        json={"course_group_id": course_id, "label": "Spare", "capacity": 2},
    )
    assert empty.status_code == 201, empty.text
    assert (
        client.delete(f"/api/admin/catalog/subgroups/{empty.json()['id']}").status_code
        == 204
    )


def test_auto_import_keeps_manual_placements(context, database):
    client, term_id, (course_id, _) = context
    login(client, "admin")
    _save(client, grouping_mode="manual", subgroup_max_size=3)
    client.post(
        "/api/student-roster/import",
        json={
            "term_id": term_id,
            "csv": CSV_HEADER + "C1,Adams,Alex,,adams@example.invalid\n"
            "C1,Brown,Alex,,brown@example.invalid\n",
        },
    )
    adams = _student(database, "adams", course_id, "Adams")
    first = SmallGroup(course_group_id=course_id, label="First", capacity=3)
    second = SmallGroup(course_group_id=course_id, label="Second", capacity=3)
    database.add_all([first, second])
    database.commit()
    # Alphabetically Adams belongs in the first subgroup; staff chose the second.
    placed = client.post(
        f"/api/student-roster/enrollments/{adams.id}",
        json={"small_group_id": second.id},
    )
    assert placed.status_code == 200, placed.text

    _save(client, grouping_mode="auto", subgroup_max_size=3)
    result = client.post(
        "/api/student-roster/import",
        json={"term_id": term_id, "csv": CSV_HEADER + "C1,Clark,Alex,,\n"},
    )
    assert result.json() == {"imported": 1, "errors": [], "warnings": []}
    database.refresh(adams)
    assert adams.small_group_id == second.id
    rows = {
        row.surname: row.small_group_id
        for row in database.scalars(select(StudentRoster))
    }
    assert rows == {"Adams": second.id, "Brown": first.id, "Clark": first.id}


def test_catalog_refuses_deleting_referenced_subgroup(context, database):
    from app.db.models import LabGroup

    client, _, (course_id, _) = context
    group = SmallGroup(course_group_id=course_id, label="Labs", capacity=3)
    database.add(group)
    database.flush()
    database.add(LabGroup(small_group_id=group.id, label="Lab", capacity=3))
    database.commit()
    login(client, "admin")
    removed = client.delete(f"/api/admin/catalog/subgroups/{group.id}")
    assert removed.status_code == 409
    assert removed.json()["detail"] == "subgroup_in_use"


def test_admin_turns_student_rosters_on_and_off_from_the_web(
    context, database, monkeypatch
):
    from app.accounts import dependencies

    client, term_id, (course_id, _) = context
    # With nothing saved, STRICT_STUDENT_GROUPS decides; here it is off.
    environment = dependencies.get_settings().model_copy(
        update={"strict_student_groups": False}
    )
    monkeypatch.setattr(dependencies, "get_settings", lambda: environment)
    monkeypatch.setattr("app.accounts.router.get_settings", lambda: environment)
    _student(database, "pupil", course_id, "Pupil")

    def switch(enabled):
        return client.put("/api/student-roster/mode", json={"enabled": enabled})

    def registration():
        response = client.get("/api/auth/registration-config")
        return response.json()["strict_student_groups"]

    def roster_import():
        csv = CSV_HEADER + "C1,Petrosyan,Alex,,petrosyan@example.invalid\n"
        return client.post(
            "/api/student-roster/import", json={"term_id": term_id, "csv": csv}
        )

    assert switch(True).status_code == 401
    assert registration() is False
    for account in ("dean1", "pupil"):
        login(client, account)
        assert switch(True).status_code == 403
    assert client.get("/api/student-groups/me").json()["enabled"] is False

    login(client, "admin")
    assert client.get("/api/student-roster/options").json()["enabled"] is False
    refused = roster_import()
    assert refused.status_code == 409
    assert refused.json()["detail"] == "strict_student_groups_disabled"
    for body in ({}, {"enabled": "yes"}, {"enabled": 1}, {"enabled": True, "x": 1}):
        invalid = client.put("/api/student-roster/mode", json=body)
        assert invalid.status_code == 422, body

    turned_on = switch(True)
    assert turned_on.status_code == 200, turned_on.text
    assert turned_on.json() == {"enabled": True}
    assert registration() is True
    assert client.get("/api/student-roster/options").json()["enabled"] is True
    assert roster_import().status_code == 200
    stored = database.get(SystemSetting, "student_roster_enabled")
    database.refresh(stored)
    assert stored.value == "true"
    assert stored.updated_by == database.scalar(
        select(Account.id).where(Account.email == "admin@example.invalid")
    )
    login(client, "pupil")
    assert client.get("/api/student-groups/me").json()["enabled"] is True

    # A saved choice wins over the environment default, either way.
    environment.strict_student_groups = True
    login(client, "admin")
    assert switch(False).json() == {"enabled": False}
    assert registration() is False
    assert client.get("/api/student-roster/options").json()["enabled"] is False
    assert roster_import().status_code == 409
    events = database.scalars(
        select(AuditEvent)
        .where(AuditEvent.action == "student_roster.mode_updated")
        .order_by(AuditEvent.id)
    ).all()
    assert [event.changes["roster_enabled"] for event in events] == [
        {"before": False, "after": True},
        {"before": True, "after": False},
    ]

    # An unreadable stored value falls back to the environment.
    stored.value = "maybe"
    database.commit()
    assert registration() is True
