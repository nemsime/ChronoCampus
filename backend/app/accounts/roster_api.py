from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StrictBool,
    StringConstraints,
)
from sqlalchemy import false, select, true
from sqlalchemy.orm import Session

from app.accounts import dependencies, roster
from app.accounts.dependencies import administrator, current_user
from app.accounts.grouping_settings import (
    MAX_SUBGROUP_SIZE,
    GroupingMode,
    grouping_config,
    roster_enabled,
    save_grouping_config,
    save_roster_enabled,
)
from app.accounts.roles import ADMIN, DEAN, STUDENT
from app.accounts.roster_models import StudentEnrollment, StudentTransfer
from app.db.models import Account, CourseGroup, SmallGroup, Term
from app.db.session import get_db, lock_revision
from app.observability.audit import record_audit

router = APIRouter(tags=["student roster"])


class RosterInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportInput(RosterInput):
    term_id: PositiveInt
    csv: str = Field(max_length=2_000_000)


class EnrollmentInput(RosterInput):
    small_group_id: PositiveInt


class TransferInput(EnrollmentInput):
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]


SubgroupSize = Annotated[int, Field(ge=1, le=MAX_SUBGROUP_SIZE)]


class GroupingSettingsInput(RosterInput):
    grouping_mode: GroupingMode
    subgroup_max_size: SubgroupSize
    course_sizes: dict[PositiveInt, SubgroupSize] = Field(
        # Stored as one JSON value in an NVARCHAR(4000) column.
        default={},
        max_length=200,
    )
    transfers_enabled: bool = True
    transfers_need_approval: bool = True


class RosterModeInput(RosterInput):
    enabled: StrictBool


class DecisionInput(RosterInput):
    ids: list[PositiveInt] = Field(min_length=1, max_length=100)
    approve: bool


def _student(account: Account = Depends(current_user)) -> Account:
    if account.role != STUDENT:
        raise HTTPException(403, "student_required")
    return account


def _staff(account: Account = Depends(current_user)) -> Account:
    if account.role not in {ADMIN, DEAN}:
        raise HTTPException(403, "student_groups_staff_required")
    return account


def _settings(db: Session):
    settings = dependencies.get_settings()
    if not roster_enabled(db, settings):
        raise HTTPException(409, "strict_student_groups_disabled")
    return settings


def _groups(db: Session, course_ids: set[int]):
    if not course_ids:
        return []
    return db.scalars(
        select(SmallGroup)
        .where(SmallGroup.course_group_id.in_(course_ids))
        .order_by(SmallGroup.course_group_id, SmallGroup.id)
    ).all()


def _config(db: Session):
    return grouping_config(db, dependencies.get_settings())


def _config_data(db: Session) -> dict:
    return _config(db).data()


def _group_data(group: SmallGroup) -> dict:
    return {"id": group.id, "label": group.label, "capacity": group.capacity}


@router.get("/student-groups/me")
def student_groups(db: Session = Depends(get_db), student: Account = Depends(_student)):
    enabled = roster_enabled(db, dependencies.get_settings())
    enrollment = db.get(StudentEnrollment, student.id) if enabled else None
    confirmed = roster.enrollment_confirmed(student, enrollment)
    groups = _groups(db, {student.course_group_id}) if confirmed else []
    assigned = next(
        (group for group in groups if group.id == student.small_group_id), None
    )
    requests = []
    if confirmed:
        requests = [
            {
                "id": row.id,
                "status": row.status,
                "reason": row.reason,
                "target_label": label,
            }
            for row, label in db.execute(
                select(StudentTransfer, SmallGroup.label)
                .join(SmallGroup, StudentTransfer.target_group_id == SmallGroup.id)
                .where(StudentTransfer.account_id == student.id)
                .order_by(StudentTransfer.id.desc())
                .limit(100)
            )
        ]
    return {
        "enabled": enabled,
        "confirmed": confirmed,
        "needs_subgroup": bool(groups and assigned is None),
        "pending": enabled and not confirmed,
        "current_group_id": assigned.id if assigned else None,
        "current_group_label": assigned.label if assigned else None,
        "groups": [_group_data(group) for group in groups],
        "requests": requests,
        "transfers_enabled": _config(db).transfers_enabled,
    }


@router.post("/student-groups/transfers")
def submit_transfer(
    body: TransferInput,
    db: Session = Depends(get_db),
    student: Account = Depends(_student),
):
    lock_revision(db, changed=False)
    _settings(db)
    db.refresh(student)
    config = _config(db)
    if not config.transfers_enabled:
        raise HTTPException(409, "transfers_disabled")
    transfer = roster.request_transfer(db, student, body.small_group_id, body.reason)
    record_audit(
        db,
        student,
        "student_group.transfer_requested",
        "student_transfers",
        transfer.id,
    )
    if not config.transfers_need_approval:
        roster.auto_approve_transfer(
            db, student, transfer, config.size_for(student.course_group_id)
        )
        if transfer.status == "approved":
            record_audit(
                db,
                student,
                "student_group.transfer_approved",
                "student_transfers",
                transfer.id,
            )
    db.commit()
    return {"id": transfer.id, "status": transfer.status}


@router.get("/student-roster/options")
def roster_options(db: Session = Depends(get_db), actor: Account = Depends(_staff)):
    if not roster_enabled(db, dependencies.get_settings()):
        return {
            "enabled": False,
            "terms": [],
            "groups": [],
            "subgroups": [],
            "grouping": _config_data(db),
        }
    courses = db.scalars(
        roster.scoped_courses(actor).order_by(CourseGroup.group_code)
    ).all()
    return {
        "enabled": True,
        "grouping": _config_data(db),
        "terms": [
            {"id": term.id, "name": term.name}
            for term in db.scalars(
                select(Term).order_by(Term.starts_on.desc(), Term.id.desc())
            )
        ],
        "groups": [
            {"id": course.id, "group_code": course.group_code} for course in courses
        ],
        "subgroups": [
            {**_group_data(group), "course_group_id": group.course_group_id}
            for group in _groups(db, {course.id for course in courses})
        ],
    }


@router.get("/student-roster/requests")
def pending_requests(db: Session = Depends(get_db), actor: Account = Depends(_staff)):
    _settings(db)
    courses = roster.scoped_courses(actor).with_only_columns(CourseGroup.id)
    learners = (
        select(StudentEnrollment, Account)
        .join(Account, StudentEnrollment.account_id == Account.id)
        .where(
            StudentEnrollment.course_group_id.in_(courses),
            Account.is_active == true(),
            Account.email_verified == true(),
            Account.role == STUDENT,
        )
    )
    return {
        "enrollments": [
            {
                "id": row.account_id,
                "display_name": account.display_name,
                "email": account.email,
                "course_group_id": row.course_group_id,
            }
            for row, account in db.execute(
                learners.where(StudentEnrollment.confirmed == false()).order_by(
                    StudentEnrollment.account_id
                )
            )
        ],
        "transfers": [
            {
                "id": transfer.id,
                "display_name": account.display_name,
                "course_group_id": row.course_group_id,
                "target_label": label,
                "reason": transfer.reason,
            }
            for row, account, transfer, label in db.execute(
                learners.add_columns(StudentTransfer, SmallGroup.label)
                .join(
                    StudentTransfer,
                    StudentTransfer.account_id == StudentEnrollment.account_id,
                )
                .join(SmallGroup, StudentTransfer.target_group_id == SmallGroup.id)
                .where(StudentTransfer.status == "pending")
                .order_by(StudentTransfer.id)
            )
        ],
    }


@router.post("/student-roster/import")
def upload_roster(
    body: ImportInput, db: Session = Depends(get_db), actor: Account = Depends(_staff)
):
    lock_revision(db, changed=False)
    settings = _settings(db)
    db.refresh(actor)
    _staff(actor)
    config = grouping_config(db, settings)
    result = roster.import_roster(
        db,
        actor,
        body.term_id,
        body.csv,
        config.size_for,
        settings.university_email_domains,
        manual=config.grouping_mode == "manual",
    )
    if result["imported"]:
        record_audit(db, actor, "student_roster.imported", "terms", body.term_id)
        db.commit()
    return result


@router.post("/student-roster/enrollments/{account_id}")
def assign_enrollment(
    account_id: PositiveInt,
    body: EnrollmentInput,
    db: Session = Depends(get_db),
    actor: Account = Depends(_staff),
):
    lock_revision(db, changed=False)
    settings = _settings(db)
    db.refresh(actor)
    _staff(actor)
    roster.approve_enrollment(
        db,
        actor,
        account_id,
        body.small_group_id,
        grouping_config(db, settings).size_for,
    )
    record_audit(db, actor, "student_roster.enrollment_approved", "users", account_id)
    db.commit()
    return {"id": account_id, "confirmed": True}


@router.post("/student-roster/transfers/decision")
def transfer_decision(
    body: DecisionInput,
    db: Session = Depends(get_db),
    actor: Account = Depends(_staff),
):
    lock_revision(db, changed=False)
    settings = _settings(db)
    db.refresh(actor)
    _staff(actor)
    ids = list(dict.fromkeys(body.ids))
    rows = roster.decide_transfers(
        db, actor, ids, body.approve, grouping_config(db, settings).size_for
    )
    for row in rows:
        record_audit(
            db,
            actor,
            f"student_group.transfer_{row.status}",
            "student_transfers",
            row.id,
        )
    db.commit()
    return {"updated": len(rows)}


@router.get("/student-roster/settings")
def grouping_settings(db: Session = Depends(get_db), actor: Account = Depends(_staff)):
    return _config_data(db)


@router.put("/student-roster/settings")
def update_grouping_settings(
    body: GroupingSettingsInput,
    db: Session = Depends(get_db),
    actor: Account = Depends(administrator),
):
    lock_revision(db, changed=False)
    db.refresh(actor)
    administrator(actor)
    known = set(
        db.scalars(select(CourseGroup.id).where(CourseGroup.id.in_(body.course_sizes)))
    )
    if known != set(body.course_sizes):
        raise HTTPException(422, "invalid_course_group")
    before = _config(db)
    save_grouping_config(db, actor, **body.model_dump())
    db.flush()
    after = _config(db)
    record_audit(
        db,
        actor,
        "student_roster.settings_updated",
        "system_settings",
        None,
        before=before.audit_values(),
        after=after.audit_values(),
    )
    db.commit()
    return after.data()


@router.put("/student-roster/mode")
def update_roster_mode(
    body: RosterModeInput,
    db: Session = Depends(get_db),
    actor: Account = Depends(administrator),
):
    lock_revision(db, changed=False)
    db.refresh(actor)
    administrator(actor)
    before = roster_enabled(db, dependencies.get_settings())
    save_roster_enabled(db, actor, body.enabled)
    if body.enabled and not before:
        roster.stage_open_registrations(db)
    elif before and not body.enabled:
        roster.release_pending_enrollments(db)
    record_audit(
        db,
        actor,
        "student_roster.mode_updated",
        "system_settings",
        None,
        before={"roster_enabled": before},
        after={"roster_enabled": body.enabled},
    )
    db.commit()
    return {"enabled": body.enabled}


@router.get("/student-roster/courses/{course_id}/students")
def course_students(
    course_id: PositiveInt,
    db: Session = Depends(get_db),
    actor: Account = Depends(_staff),
):
    _settings(db)
    students = roster.course_students(db, actor, course_id)
    size = _config(db).size_for(course_id)
    return {
        "students": students,
        "subgroups": [
            {
                **_group_data(group),
                "occupied": roster.subgroup_occupancy(db, group),
                "limit": min(group.capacity, size),
            }
            for group in _groups(db, {course_id})
        ],
    }


@router.post("/student-roster/students/{account_id}/subgroup")
def move_student(
    account_id: PositiveInt,
    body: EnrollmentInput,
    db: Session = Depends(get_db),
    actor: Account = Depends(_staff),
):
    lock_revision(db, changed=False)
    settings = _settings(db)
    db.refresh(actor)
    _staff(actor)
    previous = db.scalar(select(Account.small_group_id).where(Account.id == account_id))
    student = roster.move_student(
        db,
        actor,
        account_id,
        body.small_group_id,
        grouping_config(db, settings).size_for,
    )
    if student.small_group_id != previous:
        record_audit(db, actor, "student_group.moved", "users", account_id)
    db.commit()
    return {"id": student.id, "small_group_id": student.small_group_id}
