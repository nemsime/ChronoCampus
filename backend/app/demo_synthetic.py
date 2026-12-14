"""Install the Armenian synthetic campus fixture in a development database."""

import json
from collections import defaultdict
from datetime import date, time
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.calendar.rules import required_pairs
from app.db import models as m
from app.db.session import get_engine, lock_revision
from app.demo import _seed_account, ensure

FIXTURE_PATH = Path(__file__).with_name("fixtures") / "synthetic-timetable.json"
FACULTIES = ("Synthetic Faculty of Engineering", "Synthetic Faculty of Information Technology")
PROGRAMS = {
    "Software Engineering": (990101, 0),
    "Systems Engineering": (990102, 0),
    "Information Technology": (990201, 1),
}


def load_fixture():
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or payload.get("synthetic") is not True:
        raise RuntimeError("Expected the version 1 synthetic timetable fixture")
    return payload


COPY_STRIDE = 100_000
LEGACY_AUTUMN_START = date(2026, 9, 7)


def scale_fixture(fixture, copies, *, students=False):
    """The fixture plus `copies - 1` independent copies of its campus.

    Each copy gets its own faculties, majors, cohorts, subgroups, lab groups, rooms,
    lecturers and workloads (suffix -C2, -C3, ...); terms, pairs, subjects and
    equipment are shared. Copies carry no reference timetable, so they are planned
    by generation. Student accounts are copied only with `students=True`: they do
    not affect planning, and hashing thousands of passwords takes minutes.
    """
    if copies < 1:
        raise ValueError("copies must be at least 1")
    result = {**fixture}
    for key in ("groups", "subgroups", "lab_groups", "rooms", "series", "users"):
        result[key] = list(fixture[key])
    references = ("course_group_id", "small_group_id", "lab_group_id", "teacher_id",
                  "room_id")
    for copy in range(1, copies):
        offset = copy * COPY_STRIDE

        def shifted(row, offset=offset, copy=copy):
            values = {key: row[key] + offset for key in ("id", *references)
                      if row.get(key) is not None}
            return {**row, **values, "copy": copy}

        suffix = f"-C{copy + 1}"
        result["groups"] += [{**shifted(row), "group_code": row["group_code"] + suffix}
                             for row in fixture["groups"]]
        result["subgroups"] += [shifted(row) for row in fixture["subgroups"]]
        result["lab_groups"] += [shifted(row) for row in fixture["lab_groups"]]
        result["rooms"] += [{**shifted(row), "room_number": row["room_number"] + suffix}
                            for row in fixture["rooms"]]
        result["series"] += [shifted(row) for row in fixture["series"]]
        result["users"] += [shifted(row) for row in fixture["users"]
                            if row["role"] == "lecturer" or (students and row["role"] == "student")]
    return result


def _seed_terms(db, fixture):
    calendar_spec = fixture["term"]
    academic_year = calendar_spec["academic_year_start"]
    starts_on = date.fromisoformat(calendar_spec["starts_on"])
    ends_on = date.fromisoformat(calendar_spec["ends_on"])
    pairs = fixture["pairs"]

    def minutes(value):
        hour, minute = map(int, value.split(":"))
        return 60 * hour + minute

    duration = minutes(pairs[0]["ends_at"]) - minutes(pairs[0]["starts_at"])
    breaks = {
        str(pair["slot"]): minutes(next_pair["starts_at"]) - minutes(pair["ends_at"])
        for pair, next_pair in zip(pairs, pairs[1:], strict=False)
    }
    default_break = breaks["1"]
    terms, replaced_holidays, previous_starts = {}, {}, {}
    holidays = calendar_spec["holidays"]
    if isinstance(holidays, list):
        holidays = dict.fromkeys(holidays, "Synthetic calendar closure")
    placeholder_day = date(2026, 10, 14)
    for form, slots in calendar_spec["ordinary_slots"].items():
        title = f"Synthetic autumn {academic_year} · {form}"
        calendar = ensure(
            db, m.CalendarConfig, {"name": title},
            study_form=form,
            first_start=time.fromisoformat(pairs[0]["starts_at"]),
            lesson_minutes=duration,
            break_minutes=default_break,
            break_overrides={slot: gap for slot, gap in breaks.items() if gap != default_break},
            weekdays=calendar_spec["weekdays"],
            ordinary_slots=slots,
            teaching_weeks=calendar_spec["teaching_weeks"],
            operating_end=time.fromisoformat(pairs[slots - 1]["ends_at"]),
            academic_hours_per_lesson=calendar_spec["academic_hours_per_pair"],
            academic_hour_minutes=duration // calendar_spec["academic_hours_per_pair"],
            confirmed=True,
        )
        term = ensure(
            db, m.Term, {"name": title},
            academic_year=f"{academic_year}–{academic_year + 1}",
            starts_on=starts_on,
            ends_on=ends_on,
            calendar_id=calendar.id,
            holiday_policy=calendar_spec["holiday_policy"],
            confirmed=True,
        )
        if starts_on == date(2026, 9, 1) and term.starts_on != starts_on:
            if term.starts_on != LEGACY_AUTUMN_START or term.ends_on != ends_on or calendar.teaching_weeks != 16:
                raise RuntimeError(f"Cannot extend the {form} demo calendar because its teaching dates have changed")
            period = db.scalar(select(m.TeachingPeriod).filter_by(
                term_id=term.id, course_group_id=None, starts_on=term.starts_on, ends_on=ends_on,
            ))
            if period is None:
                raise RuntimeError(f"Cannot extend the {form} demo calendar because its teaching dates have changed")
            previous_starts[term.id] = term.starts_on
            term.starts_on = period.starts_on = starts_on
            calendar.teaching_weeks = calendar_spec["teaching_weeks"]
        else:
            ensure(db, m.TeachingPeriod, {
                "term_id": term.id, "course_group_id": None,
                "starts_on": starts_on, "ends_on": ends_on,
            })
        if academic_year == 2026 and placeholder_day.isoformat() not in holidays:
            placeholder = db.scalar(select(m.Holiday).filter_by(
                term_id=term.id, day=placeholder_day, name="Synthetic calendar closure",
            ))
            if placeholder is not None:
                db.delete(placeholder)
                replaced_holidays[term.id] = placeholder_day
        for day, name in holidays.items():
            ensure(db, m.Holiday, {"term_id": term.id, "day": date.fromisoformat(day)}, name=name)
        terms[form] = term.id
    return terms, replaced_holidays, previous_starts


def _extend_demo_workload(db, workload, hours, added_hours, units):
    old_hours = hours - added_hours
    if workload.semester_hours != old_hours:
        raise RuntimeError(f"Cannot extend demo coursework for component {workload.id} because its workload has changed")
    old_count = required_pairs(old_hours, units)
    new_count = required_pairs(hours, units)
    ordinals = list(db.scalars(select(m.Occurrence.ordinal).where(
        m.Occurrence.component_id == workload.id,
    ).order_by(m.Occurrence.ordinal)))
    if ordinals:
        if ordinals != list(range(old_count)):
            raise RuntimeError(f"Cannot extend demo coursework for component {workload.id} because its lessons have changed")
        db.add_all(m.Occurrence(component_id=workload.id, ordinal=ordinal)
                   for ordinal in range(old_count, new_count))
    workload.semester_hours = hours


def _ensure_capacity(db, model, lookup, *, capacity, **values):
    row = ensure(db, model, lookup, capacity=capacity, **values)
    row.capacity = max(row.capacity, capacity)
    return row


def populate_synthetic_demo(db, fixture, credentials, *, publish_reference=False, cohorts=None):
    """Install catalogs and workloads. The caller owns the database transaction.

    `cohorts` maps the fixture's group ids to existing course groups, which then take
    the fixture's subgroups and workloads; no faculty or major is created for them.
    """
    lock_revision(db)
    faculty_rows = {}

    def faculty(index, copy):
        # Copies form their own faculties, so a dean or a per-faculty draft sees one copy.
        if (index, copy) not in faculty_rows:
            code, name = f"SYN-{index + 1}", FACULTIES[index]
            if copy:
                code, name = f"{code}-C{copy + 1}", f"{name} (copy {copy + 1})"
            faculty_rows[index, copy] = ensure(db, m.Faculty, {"code": code}, name=name)
        return faculty_rows[index, copy]

    groups = {}
    for row in fixture["groups"]:
        if cohorts is not None:
            groups[row["id"]] = cohorts[row["id"]]
            continue
        code, faculty_index = PROGRAMS[row["program"]]
        copy = row.get("copy", 0)
        form = row["study_form"]
        major = ensure(
            db, m.Major, {"major_code": code + 1000 * copy, "study_form": form},
            name=row["program"], faculty_id=faculty(faculty_index, copy).id,
            duration_yrs=5 if form == "remote" else 4,
        )
        groups[row["id"]] = _ensure_capacity(
            db, m.CourseGroup, {"group_code": row["group_code"]},
            major_id=major.id, admission_year=row["admission_year"], capacity=row["capacity"],
        ).id
    practicals = {
        row["id"]: _ensure_capacity(db, m.SmallGroup, {
            "course_group_id": groups[row["course_group_id"]], "label": row["label"],
        }, capacity=row["capacity"]).id
        for row in fixture["subgroups"]
    }
    labs = {
        row["id"]: _ensure_capacity(db, m.LabGroup, {
            "course_group_id": groups[row["course_group_id"]],
            "small_group_id": practicals.get(row["small_group_id"]), "label": row["label"],
        }, capacity=row["capacity"]).id
        for row in fixture["lab_groups"]
    }
    equipment = {
        row["id"]: ensure(db, m.Equipment, {"name": row["name"]}).id
        for row in fixture["equipment"]
    }
    buildings, positions = {}, defaultdict(int)
    rooms = {}
    for row in fixture["rooms"]:
        copy = row.get("copy", 0)
        if copy not in buildings:
            buildings[copy] = ensure(
                db, m.Building, {"building_number": 99 if not copy else 9900 + copy},
                name="Synthetic campus" + (f" (copy {copy + 1})" if copy else ""))
        building = buildings[copy]
        floor, room_on_floor = divmod(positions[copy], 10)
        positions[copy] += 1
        room = _ensure_capacity(
            db, m.Room, {"room_number": row["room_number"]},
            building_id=building.id, floor_number=floor + 1, room_on_floor=room_on_floor + 1,
            capacity=row["capacity"], room_type=row["room_type"],
        )
        rooms[row["id"]] = room.id
        for fixture_id in row["equipment_ids"]:
            installed = ensure(db, m.RoomEquipment, {
                "room_id": room.id, "equipment_type_id": equipment[fixture_id],
            }, quantity=row["capacity"])
            installed.quantity = max(installed.quantity, row["capacity"])
    subjects = {
        row["id"]: ensure(db, m.Subject, {"name": row["name"], "lesson_type_id": None}).id
        for row in fixture["subjects"]
    }

    teachers = {}
    # Created on first use, so a fixture without deans adds no synthetic faculty.
    dean_faculties = (faculty(index, 0) for index in range(len(FACULTIES)))
    created_accounts = 0
    admin_id = None
    for row in fixture["users"]:
        role = row["role"]
        email = f"synthetic-{role}-{row['id']}@example.invalid"
        dean_faculty = next(dean_faculties, None) if role == "dean" else None
        account = db.scalar(select(m.Account).where(m.Account.email == email))
        if account is None:
            account = _seed_account(
                db, credentials, email, row["display_name"], role,
                course_group_id=groups.get(row.get("course_group_id")),
                small_group_id=practicals.get(row.get("small_group_id")),
                lab_group_id=labs.get(row.get("lab_group_id")),
                faculty_id=dean_faculty.id if dean_faculty else None,
            )
            created_accounts += 1
        elif account.role != role:
            raise RuntimeError(f"Synthetic demo account {email} has an unexpected role")
        if role == "lecturer":
            teachers[row["id"]] = account.id
        elif role == "admin" and admin_id is None:
            admin_id = account.id

    terms, replaced_holidays, previous_starts = _seed_terms(db, fixture)
    term_by_group = {row["id"]: terms[row["study_form"]] for row in fixture["groups"]}
    hours = defaultdict(int)
    added_hours_by_series, added_hours = defaultdict(int), defaultdict(int)
    units = fixture["term"]["academic_hours_per_pair"]
    if previous_starts:
        for lesson in fixture["lessons"]:
            if lesson["day"] < LEGACY_AUTUMN_START.isoformat():
                added_hours_by_series[lesson["series_id"]] += units
    series_keys = {}
    for row in fixture["series"]:
        # Recurrences are workload inputs. The planner chooses dates, slots and rooms.
        key = (
            term_by_group[row["course_group_id"]], groups[row["course_group_id"]],
            subjects[row["subject_id"]],
            teachers[row["teacher_id"]] if row["teacher_id"] is not None else None,
            row["lesson_type"],
            practicals.get(row["small_group_id"]), labs.get(row["lab_group_id"]),
            tuple(sorted(equipment[identifier] for identifier in row["equipment_ids"])),
        )
        hours[key] += row["semester_hours"]
        if key[0] in previous_starts:
            added_hours[key] += added_hours_by_series[row["id"] % COPY_STRIDE]
        series_keys[row["id"]] = key
    workload_ids = {}
    for key, count in hours.items():
        term, group, subject, teacher, kind, practical, lab, needs = key
        added = added_hours[key]
        workload = ensure(
            db, m.Workload,
            {
                "term_id": term, "course_group_id": group, "subject_id": subject,
                "teacher_id": teacher, "lesson_type": kind,
                "small_group_id": practical, "lab_group_id": lab,
            },
            semester_hours=count - added,
            equipment_ids=list(needs),
        )
        if added:
            _extend_demo_workload(db, workload, count, added, units)
        workload_ids[key] = workload.id

    published = {}
    if publish_reference or replaced_holidays or previous_starts:
        from app.scheduling.demo_reference import publish_demo_reference

        references = publish_demo_reference(
            db, fixture, terms=terms, groups=groups,
            workloads={series_id: workload_ids[key] for series_id, key in series_keys.items()},
            rooms=rooms, actor_id=admin_id,
            replaced_holidays=replaced_holidays, previous_starts=previous_starts,
            create_missing=publish_reference,
        )
        if publish_reference:
            published = references
    return {
        "published_versions": published,
        "terms": terms,
        "cohorts": len(groups),
        "workloads": len(hours),
        "accounts": len(fixture["users"]),
        "created_accounts": created_accounts,
    }


def seed_synthetic_demo(credentials_path: Path, *, inputs_only=False, copies=1, students=False):
    engine = get_engine()
    if engine.dialect.name != "mssql":
        raise RuntimeError("Synthetic demo seed requires the ChronoCampus_Development database")
    fixture = scale_fixture(load_fixture(), copies, students=students)
    staged_path = None
    committed = False
    try:
        with Session(engine) as db:
            if db.scalar(text("SELECT DB_NAME()")) != "ChronoCampus_Development":
                raise RuntimeError("Synthetic demo seed requires the ChronoCampus_Development database")
            # Serialize reads and updates of the local credentials with other seed runs.
            lock_revision(db, changed=False)
            credentials = (
                json.loads(credentials_path.read_text(encoding="utf-8"))
                if credentials_path.exists() else {}
            )
            summary = populate_synthetic_demo(
                db, fixture, credentials, publish_reference=not inputs_only,
            )
            if summary["created_accounts"]:
                with NamedTemporaryFile(
                    dir=credentials_path.parent, prefix=".synthetic-demo-", suffix=".tmp",
                    mode="w", encoding="utf-8", delete=False,
                ) as staged:
                    staged_path = Path(staged.name)
                    json.dump(credentials, staged, ensure_ascii=False, indent=2)
                    staged.write("\n")
            db.commit()
            committed = True
            if staged_path is not None:
                try:
                    staged_path.replace(credentials_path)
                except OSError as error:
                    raise RuntimeError(f"Demo data was committed. Credentials are in {staged_path}") from error
    finally:
        if staged_path is not None and not committed:
            staged_path.unlink(missing_ok=True)
    return {**summary, "credentials_file": str(credentials_path)}
