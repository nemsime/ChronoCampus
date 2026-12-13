"""Bounded published reads. No ORM identity-map or response cache is consulted."""

import base64
import hashlib
import json
from datetime import date, time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import and_, case, false, func, or_, select, true
from sqlalchemy.orm import Session

from app.accounts.dependencies import COOKIE
from app.accounts.grouping_settings import ROSTER_KEY, roster_setting
from app.accounts.roles import ADMIN, DEAN, LECTURER, ROLES, STUDENT
from app.accounts.roster_models import StudentEnrollment
from app.calendar.rules import lesson_slot, parity
from app.core.config import get_settings
from app.core.security import token_hash
from app.db import models as m
from app.db.session import get_db
from app.db.utc import utc_now

router = APIRouter(tags=["scheduling"])
PRIVATE = {"Cache-Control": "private, no-store"}
FILTERS = ("term_id", "course_group_id", "teacher_id", "room_id", "subject_id", "lesson_type")
A, W = m.Assignment.__table__, m.Workload.__table__
Occurrences, P = m.Occurrence.__table__, m.PublishedGroup.__table__
V, T = m.ScheduleVersion.__table__, m.Term.__table__
S, U = m.Subject.__table__, m.Account.__table__
G, R = m.CourseGroup.__table__, m.Room.__table__
SG, LG = m.SmallGroup.__table__, m.LabGroup.__table__
M, C = m.Major.__table__, m.CalendarConfig.__table__


def student_group_confirmed():
    confirmed = select(StudentEnrollment.account_id).where(
        StudentEnrollment.account_id == U.c.id,
        StudentEnrollment.course_group_id == U.c.course_group_id,
        StudentEnrollment.confirmed == true(),
    ).correlate(U).exists()
    return case((confirmed, 1), else_=0).label("student_group_confirmed")


def stored_roster_setting():
    return (select(m.SystemSetting.value).where(m.SystemSetting.key == ROSTER_KEY)
            .scalar_subquery().label("roster_setting"))


def account_scope(account, db):
    scope = {key: getattr(account, key, None) for key in (
        "id", "role", "course_group_id", "small_group_id", "lab_group_id", "faculty_id"
    )}
    if account.role == STUDENT:
        # Read the roster switch and, with rosters on, reload membership after the
        # write caller takes the schedule lock: one SELECT for both.
        row = dict(db.execute(select(
            U.c.course_group_id, U.c.small_group_id, U.c.lab_group_id,
            student_group_confirmed(), stored_roster_setting(),
        ).where(U.c.id == account.id)).mappings().one())
        if roster_setting(row.pop("roster_setting"), get_settings()):
            scope.update(row)
    return scope


def fresh_scope(db, request):
    # End the previous read transaction too: a snapshot-isolated connection must
    # not revalidate against its original snapshot. These endpoints never write.
    db.rollback()
    sessions = m.UserSession.__table__
    statement = (
        select(U.c.id, U.c.role, U.c.course_group_id, U.c.small_group_id,
               U.c.lab_group_id, U.c.faculty_id, U.c.must_change_password,
               select(m.DataRevision.revision).where(m.DataRevision.id == 1)
               .scalar_subquery().label("revision"),
               # One round trip: the roster switch and roster confirmation come along.
               stored_roster_setting(), student_group_confirmed())
        .join(sessions, sessions.c.user_id == U.c.id)
        .where(sessions.c.session_token == token_hash(request.cookies.get(COOKIE, "")),
               sessions.c.is_revoked == false(), sessions.c.expires_at > utc_now(),
               U.c.is_active == true(), U.c.email_verified == true(),
               U.c.role.in_(ROLES))
    )
    row = db.execute(statement).mappings().first()
    if row is None:
        raise HTTPException(401, "authentication_required", headers=PRIVATE)
    if row["must_change_password"]:
        raise HTTPException(403, "password_change_required", headers=PRIVATE)
    if row["revision"] is None:
        raise HTTPException(503, "revision_unavailable", headers=PRIVATE)
    scope = dict(row)
    if not roster_setting(scope.pop("roster_setting"), get_settings()):
        # Rosters off: membership needs no roster confirmation.
        del scope["student_group_confirmed"]
    return scope


def dean_scope_predicate(scope):
    if scope.get("faculty_id") is None:
        return true()
    return W.c.course_group_id.in_(
        select(G.c.id).join(M, M.c.id == G.c.major_id)
        .where(M.c.faculty_id == scope["faculty_id"])
    )


def authorized(scope):
    if scope["role"] == ADMIN:
        return true()
    if scope["role"] == DEAN:
        return dean_scope_predicate(scope)
    if scope["role"] == LECTURER:
        return W.c.teacher_id == scope["id"]
    if scope["role"] != STUDENT or not scope["course_group_id"]:
        return false()
    predicate = W.c.course_group_id == scope["course_group_id"]
    if "student_group_confirmed" in scope:
        if not scope["student_group_confirmed"]:
            return false()
        practical = W.c.small_group_id.is_(None)
        if scope["small_group_id"] is not None:
            practical = or_(practical, W.c.small_group_id == scope["small_group_id"])
        if scope["lab_group_id"] is None:
            # Roster import assigns practical subgroups only. Until a lab group is
            # assigned, show every lab the student may belong to (labs inside the
            # own subgroup and the cohort's independent labs), as the non-strict
            # rule does, instead of hiding all labs.
            return and_(predicate, practical)
        lab = or_(W.c.lab_group_id.is_(None), W.c.lab_group_id == scope["lab_group_id"])
        return and_(predicate, practical, lab)
    if scope["small_group_id"]:
        same_small = W.c.small_group_id == scope["small_group_id"]
        if scope["lab_group_id"]:
            same_small = and_(same_small, or_(W.c.lab_group_id.is_(None),
                                              W.c.lab_group_id == scope["lab_group_id"]))
        predicate = and_(predicate, or_(W.c.small_group_id.is_(None), same_small))
    if scope["lab_group_id"]:
        # A direct lab partition has an independent membership, even when the
        # student has a practical subgroup as well. Retain broad legacy rows.
        independent = select(LG.c.id).where(
            LG.c.id == W.c.lab_group_id, LG.c.small_group_id.is_(None)
        ).correlate(W).exists()
        predicate = and_(predicate, or_(~independent, W.c.lab_group_id == scope["lab_group_id"]))
    return predicate


def source(scope, version_id=None):
    joined = (A.join(Occurrences, A.c.occurrence_id == Occurrences.c.id)
              .join(W, Occurrences.c.component_id == W.c.id))
    if version_id is None:
        joined = joined.join(P, and_(P.c.version_id == A.c.version_id,
                                    P.c.course_group_id == W.c.course_group_id,
                                    P.c.term_id == W.c.term_id))
        joined = joined.join(V, V.c.id == A.c.version_id)
    else:
        joined = joined.join(V, and_(V.c.id == A.c.version_id,
                                     V.c.id == version_id,
                                     W.c.term_id == V.c.term_id))
    return (joined.join(T, T.c.id == V.c.term_id)
            .join(S, S.c.id == W.c.subject_id)
            .outerjoin(U, U.c.id == W.c.teacher_id)
            .join(G, G.c.id == W.c.course_group_id)
            .outerjoin(R, R.c.id == A.c.room_id)
            .outerjoin(SG, SG.c.id == W.c.small_group_id)
            .outerjoin(LG, LG.c.id == W.c.lab_group_id))


def filters(start: date | None = None, end: date | None = None,
            term_id: int | None = None, course_group_id: int | None = None,
            teacher_id: int | None = None, room_id: int | None = None,
            subject_id: int | None = None, lesson_type: str | None = Query(None, max_length=20)):
    return dict(start=start, end=end, term_id=term_id, course_group_id=course_group_id,
                teacher_id=teacher_id, room_id=room_id, subject_id=subject_id,
                lesson_type=lesson_type)


def selection(scope, values, version_id=None):
    statement = select(*A.c, W.c.id.label("component_id"), W.c.term_id,
                       T.c.name.label("term"), W.c.subject_id, S.c.name.label("subject"),
                       W.c.teacher_id, U.c.display_name.label("teacher"),
                       W.c.course_group_id, G.c.group_code.label("group"),
                       W.c.small_group_id, W.c.lab_group_id, SG.c.label.label("small_group"),
                       LG.c.label.label("lab_group"), R.c.room_number.label("room"),
                       W.c.lesson_type, V.c.configuration, T.c.starts_on)
    statement = statement.select_from(source(scope, version_id)).where(authorized(scope))
    if values.get("_cohort_ids") is not None:
        statement = statement.where(W.c.course_group_id.in_(values["_cohort_ids"]))
    for key in FILTERS:
        if values.get(key) is not None:
            statement = statement.where((A.c[key] if key == "room_id" else W.c[key]) == values[key])
    if values.get("start"):
        statement = statement.where(A.c.day >= values["start"])
    if values.get("end"):
        statement = statement.where(A.c.day <= values["end"])
    return statement


def fingerprint(scope, values, version_id=None):
    return hashlib.sha256(json.dumps([scope, values, version_id], sort_keys=True, default=str).encode()).hexdigest()


def decode_cursor(cursor, expected):
    try:
        if len(cursor) > 2048:
            raise ValueError()
        payload = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise ValueError()
        day, starts, occurrence, identifier = payload["last"]
        key = (date.fromisoformat(day), time.fromisoformat(starts), occurrence, identifier)
        if (type(occurrence) is not int or type(identifier) is not int
                or not 1 <= occurrence <= 2**31 - 1 or not 1 <= identifier <= 2**31 - 1
                or key[1].tzinfo is not None):
            raise ValueError()
        if payload["scope"] != expected:
            raise HTTPException(409, "stale_cursor", headers=PRIVATE)
        return key
    except (ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        raise HTTPException(422, "invalid_cursor", headers=PRIVATE) from None


def materialize(db, scope, values, limit, cursor=None, version_id=None):
    signature = fingerprint(scope, values, version_id)
    statement = selection(scope, values, version_id)
    columns = (A.c.day, A.c.starts_at, A.c.occurrence_id, A.c.id)
    if cursor is not None:
        last = decode_cursor(cursor, signature)
        statement = statement.where(or_(*[
            and_(*(columns[j] == last[j] for j in range(i)), columns[i] > last[i])
            for i in range(4)
        ]))
    rows = db.execute(statement.order_by(*columns).limit(limit + 1)).mappings().all()
    items = []
    for row in rows[:limit]:
        item = dict(row)
        configuration = item.pop("configuration") or {}
        start = configuration.get("term", {}).get("starts_on") or item["starts_on"]
        item.pop("starts_on")
        item["parity"] = parity(start, item["day"])
        items.append(item)
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        payload = {"v": 1, "scope": signature, "last": [str(last["day"]), str(last["starts_at"]),
                                                           last["occurrence_id"], last["id"]]}
        next_cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return {"items": items, "next_cursor": next_cursor, "revision": scope["revision"]}


def consistent(db, request, response, operation):
    response.headers["Cache-Control"] = "private, no-store"
    for _ in range(2):
        scope = fresh_scope(db, request)
        try:
            result = operation(scope)
        except HTTPException as error:
            # Even a materialized overflow/error must not bypass revocation.
            if fresh_scope(db, request) != scope:
                continue
            error.headers = {**(error.headers or {}), **PRIVATE}
            raise
        if fresh_scope(db, request) == scope:
            return result
    raise HTTPException(409, "schedule_changed", headers=PRIVATE)


@router.get("/schedule/page")
def schedule_page(request: Request, response: Response, start: date, end: date,
                  limit: int = Query(100, ge=1, le=500),
                  cursor: str | None = Query(None, max_length=2048),
                  values: dict = Depends(filters), db: Session = Depends(get_db)):
    if not 0 <= (end - start).days <= 30:
        raise HTTPException(422, "schedule_range_required", headers=PRIVATE)
    values = {**values, "start": start, "end": end, "limit": limit}
    return consistent(db, request, response,
                      lambda scope: materialize(db, scope, values, limit, cursor))


@router.get("/schedule")
def published_schedule(request: Request, response: Response, values: dict = Depends(filters),
                       db: Session = Depends(get_db)):
    if values["start"] and values["end"] and values["end"] < values["start"]:
        raise HTTPException(422, "schedule_range_required", headers=PRIVATE)

    def read(scope):
        result = materialize(db, scope, values, 500)
        if result["next_cursor"]:
            raise HTTPException(422, "pagination_required", headers=PRIVATE)
        return result["items"]

    return consistent(db, request, response, read)


def pair_label(slot, hours):
    """The academic hours a pair covers ("3–4" for pair 2 of two-hour pairs)."""
    if not hours:
        return str(slot)
    first, last = (slot - 1) * hours + 1, slot * hours
    return str(first) if first == last else f"{first}–{last}"


def grid_configuration(calendar, occupied_slots=()):
    """Calendar-derived display metadata, including extra slots actually in use."""
    ordinary = calendar.get("ordinary_slots", 0)
    hours = calendar.get("academic_hours_per_lesson") or None
    numbers = sorted(set(range(1, ordinary + 1)) | set(occupied_slots))
    slots = []
    for number in numbers:
        try:
            start, end = lesson_slot(calendar, number)
        except (ValueError, KeyError, TypeError):
            continue
        slots.append({"slot": number, "starts_at": start, "ends_at": end,
                      "label": pair_label(number, hours)})
    return {"weekdays": calendar.get("weekdays", []), "ordinary_slots": ordinary,
            "academic_hours_per_lesson": hours, "slots": slots}


def facets(db, scope, version_id=None):
    choices = {}
    joined = source(scope, version_id)
    allowed = authorized(scope)
    if version_id is not None:
        cohorts = db.scalar(select(V.c.cohort_ids).where(V.c.id == version_id)) or []
        allowed = and_(allowed, W.c.course_group_id.in_(cohorts))
    for key, identifier, label in (
        ("term_id", W.c.term_id, T.c.name),
        ("course_group_id", W.c.course_group_id, G.c.group_code),
        ("teacher_id", W.c.teacher_id, U.c.display_name),
        ("room_id", A.c.room_id, R.c.room_number),
        ("subject_id", W.c.subject_id, S.c.name),
        ("lesson_type", W.c.lesson_type, W.c.lesson_type),
    ):
        ordering = (label,) if label is identifier else (label, identifier)
        statement = (select(identifier.label("id"), label.label("label"))
                     .select_from(joined).where(allowed, identifier.is_not(None)).distinct()
                     .order_by(*ordering))
        choices[key] = [dict(row) for row in db.execute(statement).mappings()]
    bounds = db.execute(select(func.min(A.c.day), func.max(A.c.day))
                        .select_from(joined).where(allowed)).one()
    # One joined query for calendar metadata; never fetch calendars per lesson.
    columns = [column.label("calendar_" + column.name) for column in C.c]
    metadata = db.execute(
        select(T.c.id.label("term_id"), V.c.configuration, A.c.slot, *columns)
        .select_from(joined.join(C, C.c.id == T.c.calendar_id))
        .where(allowed).distinct().order_by(T.c.id, A.c.slot)
    ).mappings()
    grid = {}
    for row in metadata:
        calendar = {column.name: row["calendar_" + column.name] for column in C.c}
        calendar = (row["configuration"] or {}).get("calendar") or calendar
        key = str(row["term_id"])
        existing = grid.get(key, {})
        occupied = [slot["slot"] for slot in existing.get("slots", [])] + [row["slot"]]
        grid[key] = grid_configuration(calendar, occupied)
    # An empty draft still needs a term, group and calendar for general proposals.
    if version_id is not None and not grid:
        row = db.execute(
            select(T.c.id.label("term_id"), T.c.name.label("term"), V.c.configuration,
                   V.c.cohort_ids, *columns)
            .select_from(V.join(T, T.c.id == V.c.term_id).join(C, C.c.id == T.c.calendar_id))
            .where(V.c.id == version_id)
        ).mappings().first()
        if row:
            calendar = {column.name: row["calendar_" + column.name] for column in C.c}
            calendar = (row["configuration"] or {}).get("calendar") or calendar
            grid[str(row["term_id"])] = grid_configuration(calendar)
            choices["term_id"] = [{"id": row["term_id"], "label": row["term"]}]
            groups = select(G.c.id, G.c.group_code.label("label")).join(M, M.c.id == G.c.major_id)
            groups = groups.where(G.c.id.in_(row["cohort_ids"] or []))
            if scope["role"] == DEAN and scope.get("faculty_id") is not None:
                groups = groups.where(M.c.faculty_id == scope["faculty_id"])
            choices["course_group_id"] = [dict(item) for item in db.execute(groups).mappings()]
    return {"filters": choices, "date_bounds": {"start": bounds[0], "end": bounds[1]},
            "grid": grid, "revision": scope["revision"]}


@router.get("/schedule/facets")
def schedule_facets(request: Request, response: Response, db: Session = Depends(get_db)):
    return consistent(db, request, response, lambda scope: facets(db, scope))


@router.get("/schedule/template")
def semester_template(request: Request, response: Response,
                      group_id: int | None = None, version_id: int | None = None,
                      values: dict = Depends(filters), db: Session = Depends(get_db)):
    from app.scheduling.snapshot import record
    from app.scheduling.template import derive_template

    def read(scope):
        if version_id is not None and scope['role'] not in {ADMIN, DEAN}:
            raise HTTPException(403, "published_schedule_only", headers=PRIVATE)
        if version_id is not None:
            from app.review.service import require_version
            require_version(db, version_id, scope)
        # Dates must not truncate a semester series before classification.
        selected = {**values, 'start': None, 'end': None}
        if group_id is not None:
            selected['course_group_id'] = group_id
        # Filter room/type/teacher AFTER derivation so moves are not misclassified.
        query_values = {k: v for k, v in selected.items()
                        if k not in {'room_id', 'subject_id', 'lesson_type'}}
        rows = db.execute(selection(scope, query_values, version_id).order_by(A.c.day, A.c.id).limit(20001)).mappings().all()
        if len(rows) > 20000:
            raise HTTPException(422, "template_scope_too_large", headers=PRIVATE)
        from app.scheduling.changes import metadata, missing_template_rows
        rows = list(rows) + missing_template_rows(db, scope, query_values, version_id)
        if len(rows) > 20000:
            raise HTTPException(422, "template_scope_too_large", headers=PRIVATE)
        batches = {}
        for row in rows:
            batches.setdefault((row['version_id'], row['term_id']), []).append(dict(row))
        semesters = []
        for (vid, tid), assignments in batches.items():
            term = db.get(m.Term, tid)
            configuration = assignments[0].get('configuration') or {}
            term_data = configuration.get('term') or record(term)
            config = dict(configuration.get('calendar') or record(db.get(m.CalendarConfig, term.calendar_id)))
            config['periods'] = configuration.get('periods')
            if config['periods'] is None:
                config['periods'] = [record(p) for p in db.scalars(select(m.TeachingPeriod).where(m.TeachingPeriod.term_id == tid))]
            _, config['overrides'] = metadata(db, vid)
            config['disruptions'] = [record(d) for d in db.scalars(select(m.Disruption).where(m.Disruption.version_id == vid))]
            holidays = configuration.get('holiday_days')
            if holidays is None:
                holidays = [record(h) for h in db.scalars(select(m.Holiday).where(m.Holiday.term_id == tid))]
            clean = [{k: v for k, v in row.items() if k not in {'configuration', 'starts_on'}} for row in assignments]
            derived = derive_template(clean, term_data, holidays, config)
            for key in derived:
                derived[key] = [row for row in derived[key] if all(
                    selected.get(f) is None or row.get(f) == selected[f]
                    for f in ('room_id', 'subject_id', 'lesson_type'))]
            semesters.append(dict(term_id=tid, version_id=vid, term=term.name,
                                  grid=grid_configuration(config, [r['slot'] for r in clean]), **derived))
        return dict(semesters=semesters, revision=scope['revision'])

    def stable_read(scope):
        if version_id is None:
            return read(scope)
        if scope['role'] not in {ADMIN, DEAN}:
            raise HTTPException(403, "published_schedule_only", headers=PRIVATE)
        from app.review.router import stable_version
        return stable_version(db, version_id, scope, lambda version: read(scope))

    return consistent(db, request, response, stable_read)
