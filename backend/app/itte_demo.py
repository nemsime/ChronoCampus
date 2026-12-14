"""Replace the development database's demo cohorts with the ITTE institute's groups.

The demo (FIA, FCS) and synthetic (SYN-*) faculties go, with their cohorts, workloads,
timetables and seeded student accounts, and so does the demo seed's teaching centre.
The ITTE groups and their students take their place, and the synthetic curriculum
(subjects, hours, lecturers and rooms) moves onto twelve of the groups, so that
timetables can still be generated.
"""

import json
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import and_, delete, or_, select, text, update
from sqlalchemy.orm import Session

from app.accounts import roster_models as roster
from app.db import models as m
from app.db.session import get_engine, lock_revision
from app.demo_synthetic import load_fixture as load_synthetic
from app.demo_synthetic import populate_synthetic_demo
from app.itte_groups import install_groups, install_students
from app.itte_groups import load_fixture as load_itte
from app.jobs import models as jobs

# The ITTE group that takes each synthetic cohort's curriculum. Specialty 19 is software
# engineering, and computer engineering (21) is the closest to systems engineering. The
# part-time lessons go to specialty 20, whose groups fit the synthetic classrooms
# (41 seats) and labs (28). No part-time year-I group has students, so SYN-IT-Y1's
# lessons are not moved.
SYNTHETIC_COHORTS = {
    "SYN-CS-Y1": "ՏՏ619",
    "SYN-CS-Y2": "ՏՏ519",
    "SYN-CS-Y3": "ՏՏ419",
    "SYN-CS-Y4": "ՏՏ319",
    "SYN-SE-Y1": "ՏՏ621",
    "SYN-SE-Y2": "ՏՏ521",
    "SYN-SE-Y3": "ՏՏ421",
    "SYN-SE-Y4": "ՏՏ321",
    "SYN-IT-Y2": "ՀՏՏ520",
    "SYN-IT-Y3": "ՀՏՏ420",
    "SYN-IT-Y4": "ՀՏՏ320",
    "SYN-IT-Y5": "ՀՏՏ220",
}
DEMO_FACULTIES = or_(m.Faculty.code.in_(("FIA", "FCS")), m.Faculty.code.like("SYN-%"))
SEEDED_EMAIL = "%@example.invalid"
# The demo seed's teaching centre and equipment. With its rooms in the catalog,
# generation fails even for the synthetic cohorts it was built for.
DEMO_BUILDING = 90
DEMO_EQUIPMENT = ("Demo computer workstation", "Demo projector")


def split(total: int, parts: int) -> list[int]:
    """Sizes of `parts` subgroups of `total` students, differing by at most one."""
    return [total // parts + (index < total % parts) for index in range(parts)]


def itte_curriculum(synthetic: dict, itte: dict) -> dict:
    """The synthetic fixture with its cohorts' lessons on the ITTE groups that take them.

    The ITTE groups are smaller. A full-time group gets only as many practical and lab
    subgroups as it needs to keep them no larger than the synthetic ones, and the
    lessons of the others are dropped: with every subgroup kept, the many small ones
    fit almost any room and generation misses lessons. A part-time group keeps all of
    its subgroups: dropping some of theirs left alternate-week lectures unplaced.
    Subgroups are split evenly. Only the lecturers' accounts are kept.
    """
    students = {row["group_code"]: row for row in itte["groups"]}
    groups = []
    for row in synthetic["groups"]:
        code = SYNTHETIC_COHORTS.get(row["group_code"])
        if code is None:
            continue
        target = students[code]
        if (target["study_form"], target["admission_year"]) != (
            row["study_form"],
            row["admission_year"],
        ):
            raise RuntimeError(f"{code} cannot take the lessons of {row['group_code']}")
        groups.append({**row, "group_code": code, "capacity": target["students"]})
    sizes = {row["id"]: row["capacity"] for row in groups}
    part_time = {row["id"] for row in groups if row["study_form"] == "remote"}

    def resized(rows):
        largest = max(row["capacity"] for row in rows)
        members = defaultdict(list)
        for row in rows:
            if row["course_group_id"] in sizes:
                members[row["course_group_id"]].append(row)
        result = []
        for group, subgroups in members.items():
            parts = len(subgroups)
            if group not in part_time:
                parts = min(parts, -(-sizes[group] // largest))
            for row, size in zip(
                subgroups[:parts], split(sizes[group], parts), strict=True
            ):
                result.append({**row, "capacity": size})
        return result

    practicals = resized(synthetic["subgroups"])
    labs = resized(synthetic["lab_groups"])
    kept = {row["id"] for row in practicals}, {row["id"] for row in labs}
    series = [
        row
        for row in synthetic["series"]
        if row["course_group_id"] in sizes
        and (row["small_group_id"] is None or row["small_group_id"] in kept[0])
        and (row["lab_group_id"] is None or row["lab_group_id"] in kept[1])
    ]
    series_ids = {row["id"] for row in series}
    return {
        **synthetic,
        "groups": groups,
        "subgroups": practicals,
        "lab_groups": labs,
        "series": series,
        "lessons": [
            row for row in synthetic["lessons"] if row["series_id"] in series_ids
        ],
        "users": [row for row in synthetic["users"] if row["role"] == "lecturer"],
    }


def remove_demo_data(db: Session, faculty_id: int) -> tuple[dict, list[str]]:
    """Delete the demo faculties' cohorts, the demo teaching centre, and what uses them.

    Timetables that cover a demo cohort or use a demo room are deleted whole. Seeded
    demo students are deleted; any other student of those cohorts stays, without a
    group. Deans of the demo faculties move to `faculty_id`. Lecturers, subjects, terms
    and the synthetic campus stay. Returns the number of rows changed per table and
    the deleted students' emails.
    """
    faculties = select(m.Faculty.id).where(DEMO_FACULTIES)
    majors = select(m.Major.id).where(m.Major.faculty_id.in_(faculties))
    groups = select(m.CourseGroup.id).where(m.CourseGroup.major_id.in_(majors))
    smalls = select(m.SmallGroup.id).where(m.SmallGroup.course_group_id.in_(groups))
    in_labs = or_(
        m.LabGroup.course_group_id.in_(groups), m.LabGroup.small_group_id.in_(smalls)
    )
    labs = select(m.LabGroup.id).where(in_labs)
    workloads = select(m.Workload.id).where(
        or_(
            m.Workload.course_group_id.in_(groups),
            m.Workload.small_group_id.in_(smalls),
            m.Workload.lab_group_id.in_(labs),
        )
    )
    occurrences = select(m.Occurrence.id).where(
        m.Occurrence.component_id.in_(workloads)
    )
    in_cohorts = or_(
        m.Account.course_group_id.in_(groups),
        m.Account.small_group_id.in_(smalls),
        m.Account.lab_group_id.in_(labs),
    )
    is_seeded = and_(
        m.Account.role == "student", m.Account.email.like(SEEDED_EMAIL), in_cohorts
    )
    seeded = select(m.Account.id).where(is_seeded)
    buildings = select(m.Building.id).where(m.Building.building_number == DEMO_BUILDING)
    rooms = select(m.Room.id).where(m.Room.building_id.in_(buildings))

    cohort_ids = set(db.scalars(groups))
    versions = {
        version_id
        for version_id, cohorts in db.execute(
            select(m.ScheduleVersion.id, m.ScheduleVersion.cohort_ids)
        )
        if cohort_ids.intersection(cohorts or ())
    }
    versions.update(
        db.scalars(
            select(m.Assignment.version_id)
            .where(
                or_(
                    m.Assignment.occurrence_id.in_(occurrences),
                    m.Assignment.room_id.in_(rooms),
                )
            )
            .distinct()
        )
    )
    versions = sorted(versions)
    running = select(jobs.ActiveGeneration.version_id).where(
        jobs.ActiveGeneration.version_id.in_(versions)
    )
    if db.scalar(running.limit(1)) is not None:
        raise RuntimeError("A timetable that uses demo data is being generated")
    emails = list(db.scalars(select(m.Account.email).where(is_seeded)))
    changed = {}

    def remove(model, *conditions):
        statement = delete(model).where(or_(*conditions))
        result = db.execute(statement.execution_options(synchronize_session=False))
        changed[model.__tablename__] = (
            changed.get(model.__tablename__, 0) + result.rowcount
        )

    def reassign(name, condition, **values):
        statement = update(m.Account).where(condition).values(**values)
        result = db.execute(statement.execution_options(synchronize_session=False))
        changed[name] = result.rowcount

    # Timetables of the demo cohorts.
    events = select(m.ScheduleChangeEvent.id).where(
        m.ScheduleChangeEvent.version_id.in_(versions)
    )
    remove(
        m.LessonOverride,
        m.LessonOverride.version_id.in_(versions),
        m.LessonOverride.event_id.in_(events),
        m.LessonOverride.occurrence_id.in_(occurrences),
    )
    remove(m.ScheduleChangeEvent, m.ScheduleChangeEvent.version_id.in_(versions))
    suggestions = (
        m.ScheduleSuggestion.version_id.in_(versions),
        m.ScheduleSuggestion.implemented_in_version_id.in_(versions),
        m.ScheduleSuggestion.occurrence_id.in_(occurrences),
        m.ScheduleSuggestion.course_group_id.in_(groups),
        m.ScheduleSuggestion.author_id.in_(seeded),
        m.ScheduleSuggestion.proposed_room_id.in_(rooms),
    )
    remove(
        m.SuggestionComment,
        m.SuggestionComment.suggestion_id.in_(
            select(m.ScheduleSuggestion.id).where(or_(*suggestions))
        ),
        m.SuggestionComment.author_id.in_(seeded),
    )
    remove(m.ScheduleSuggestion, *suggestions)
    remove(
        m.Disruption,
        m.Disruption.version_id.in_(versions),
        m.Disruption.occurrence_id.in_(occurrences),
    )
    remove(m.Note, m.Note.occurrence_id.in_(occurrences), m.Note.user_id.in_(seeded))
    remove(
        m.PublishedGroup,
        m.PublishedGroup.version_id.in_(versions),
        m.PublishedGroup.course_group_id.in_(groups),
    )
    remove(
        m.Assignment,
        m.Assignment.version_id.in_(versions),
        m.Assignment.occurrence_id.in_(occurrences),
    )
    remove(m.GenerationRun, m.GenerationRun.version_id.in_(versions))
    remove(m.ScheduleVersion, m.ScheduleVersion.id.in_(versions))

    # Their curriculum, calendar exceptions and rosters.
    remove(m.Occurrence, m.Occurrence.component_id.in_(workloads))
    remove(
        m.Workload,
        m.Workload.course_group_id.in_(groups),
        m.Workload.small_group_id.in_(smalls),
        m.Workload.lab_group_id.in_(labs),
    )
    remove(m.TeachingPeriod, m.TeachingPeriod.course_group_id.in_(groups))
    remove(m.ExtraPermission, m.ExtraPermission.course_group_id.in_(groups))
    rosters = select(roster.StudentRoster.id).where(
        or_(
            roster.StudentRoster.course_group_id.in_(groups),
            roster.StudentRoster.small_group_id.in_(smalls),
        )
    )
    enrolled = (
        roster.StudentEnrollment.course_group_id.in_(groups),
        roster.StudentEnrollment.roster_id.in_(rosters),
        roster.StudentEnrollment.account_id.in_(seeded),
    )
    remove(
        roster.StudentTransfer,
        roster.StudentTransfer.account_id.in_(
            select(roster.StudentEnrollment.account_id).where(or_(*enrolled))
        ),
        roster.StudentTransfer.from_group_id.in_(smalls),
        roster.StudentTransfer.target_group_id.in_(smalls),
        roster.StudentTransfer.decided_by.in_(seeded),
    )
    remove(roster.StudentEnrollment, *enrolled)
    remove(
        roster.StudentRoster,
        roster.StudentRoster.course_group_id.in_(groups),
        roster.StudentRoster.small_group_id.in_(smalls),
    )

    # Seeded students with their sign-in records; other accounts stay.
    tokens = select(m.ResetToken.id).where(m.ResetToken.user_id.in_(seeded))
    remove(jobs.MailOutbox, jobs.MailOutbox.reset_token_id.in_(tokens))
    remove(m.ResetToken, m.ResetToken.user_id.in_(seeded))
    remove(m.UserSession, m.UserSession.user_id.in_(seeded))
    threads = select(m.Feedback.id).where(m.Feedback.user_id.in_(seeded))
    remove(
        m.FeedbackMessage,
        m.FeedbackMessage.thread_id.in_(threads),
        m.FeedbackMessage.author_id.in_(seeded),
    )
    remove(m.Feedback, m.Feedback.user_id.in_(seeded))
    remove(m.Account, is_seeded)
    reassign(
        "students_unassigned",
        in_cohorts,
        course_group_id=None,
        small_group_id=None,
        lab_group_id=None,
    )
    reassign("deans_moved", m.Account.faculty_id.in_(faculties), faculty_id=faculty_id)

    # The cohorts themselves.
    remove(m.LabGroup, in_labs)
    remove(m.SmallGroup, m.SmallGroup.course_group_id.in_(groups))
    remove(m.CourseGroup, m.CourseGroup.major_id.in_(majors))
    remove(m.Major, m.Major.faculty_id.in_(faculties))
    remove(m.Faculty, DEMO_FACULTIES)

    # The demo teaching centre.
    remove(m.Availability, m.Availability.room_id.in_(rooms))
    remove(m.RoomEquipment, m.RoomEquipment.room_id.in_(rooms))
    remove(m.Room, m.Room.building_id.in_(buildings))
    remove(m.Building, m.Building.building_number == DEMO_BUILDING)
    # Workload requirements are JSON, so the database cannot enforce this reference.
    required = {
        identifier
        for needs in db.scalars(select(m.Workload.equipment_ids))
        for identifier in needs or ()
    }
    remove(
        m.Equipment,
        and_(
            m.Equipment.name.in_(DEMO_EQUIPMENT),
            m.Equipment.id.not_in(select(m.RoomEquipment.equipment_type_id)),
            m.Equipment.id.not_in(sorted(required)),
        ),
    )
    return {name: count for name, count in changed.items() if count}, emails


def replace_demo(
    db: Session, credentials: dict, students: dict
) -> tuple[dict, list[str]]:
    """Install the ITTE groups, students and curriculum in place of the demo data.

    The caller owns the transaction. `credentials` gains the password of any lecturer
    account created for the curriculum, and `students` those of the new students.
    Also returns the deleted demo students' emails.
    """
    lock_revision(db)
    itte = load_itte()
    groups = install_groups(db, itte)
    faculty_id = db.scalar(
        select(m.Faculty.id).where(m.Faculty.code == groups["faculty"])
    )
    removed, emails = remove_demo_data(db, faculty_id)
    synthetic = load_synthetic()
    curriculum = itte_curriculum(synthetic, itte)
    codes = [row["group_code"] for row in curriculum["groups"]]
    ids = dict(
        db.execute(
            select(m.CourseGroup.group_code, m.CourseGroup.id).where(
                m.CourseGroup.group_code.in_(codes)
            )
        ).all()
    )
    lessons = populate_synthetic_demo(
        db,
        curriculum,
        credentials,
        cohorts={row["id"]: ids[row["group_code"]] for row in curriculum["groups"]},
    )
    names = (
        sorted(
            {
                row["first_name"]
                for row in synthetic["users"]
                if row["role"] == "student"
            }
        ),
        sorted(
            {row["last_name"] for row in synthetic["users"] if row["role"] == "student"}
        ),
    )
    summary = {
        "itte_groups": groups,
        "itte_students": install_students(db, itte, names, students),
        "removed": removed,
        "groups_with_lessons": codes,
        "terms": lessons["terms"],
        "workloads": lessons["workloads"],
        "created_lecturers": lessons["created_accounts"],
    }
    return summary, emails


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def seed_itte_demo(
    demo_credentials: Path, synthetic_credentials: Path, itte_credentials: Path
) -> dict:
    """Replace the demo data in ChronoCampus_Development and update local credentials.

    Lecturers created for the curriculum are added to `synthetic_credentials` and the
    new students to `itte_credentials`; the deleted demo students are dropped from the
    demo and synthetic credential files.
    """
    paths = (demo_credentials, synthetic_credentials, itte_credentials)
    staged = {}
    committed = False
    try:
        with Session(get_engine()) as db:
            if db.scalar(text("SELECT DB_NAME()")) != "ChronoCampus_Development":
                raise RuntimeError(
                    "Replacing the demo data requires the isolated "
                    "ChronoCampus_Development database"
                )
            # Serialize reads and updates of the local credentials with other seed runs.
            lock_revision(db, changed=False)
            files = {path: _read(path) for path in paths}
            before = {path: dict(data) for path, data in files.items()}
            summary, emails = replace_demo(
                db, files[synthetic_credentials], files[itte_credentials]
            )
            for data in files.values():
                for email in emails:
                    data.pop(email, None)
            for path, data in files.items():
                if data == before[path]:
                    continue
                with NamedTemporaryFile(
                    dir=path.parent,
                    prefix=".itte-demo-",
                    suffix=".tmp",
                    mode="w",
                    encoding="utf-8",
                    delete=False,
                ) as handle:
                    staged[path] = Path(handle.name)
                    json.dump(data, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
            db.commit()
            committed = True
            for path, temporary in staged.items():
                try:
                    temporary.replace(path)
                except OSError as error:
                    raise RuntimeError(
                        f"The ITTE data was committed. Credentials are in {temporary}"
                    ) from error
    finally:
        if not committed:
            for temporary in staged.values():
                temporary.unlink(missing_ok=True)
    return {**summary, "removed_student_accounts": len(emails)}
