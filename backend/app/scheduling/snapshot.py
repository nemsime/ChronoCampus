import hashlib
import json
from collections import defaultdict

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import false, inspect, select, true
from sqlalchemy.orm import Session

from app.accounts.roles import LECTURER
from app.calendar.rules import required_pairs
from app.calendar.settings import apply_calendar
from app.db import models as m
from app.scheduling.timetable_rules import timetable_rules


def record(row):
    return jsonable_encoder(
        {col.key: getattr(row, col.key) for col in inspect(type(row)).columns}
    )


def current_assignments(db: Session, *conditions):
    """Published lessons, optionally narrowed in SQL (by date range, term or cohort)
    so the cost follows the relevant publication, not every term ever published."""
    return db.execute(
        select(m.Assignment, m.Workload)
        .join(m.Occurrence, m.Assignment.occurrence_id == m.Occurrence.id)
        .join(m.Workload, m.Occurrence.component_id == m.Workload.id)
        .join(
            m.PublishedGroup,
            (m.PublishedGroup.version_id == m.Assignment.version_id)
            & (m.PublishedGroup.course_group_id == m.Workload.course_group_id),
        )
        .where(*conditions)
    ).all()


def ensure_occurrences(db: Session, workloads, calendar):
    for component in workloads:
        try:
            count = required_pairs(
                component.semester_hours, calendar.academic_hours_per_lesson
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        rows = list(
            db.scalars(
                select(m.Occurrence)
                .where(m.Occurrence.component_id == component.id)
                .order_by(m.Occurrence.ordinal)
            )
        )
        if rows and (
            len(rows) != count or [row.ordinal for row in rows] != list(range(count))
        ):
            raise HTTPException(409, "occurrence_count_changed")
        if not rows:
            db.add_all(
                m.Occurrence(component_id=component.id, ordinal=i) for i in range(count)
            )
    db.flush()


def build_snapshot(
    db: Session, version: m.ScheduleVersion, *, materialize=False
) -> dict:
    term = db.get(m.Term, version.term_id)
    calendar = db.get(m.CalendarConfig, term.calendar_id)
    workloads = list(
        db.scalars(
            select(m.Workload)
            .where(
                m.Workload.term_id == term.id,
                m.Workload.course_group_id.in_(version.cohort_ids),
            )
            .order_by(m.Workload.id)
        )
    )
    if not workloads:
        raise HTTPException(422, "no_workload")
    if set(version.cohort_ids) - {w.course_group_id for w in workloads}:
        raise HTTPException(422, "no_workload_for_cohort")
    if materialize:
        ensure_occurrences(db, workloads, calendar)
    snapshot = {
        "term": record(term),
        "calendar": record(calendar),
        "cohort_ids": version.cohort_ids,
        "workloads": [record(w) for w in workloads],
    }
    apply_calendar(db, snapshot["term"], snapshot["calendar"])
    for key, model in (
        ("groups", m.CourseGroup),
        ("subgroups", m.SmallGroup),
        ("lab_groups", m.LabGroup),
        ("rooms", m.Room),
        ("availability", m.Availability),
    ):
        snapshot[key] = [
            record(row) for row in db.scalars(select(model).order_by(model.id))
        ]
    equipment = defaultdict(list)
    for item in db.scalars(select(m.RoomEquipment)):
        equipment[item.room_id].append(item.equipment_type_id)
    study_forms = dict(db.execute(select(m.Major.id, m.Major.study_form)).all())
    for group in snapshot["groups"]:
        group["study_form"] = study_forms[group["major_id"]]
    for room in snapshot["rooms"]:
        room["equipment_ids"] = equipment.get(room["id"], [])
    snapshot["teachers"] = [
        {"id": a.id, "role": a.role, "is_active": a.is_active}
        for a in db.scalars(select(m.Account).where(m.Account.role == LECTURER))
    ]
    for key, model in (
        ("holidays", m.Holiday),
        ("periods", m.TeachingPeriod),
        ("extra_permissions", m.ExtraPermission),
    ):
        snapshot[key] = [
            record(row)
            for row in db.scalars(
                select(model).where(model.term_id == term.id).order_by(model.id)
            )
        ]
    snapshot["occurrences"] = [
        record(row)
        for row in db.scalars(
            select(m.Occurrence)
            .where(m.Occurrence.component_id.in_([w.id for w in workloads]))
            .order_by(m.Occurrence.id)
        )
    ]
    snapshot["pins"] = [
        record(row)
        for row in db.scalars(
            select(m.Assignment).where(
                m.Assignment.version_id == version.id, m.Assignment.pinned == true()
            )
        )
    ]
    snapshot["disruptions"] = [
        record(row)
        for row in db.scalars(
            select(m.Disruption).where(m.Disruption.version_id == version.id)
        )
    ]
    from app.scheduling.changes import metadata
    events, overrides = metadata(db, version.id)
    snapshot["closures"] = [e for e in events if e["kind"] == "closure"]
    snapshot["overrides"] = overrides
    snapshot["external"] = []
    for assignment, component in current_assignments(
        db,
        m.Assignment.day >= term.starts_on,
        m.Assignment.day <= term.ends_on,
        m.Assignment.cancelled == false(),
    ):
        if (
            component.term_id == term.id
            and component.course_group_id in version.cohort_ids
        ):
            continue
        if (
            term.starts_on <= assignment.day <= term.ends_on
            and not assignment.cancelled
        ):
            snapshot["external"].append(
                {
                    **record(assignment),
                    **{
                        k: getattr(component, k)
                        for k in (
                            "teacher_id",
                            "course_group_id",
                            "small_group_id",
                            "lab_group_id",
                        )
                    },
                }
            )
    rules = timetable_rules(db)
    if rules:
        # Only present when set, so snapshots without rules keep their old hash.
        snapshot["rules"] = rules
    snapshot["data_revision"] = db.get(m.DataRevision, 1).revision
    snapshot["model_version"] = 1
    return snapshot


def publication_configuration(snapshot: dict) -> dict:
    """Keep semester templates independent of subsequent calendar edits."""
    groups = set(snapshot["cohort_ids"])
    return {
        "term": snapshot["term"],
        "calendar": snapshot["calendar"],
        "holiday_days": [item["day"] for item in snapshot["holidays"]],
        "periods": [
            {key: item[key] for key in ("course_group_id", "starts_on", "ends_on")}
            for item in snapshot["periods"]
            if item["course_group_id"] is None or item["course_group_id"] in groups
        ],
    }


def snapshot_hash(snapshot: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def comparison_hash(snapshot: dict) -> str:
    """Ignore bookkeeping revisions/placement row IDs, retain actual solver inputs."""
    comparable = {key: value for key, value in snapshot.items() if key != "data_revision"}
    for key in ("pins", "external", "disruptions"):
        comparable[key] = sorted([
            {field: value for field, value in row.items() if field not in {"id", "version_id"}}
            for row in snapshot.get(key, [])
        ], key=lambda row: json.dumps(row, sort_keys=True))
    return snapshot_hash(comparable)
