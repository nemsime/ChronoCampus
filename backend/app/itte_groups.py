"""Load the ITTE institute's official groups and their students.

The fixture comes from the institute's roster by group (fixtures/itte-groups-*.json).
Each group becomes a CourseGroup whose capacity is its number of students, under one
major per program, study form and specialty, and gets that many student accounts.
"""

import json
import random
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import demo
from app.accounts.roster_models import StudentEnrollment
from app.db import models as m
from app.demo import ensure

FIXTURE_PATH = Path(__file__).with_name("fixtures") / "itte-groups-2026-11.json"
FORMS = {"present": "full-time", "remote": "part-time"}
DURATION_YEARS = {
    ("bachelor", "present"): 4,
    ("bachelor", "remote"): 5,
    ("master", "present"): 2,
    ("master", "remote"): 3,
}
# A bachelor major's code is its specialty number; a master major adds 100, so both
# fit Major's unique (major_code, study_form).
MASTER_CODE_OFFSET = 100
# Group codes in student emails: Հ part-time, Մ master, ՏՏ the institute, Ս a suffix.
EMAIL_LETTERS = str.maketrans({"Հ": "h", "Մ": "m", "Տ": "t", "Ս": "s"})
HASH_THREADS = 8


def load_fixture(path: Path = FIXTURE_PATH) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise RuntimeError("Expected the version 1 ITTE groups fixture")
    return payload


def major_code(row: dict) -> int:
    return row["specialty"] + (MASTER_CODE_OFFSET if row["program"] == "master" else 0)


def install_groups(db: Session, fixture: dict) -> dict:
    """Add the faculty, its majors and every group that has students.

    Existing groups are left as they are: a size that differs from the fixture is
    reported for an administrator to review, not overwritten.
    """
    faculty = ensure(
        db,
        m.Faculty,
        {"code": fixture["faculty"]["code"]},
        name=fixture["faculty"]["name"],
    )
    created, differs, empty = [], [], []
    for row in fixture["groups"]:
        if row["students"] < 1:
            # A course group needs a positive capacity; these have no students now.
            empty.append(row["group_code"])
            continue
        program, form = row["program"], row["study_form"]
        code = major_code(row)
        major = ensure(
            db,
            m.Major,
            {"major_code": code, "study_form": form},
            faculty_id=faculty.id,
            name=f"{faculty.code} {row['specialty']:02d} ({program}, {FORMS[form]})",
            duration_yrs=DURATION_YEARS[program, form],
        )
        if major.faculty_id != faculty.id:
            raise RuntimeError(
                f"Major {code} ({form}) already belongs to another faculty"
            )
        group = db.scalar(
            select(m.CourseGroup).where(m.CourseGroup.group_code == row["group_code"])
        )
        if group is None:
            db.add(
                m.CourseGroup(
                    major_id=major.id,
                    group_code=row["group_code"],
                    admission_year=row["admission_year"],
                    capacity=row["students"],
                )
            )
            created.append(row["group_code"])
        elif group.major_id != major.id:
            raise RuntimeError(
                f"Group {row['group_code']} already belongs to another major"
            )
        elif group.capacity != row["students"]:
            differs.append(row["group_code"])
    db.flush()
    return {
        "faculty": faculty.code,
        "created": len(created),
        "size_differs": differs,
        "skipped_empty": empty,
    }


def student_email(group_code: str, number: int) -> str:
    """itte.tt619.07@example.invalid for the 7th student of ՏՏ619."""
    return f"itte.{group_code.translate(EMAIL_LETTERS).lower()}.{number:02d}@example.invalid"


def seats(subgroups: list, students: int) -> list[int | None]:
    """The subgroup of each student in order, filling the subgroups one after another."""
    order = [row.id for row in subgroups for _ in range(row.capacity)]
    return order[:students] + [None] * (students - len(order))


def install_students(
    db: Session, fixture: dict, names: tuple[list, list], credentials: dict
) -> dict:
    """Add as many student accounts to each group as the fixture counts.

    Names are synthetic: a given name and a surname from `names`, picked from the
    email, so a rerun names nobody differently. Students fill the group's practical
    and lab subgroups in order, and their enrollment is confirmed, so they see their
    timetable whether student rosters are on or off. Existing accounts are left as
    they are; `credentials` gains each new account's password.
    """
    given_names, surnames = names
    counts = {row["group_code"]: row["students"] for row in fixture["groups"]}
    groups = list(
        db.scalars(
            select(m.CourseGroup)
            .where(
                m.CourseGroup.group_code.in_([c for c, n in counts.items() if n > 0])
            )
            .order_by(m.CourseGroup.id)
        )
    )
    ids = [group.id for group in groups]
    practicals, labs = defaultdict(list), defaultdict(list)
    for row in db.scalars(
        select(m.SmallGroup)
        .where(m.SmallGroup.course_group_id.in_(ids))
        .order_by(m.SmallGroup.id)
    ):
        practicals[row.course_group_id].append(row)
    for row in db.scalars(
        select(m.LabGroup)
        .where(m.LabGroup.course_group_id.in_(ids), m.LabGroup.small_group_id.is_(None))
        .order_by(m.LabGroup.id)
    ):
        labs[row.course_group_id].append(row)
    existing = set(
        db.scalars(
            select(m.Account.email).where(
                m.Account.email.like("itte.%@example.invalid")
            )
        )
    )
    new = []
    for group in groups:
        students = counts[group.group_code]
        practical = seats(practicals[group.id], students)
        lab = seats(labs[group.id], students)
        for number in range(1, students + 1):
            email = student_email(group.group_code, number)
            if email in existing:
                continue
            pick = random.Random(email)
            new.append(
                (
                    email,
                    pick.choice(given_names),
                    pick.choice(surnames),
                    group.id,
                    practical[number - 1],
                    lab[number - 1],
                )
            )
    passwords = [demo.secrets.token_urlsafe(18) for _ in new]
    with ThreadPoolExecutor(HASH_THREADS) as pool:
        # PBKDF2 releases the GIL, so the threads hash in parallel.
        hashes = list(pool.map(demo.password_hash, passwords))
    accounts = [
        m.Account(
            email=email,
            password_hash=hashed,
            display_name=f"{given} {surname}",
            role="student",
            is_active=True,
            must_change_password=False,
            course_group_id=group_id,
            small_group_id=practical_id,
            lab_group_id=lab_id,
        )
        for (email, given, surname, group_id, practical_id, lab_id), hashed in zip(
            new, hashes, strict=True
        )
    ]
    db.add_all(accounts)
    db.flush()
    db.add_all(
        StudentEnrollment(
            account_id=account.id,
            course_group_id=group_id,
            surname=surname,
            given_name=given,
            confirmed=True,
        )
        for account, (_, given, surname, group_id, _, _) in zip(
            accounts, new, strict=True
        )
    )
    db.flush()
    for account, password in zip(accounts, passwords, strict=True):
        credentials[account.email] = {
            "password": password,
            "name": account.display_name,
            "role": "student",
        }
    return {
        "created": len(new),
        "students": sum(counts[group.group_code] for group in groups),
    }
