"""The same candidate validation powers manual moves and suggestion dry runs."""

from fastapi import HTTPException
from sqlalchemy import select

from app.calendar.rules import lesson_slot
from app.db import models as m
from app.scheduling.snapshot import build_snapshot, record
from app.scheduling.validation import validate


def move_candidate(db, version, occurrence_id, body):
    snapshot = build_snapshot(db, version)
    if occurrence_id not in {o["id"] for o in snapshot["occurrences"]}:
        raise HTTPException(422, "invalid_occurrence")
    try:
        start, end = lesson_slot(snapshot["calendar"], body.slot)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    moved = {
        "occurrence_id": occurrence_id,
        "day": body.day.isoformat(),
        "slot": body.slot,
        "room_id": body.room_id,
        "starts_at": start,
        "ends_at": end,
        "pinned": body.pinned,
        "cancelled": snapshot["term"]["holiday_policy"] == "exempt"
        and any(h["day"] == body.day.isoformat() for h in snapshot["holidays"]),
    }
    # The selected lesson may move/unpin; every other pin remains authoritative.
    snapshot["pins"] = [p for p in snapshot["pins"] if p["occurrence_id"] != occurrence_id]
    rows = list(db.scalars(select(m.Assignment).where(m.Assignment.version_id == version.id)))
    existing = next((a for a in rows if a.occurrence_id == occurrence_id), None)
    if moved["cancelled"] and not (existing and existing.cancelled and existing.day == body.day):
        raise HTTPException(409, "manual_holiday_move")
    candidates = [record(a) for a in rows if a.occurrence_id != occurrence_id] + [moved]
    report = validate(snapshot, candidates)
    rule_blocking = []
    if snapshot.get("rules"):
        # Timetable rule issues have no occurrence: block the ones this move creates
        # or makes worse, never the ones the timetable already had.
        before = _rule_issues(validate(snapshot, [record(a) for a in rows]))
        rule_blocking = [
            issue for key, issue in _rule_issues(report).items()
            if key not in before or _worse(issue, before[key])
        ]
    # Issues without an occurrence (pe_missing, teaching_week_count_mismatch,
    # configuration_unconfirmed, ...) come from the catalog, not from placements:
    # no move can cause or fix them, so they do not block one.
    blocking = [issue for issue in report["issues"]
                if occurrence_id in (issue.get("occurrence_id"), issue.get("other_occurrence_id"))]
    return existing, moved, report, blocking + rule_blocking


def _rule_issues(report):
    return {
        (issue["code"], issue.get("audience"), issue.get("teacher_id"), issue["day"]): issue
        for issue in report["issues"]
        if issue["code"].startswith("rule_")
    }


def _worse(issue, before):
    # More lessons, more too-long gaps or a longer gap each make a rule issue worse.
    return any(issue.get(field, 0) > before.get(field, 0) for field in ("actual", "longest"))
