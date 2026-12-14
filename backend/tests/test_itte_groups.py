from collections import Counter
from itertools import count
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app import itte_groups
from app.accounts.roster_models import StudentEnrollment
from app.db import models as m

# The "Ընդամենը" (total) rows of each sheet of the source roster, per year of study.
ROSTER_TOTALS = {
    ("bachelor", "present", 1): 553,
    ("bachelor", "present", 2): 385,
    ("bachelor", "present", 3): 388,
    ("bachelor", "present", 4): 436,
    ("master", "present", 1): 178,
    ("master", "present", 2): 124,
    ("master", "remote", 1): 0,
    ("master", "remote", 2): 0,
    ("master", "remote", 3): 9,
    ("bachelor", "remote", 1): 0,
    ("bachelor", "remote", 2): 147,
    ("bachelor", "remote", 3): 131,
    ("bachelor", "remote", 4): 125,
    ("bachelor", "remote", 5): 116,
}


def test_fixture_matches_the_roster_totals_and_group_code_grammar():
    groups = itte_groups.load_fixture()["groups"]
    assert len(groups) == len({group["group_code"] for group in groups}) == 130
    totals = Counter()
    for group in groups:
        totals[group["program"], group["study_form"], group["year_of_study"]] += group[
            "students"
        ]
    assert totals == ROSTER_TOTALS
    for group in groups:
        # [Հ part-time][Մ master]ՏՏ[admission digit][specialty][suffix]
        code = group["group_code"]
        assert code.startswith("Հ") == (group["study_form"] == "remote"), code
        rest = code.removeprefix("Հ")
        assert rest.startswith("Մ") == (group["program"] == "master"), code
        digit = group["admission_year"] - 2020
        assert rest.removeprefix("Մ").startswith(
            f"ՏՏ{digit}{group['specialty']:02d}"
        ), code
        assert group["admission_year"] == 2027 - group["year_of_study"], code
    # The part-time sheet repeats the full-time code ՏՏ418 without its Հ prefix.
    assert [group["group_code"] for group in groups if "source_code" in group] == [
        "ՀՏՏ418"
    ]


def test_install_adds_each_group_with_its_students_once(database):
    fixture = itte_groups.load_fixture()
    first = itte_groups.install_groups(database, fixture)
    database.commit()
    assert first["created"] == 114
    assert len(first["skipped_empty"]) == 16
    assert {"ՏՏ407-1", "ՏՏ407-2", "ՀՄՏՏ624"} <= set(first["skipped_empty"])
    groups = {
        group.group_code: group
        for group in database.scalars(
            select(m.CourseGroup)
            .join(m.Major)
            .join(m.Faculty)
            .where(m.Faculty.code == "ՏՀՏԷ")
        )
    }
    assert len(groups) == 114
    assert sum(group.capacity for group in groups.values()) == 2592
    assert (groups["ՏՏ619"].capacity, groups["ՏՏ619"].admission_year) == (76, 2026)
    assert (groups["ՏՏ418"].capacity, groups["ՀՏՏ418"].capacity) == (7, 12)
    majors = {
        group: database.get(m.Major, groups[group].major_id)
        for group in ("ՏՏ619", "ՄՏՏ619", "ՀՏՏ220", "ՀՄՏՏ424")
    }
    assert [
        (major.major_code, major.study_form, major.duration_yrs)
        for major in majors.values()
    ] == [
        (19, "present", 4),
        (119, "present", 2),
        (20, "remote", 5),
        (124, "remote", 3),
    ]
    assert majors["ՄՏՏ619"].name == "ՏՀՏԷ 19 (master, full-time)"

    groups["ՏՏ619"].capacity = 70
    database.commit()
    again = itte_groups.install_groups(database, fixture)
    database.commit()
    assert again["created"] == 0
    assert again["size_differs"] == ["ՏՏ619"]
    assert database.get(m.CourseGroup, groups["ՏՏ619"].id).capacity == 70
    assert database.scalar(select(m.Faculty.id).where(m.Faculty.code == "ՏՀՏԷ"))


def test_install_refuses_a_major_code_of_another_faculty(database):
    other = m.Faculty(name="Other", code="OTHER")
    database.add(other)
    database.flush()
    database.add(
        m.Major(
            faculty_id=other.id,
            name="Taken",
            major_code=19,
            study_form="present",
            duration_yrs=4,
        )
    )
    database.commit()
    with pytest.raises(RuntimeError, match="another faculty"):
        itte_groups.install_groups(database, itte_groups.load_fixture())


def test_students_fill_each_group_and_its_subgroups(database, monkeypatch):
    numbers = count(1)
    monkeypatch.setattr(
        itte_groups.demo,
        "secrets",
        SimpleNamespace(token_urlsafe=lambda _: f"pw{next(numbers)}"),
    )
    monkeypatch.setattr(
        itte_groups.demo, "password_hash", lambda password: f"hash:{password}"
    )
    fixture = itte_groups.load_fixture()
    itte_groups.install_groups(database, fixture)
    group = database.scalar(
        select(m.CourseGroup).where(m.CourseGroup.group_code == "ՏՏ619")
    )
    practicals = [
        m.SmallGroup(course_group_id=group.id, label=f"P{n}", capacity=38)
        for n in (1, 2)
    ]
    labs = [
        m.LabGroup(course_group_id=group.id, label=f"L{n}", capacity=size)
        for n, size in ((1, 26), (2, 25), (3, 25))
    ]
    database.add_all([*practicals, *labs])
    database.flush()
    names = (["Անի", "Արամ"], ["Ադամյան", "Ասատրյան"])
    credentials = {}
    assert itte_groups.install_students(database, fixture, names, credentials) == {
        "created": 2592,
        "students": 2592,
    }
    database.commit()

    members = dict(
        database.execute(
            select(m.CourseGroup.group_code, func.count(m.Account.id))
            .join(m.Account, m.Account.course_group_id == m.CourseGroup.id)
            .where(m.Account.role == "student")
            .group_by(m.CourseGroup.group_code)
        ).all()
    )
    assert members == {
        row["group_code"]: row["students"]
        for row in fixture["groups"]
        if row["students"]
    }
    students = database.scalars(
        select(m.Account).where(m.Account.course_group_id == group.id)
    ).all()
    assert Counter(row.small_group_id for row in students) == {
        practicals[0].id: 38,
        practicals[1].id: 38,
    }
    assert Counter(row.lab_group_id for row in students) == {
        labs[0].id: 26,
        labs[1].id: 25,
        labs[2].id: 25,
    }
    other = database.scalar(
        select(m.CourseGroup.id).where(m.CourseGroup.group_code == "ՏՏ655")
    )
    assert {
        (row.small_group_id, row.lab_group_id)
        for row in database.scalars(
            select(m.Account).where(m.Account.course_group_id == other)
        )
    } == {(None, None)}

    first = database.scalar(
        select(m.Account).where(m.Account.email == "itte.tt619.01@example.invalid")
    )
    assert (first.role, first.is_active, first.must_change_password) == (
        "student",
        True,
        False,
    )
    assert first.password_hash == f"hash:{credentials[first.email]['password']}"
    assert credentials[first.email] == {
        "password": credentials[first.email]["password"],
        "name": first.display_name,
        "role": "student",
    }
    given, surname = first.display_name.split(" ")
    assert given in names[0] and surname in names[1]
    enrollment = database.get(StudentEnrollment, first.id)
    assert (enrollment.course_group_id, enrollment.confirmed) == (group.id, True)
    assert (enrollment.given_name, enrollment.surname) == (given, surname)
    assert (
        len(credentials)
        == len({row["password"] for row in credentials.values()})
        == 2592
    )
    assert {"itte.hmtt424.09@example.invalid", "itte.tt419s.17@example.invalid"} <= set(
        credentials
    )

    assert itte_groups.install_students(database, fixture, names, credentials) == {
        "created": 0,
        "students": 2592,
    }
