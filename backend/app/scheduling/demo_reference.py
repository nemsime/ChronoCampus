"""Install the fixture's dated timetable through normal publication validation."""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time

from sqlalchemy import select

from app.db import models as m
from app.observability.audit import record_audit
from app.scheduling.router import assignment_model
from app.scheduling.snapshot import build_snapshot, publication_configuration
from app.scheduling.validation import validate


def publish_demo_reference(
    db, fixture, *, terms, groups, workloads, rooms, actor_id,
    replaced_holidays=None, previous_starts=None, create_missing=True,
):
    """Publish the same placements on each demo database in the caller's transaction."""
    series = {row["id"]: row for row in fixture["series"]}
    pairs = {row["slot"]: row for row in fixture["pairs"]}
    lessons = defaultdict(list)
    for row in sorted(fixture["lessons"], key=lambda row: (row["series_id"], row["day"])):
        lessons[workloads[row["series_id"]]].append(row)

    term = fixture["term"]
    replaced_holidays = replaced_holidays or {}
    previous_starts = previous_starts or {}
    timestamp = datetime.combine(date.fromisoformat(term["starts_on"]), time.min, tzinfo=UTC)
    reference_ids = {}
    for form in ("present", "remote"):
        if form not in terms:
            continue
        term_id = terms[form]
        replaced_holiday = replaced_holidays.get(term_id)
        previous_start = previous_starts.get(term_id)
        cutoff = previous_start.isoformat() if previous_start else None
        calendar_changed = replaced_holiday is not None or previous_start is not None
        if not create_missing and not calendar_changed:
            continue
        cohort_ids = [
            groups[row["id"]]
            for row in sorted(fixture["groups"], key=lambda row: row["id"])
            if row["study_form"] == form and not row.get("copy")
        ]
        name = f"Synthetic autumn {term['academic_year_start']} reference · {form}"
        if calendar_changed and db.scalar(select(m.ScheduleVersion.id).where(
            m.ScheduleVersion.term_id == term_id, m.ScheduleVersion.name != name,
        ).limit(1)) is not None:
            raise RuntimeError(f"Cannot correct the {form} demo calendar while the term has custom schedules")
        references = list(db.scalars(select(m.ScheduleVersion).where(
            m.ScheduleVersion.term_id == term_id, m.ScheduleVersion.name == name,
        )))
        pointers = list(db.scalars(select(m.PublishedGroup).where(
            m.PublishedGroup.term_id == term_id, m.PublishedGroup.course_group_id.in_(cohort_ids),
        )))
        if references:
            if (len(references) != 1 or references[0].status != "published"
                    or set(references[0].cohort_ids) != set(cohort_ids)
                    or len(pointers) != len(cohort_ids)
                    or any(pointer.version_id != references[0].id for pointer in pointers)):
                raise RuntimeError(f"Cannot reuse the {form} demo reference because its publication differs")
            version = references[0]
            if not calendar_changed:
                reference_ids[form] = version.id
                continue
        else:
            if not create_missing:
                continue
            if pointers:
                raise RuntimeError(f"Cannot publish the {form} demo reference because a cohort already has a published timetable")
            version = m.ScheduleVersion(
                term_id=term_id, name=name, cohort_ids=cohort_ids, created_at=timestamp,
            )
            db.add(version)
            db.flush()

        snapshot = build_snapshot(db, version, materialize=not references)
        occurrences = defaultdict(list)
        for row in sorted(snapshot["occurrences"], key=lambda row: row["ordinal"]):
            occurrences[row["component_id"]].append(row["id"])
        assignments = []
        for component_id, identifiers in occurrences.items():
            references_for_component = lessons[component_id]
            if references and cutoff:
                # Keep the original ordinal-to-placement mapping, then assign the new pairs.
                references_for_component = sorted(references_for_component, key=lambda row: row["day"] < cutoff)
            if len(identifiers) != len(references_for_component):
                raise RuntimeError(f"The {form} demo reference does not match the coursework for component {component_id}")
            for occurrence_id, placement in zip(identifiers, references_for_component, strict=True):
                pattern = series[placement["series_id"]]
                slot = pattern["slot"]
                room_id = pattern["room_id"]
                assignments.append({
                    "occurrence_id": occurrence_id,
                    "day": placement["day"],
                    "slot": slot,
                    "room_id": rooms[room_id] if room_id is not None else None,
                    "starts_at": pairs[slot]["starts_at"],
                    "ends_at": pairs[slot]["ends_at"],
                    "cancelled": placement["cancelled"],
                })
        report = validate(snapshot, assignments)
        if not report["complete"]:
            issues = dict(Counter(issue["code"] for issue in report["issues"]))
            raise RuntimeError(f"The {form} demo reference failed schedule validation: {issues}")

        models = [assignment_model(version.id, item) for item in assignments]
        version.report = report
        version.configuration = publication_configuration(snapshot)
        version.revision += 1
        reference_ids[form] = version.id
        if references:
            _correct_reference_calendar(db, version, models, replaced_holiday, previous_start)
            record_audit(db, actor_id, "schedule.demo_calendar_corrected", "schedule", version.id,
                         before={"holiday": replaced_holiday.isoformat() if replaced_holiday else None,
                                 "starts_on": previous_start.isoformat() if previous_start else term["starts_on"]},
                         after={"holidays": list(term["holidays"]), "starts_on": term["starts_on"]})
            db.flush()
            continue

        db.add_all(models)
        db.add_all(m.PublishedGroup(
            term_id=term_id, course_group_id=identifier, version_id=version.id,
        ) for identifier in cohort_ids)
        version.status = "published"
        version.published_at = timestamp
        record_audit(db, actor_id, "schedule.published", "schedule", version.id,
                     before={"status": "draft"}, after={"status": "published", "cohort_ids": cohort_ids})
        db.flush()
    return reference_ids


def _correct_reference_calendar(db, version, expected, old_holiday, previous_start):
    saved = {row.occurrence_id: row for row in db.scalars(select(m.Assignment).where(
        m.Assignment.version_id == version.id,
    ))}

    def placement(row):
        return row.day, row.slot, row.room_id, row.starts_at, row.ends_at, row.pinned

    existing = [row for row in expected if previous_start is None or row.day >= previous_start]
    if saved.keys() != {row.occurrence_id for row in existing} or any(
        placement(saved[row.occurrence_id]) != placement(row)
        or saved[row.occurrence_id].cancelled != (row.day == old_holiday if old_holiday else row.cancelled)
        for row in existing
    ):
        raise RuntimeError(f"Cannot correct the demo calendar because reference {version.id} has changed")
    for row in existing:
        saved[row.occurrence_id].cancelled = row.cancelled
    if previous_start:
        db.add_all(row for row in expected if row.day < previous_start)
