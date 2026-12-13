"""Persistent domain model. Legacy catalog names/keys remain stable during migration."""

from datetime import date, datetime, time, timedelta

from sqlalchemy import (
    CHAR,
    JSON,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Time,
    Unicode,
    UnicodeText,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, synonym

from app.db.utc import UTCDateTime, utc_now


class Base(DeclarativeBase):
    pass


class Faculty(Base):
    __tablename__ = "Faculty"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(150))
    code: Mapped[str] = mapped_column(Unicode(20), unique=True)


class Major(Base):
    __tablename__ = "Major"
    __table_args__ = (UniqueConstraint("major_code", "study_form"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    faculty_id: Mapped[int] = mapped_column(ForeignKey("Faculty.id"))
    name: Mapped[str] = mapped_column(Unicode(150))
    major_code: Mapped[int]
    study_form: Mapped[str] = mapped_column(Unicode(10))
    duration_yrs: Mapped[int]


class CourseGroup(Base):
    __tablename__ = "CourseGroup"
    id: Mapped[int] = mapped_column(primary_key=True)
    major_id: Mapped[int] = mapped_column(ForeignKey("Major.id"))
    admission_year: Mapped[int]
    group_code: Mapped[str] = mapped_column(Unicode(20), unique=True)
    capacity: Mapped[int]


class SmallGroup(Base):
    __tablename__ = "SmallGroup"
    __table_args__ = (UniqueConstraint("course_group_id", "label"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    course_group_id: Mapped[int] = mapped_column(ForeignKey("CourseGroup.id"))
    label: Mapped[str] = mapped_column(Unicode(50))
    capacity: Mapped[int]


class LabGroup(Base):
    __tablename__ = "LabGroup"
    __table_args__ = (
        CheckConstraint("small_group_id IS NOT NULL OR course_group_id IS NOT NULL", name="ck_lab_parent"),
        Index("uq_lab_nested_label", "small_group_id", "label", unique=True,
              sqlite_where=text("small_group_id IS NOT NULL"), mssql_where=text("small_group_id IS NOT NULL")),
        Index("uq_lab_independent_label", "course_group_id", "label", unique=True,
              sqlite_where=text("small_group_id IS NULL"), mssql_where=text("small_group_id IS NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    course_group_id: Mapped[int | None] = mapped_column(ForeignKey("CourseGroup.id"))
    small_group_id: Mapped[int | None] = mapped_column(ForeignKey("SmallGroup.id"))
    label: Mapped[str] = mapped_column(Unicode(50))
    capacity: Mapped[int]


class Building(Base):
    __tablename__ = "Building"
    id: Mapped[int] = mapped_column(primary_key=True)
    building_number: Mapped[int] = mapped_column(unique=True)
    name: Mapped[str | None] = mapped_column(Unicode(100))
    address: Mapped[str | None] = mapped_column(Unicode(200))


class Room(Base):
    __tablename__ = "Room"
    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("Building.id"))
    room_number: Mapped[str] = mapped_column(Unicode(20), unique=True)
    floor_number: Mapped[int]
    room_on_floor: Mapped[int]
    capacity: Mapped[int]
    room_type: Mapped[str] = mapped_column(Unicode(20))


class Equipment(Base):
    __tablename__ = "EquipmentType"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(100), unique=True)
    description: Mapped[str | None] = mapped_column(Unicode(500))


class RoomEquipment(Base):
    __tablename__ = "RoomEquipment"
    room_id: Mapped[int] = mapped_column(ForeignKey("Room.id"), primary_key=True)
    equipment_type_id: Mapped[int] = mapped_column(
        ForeignKey("EquipmentType.id"), primary_key=True
    )
    quantity: Mapped[int]


class LessonType(Base):
    __tablename__ = "LessonType"
    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(Unicode(20), unique=True)


class Subject(Base):
    __tablename__ = "Subject"
    __table_args__ = (UniqueConstraint("name", "lesson_type_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(150))
    # Legacy linkage remains readable. New curriculum components carry their own type.
    lesson_type_id: Mapped[int | None] = mapped_column(ForeignKey("LessonType.id"))


class Account(Base):
    __tablename__ = "User"
    __table_args__ = (Index("ix_user_faculty", "faculty_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(Unicode(255), unique=True)
    password_hash: Mapped[str] = mapped_column(Unicode(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    last_login: Mapped[datetime | None] = mapped_column(UTCDateTime)
    display_name: Mapped[str | None] = mapped_column(Unicode(150))
    role: Mapped[str | None] = mapped_column(String(20))
    must_change_password: Mapped[bool] = mapped_column(default=True)
    email_verified: Mapped[bool] = mapped_column(default=True)
    course_group_id: Mapped[int | None] = mapped_column(ForeignKey("CourseGroup.id"))
    small_group_id: Mapped[int | None] = mapped_column(ForeignKey("SmallGroup.id"))
    lab_group_id: Mapped[int | None] = mapped_column(ForeignKey("LabGroup.id"))
    faculty_id: Mapped[int | None] = mapped_column(ForeignKey("Faculty.id"))


class UserSession(Base):
    __tablename__ = "UserSession"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("User.id"))
    session_token: Mapped[str] = mapped_column(Unicode(500), unique=True)
    ip_address: Mapped[str | None] = mapped_column(Unicode(45))
    user_agent: Mapped[str | None] = mapped_column(Unicode(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    is_revoked: Mapped[bool] = mapped_column(default=False)


class ResetToken(Base):
    __tablename__ = "PasswordResetToken"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_prt_token_hash"),
                      Index("ix_prt_user_id", "user_id", "used"))
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("User.id", name="fk_prt_user", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(CHAR(64))
    # Compatibility for verification/outbox callers; the SQL column is hash-only.
    token = synonym("token_hash")
    purpose: Mapped[str] = mapped_column(String(20), default="reset")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


# Counters older than this restart; the io worker purges them after the same window.
RATE_LIMIT_WINDOW = timedelta(minutes=15)


class RateLimit(Base):
    __tablename__ = "AuthRateLimit"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    attempts: Mapped[int]


class CalendarConfig(Base):
    __tablename__ = "CalendarConfig"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(150))
    study_form: Mapped[str] = mapped_column(String(10))
    first_start: Mapped[time] = mapped_column(Time)
    lesson_minutes: Mapped[int]
    break_minutes: Mapped[int]
    break_overrides: Mapped[dict] = mapped_column(JSON, default=dict)
    weekdays: Mapped[list] = mapped_column(JSON, default=list)
    ordinary_slots: Mapped[int]
    operating_end: Mapped[time | None] = mapped_column(Time)
    academic_hours_per_lesson: Mapped[int | None]
    academic_hour_minutes: Mapped[int | None]
    teaching_weeks: Mapped[int] = mapped_column(default=16)
    confirmed: Mapped[bool] = mapped_column(default=False)
    quality_weights: Mapped[dict] = mapped_column(
        JSON,
        default=lambda: {
            "late_start": 1,
            "teacher_gaps": 1,
            "daily_overload": 1,
            "lecture_order": 1,
            "preferences": 1,
        },
    )
    cross_partition_overlap: Mapped[str] = mapped_column(String(24), default="assume_overlap",
                                                         server_default="assume_overlap")
    lecture_order: Mapped[str] = mapped_column(String(20), default="unconfirmed")


class Term(Base):
    __tablename__ = "AcademicTerm"
    __table_args__ = (CheckConstraint("ends_on >= starts_on", name="ck_term_dates"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(150))
    academic_year: Mapped[str] = mapped_column(Unicode(20))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    calendar_id: Mapped[int] = mapped_column(ForeignKey("CalendarConfig.id"))
    holiday_policy: Mapped[str] = mapped_column(String(20), default="exempt")
    confirmed: Mapped[bool] = mapped_column(default=False)
    search_seconds: Mapped[int] = mapped_column(default=60)


class TeachingPeriod(Base):
    __tablename__ = "TeachingPeriod"
    id: Mapped[int] = mapped_column(primary_key=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("AcademicTerm.id"))
    course_group_id: Mapped[int | None] = mapped_column(ForeignKey("CourseGroup.id"))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)


class Holiday(Base):
    __tablename__ = "CalendarHoliday"
    id: Mapped[int] = mapped_column(primary_key=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("AcademicTerm.id"))
    day: Mapped[date] = mapped_column(Date)
    name: Mapped[str] = mapped_column(Unicode(150))


class ExamWeek(Base):
    __tablename__ = "ExamWeek"
    __table_args__ = (
        CheckConstraint("ends_on >= starts_on", name="ck_exam_week_dates"),
        UniqueConstraint("term_id", "starts_on", name="uq_exam_week_start"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("AcademicTerm.id"))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)


class ExtraPermission(Base):
    __tablename__ = "ExtraLessonPermission"
    id: Mapped[int] = mapped_column(primary_key=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("AcademicTerm.id"))
    course_group_id: Mapped[int | None] = mapped_column(ForeignKey("CourseGroup.id"))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    weekday: Mapped[int | None]
    slots: Mapped[list] = mapped_column(JSON)
    from_time: Mapped[time] = mapped_column(Time)
    until_time: Mapped[time] = mapped_column(Time)
    reason: Mapped[str] = mapped_column(Unicode(500))


class Availability(Base):
    __tablename__ = "ResourceAvailability"
    id: Mapped[int] = mapped_column(primary_key=True)
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey("User.id"))
    room_id: Mapped[int | None] = mapped_column(ForeignKey("Room.id"))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    weekday: Mapped[int | None]
    parity: Mapped[str] = mapped_column(String(20), default="every")
    from_time: Mapped[time] = mapped_column(Time)
    until_time: Mapped[time] = mapped_column(Time)
    kind: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(Unicode(500))


class Workload(Base):
    __tablename__ = "CurriculumComponent"
    __table_args__ = (
        CheckConstraint("semester_hours > 0", name="ck_load_hours"),
        CheckConstraint(
            "(lesson_type = 'pe' AND teacher_id IS NULL AND small_group_id IS NULL "
            "AND lab_group_id IS NULL) OR (lesson_type <> 'pe' AND teacher_id IS NOT NULL)",
            name="ck_load_pe_resources",
        ),
        Index(
            "uq_load_pe_cohort",
            "term_id",
            "course_group_id",
            unique=True,
            sqlite_where=text("lesson_type = 'pe'"),
            mssql_where=text("lesson_type = 'pe'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("AcademicTerm.id"))
    course_group_id: Mapped[int] = mapped_column(ForeignKey("CourseGroup.id"))
    small_group_id: Mapped[int | None] = mapped_column(ForeignKey("SmallGroup.id"))
    lab_group_id: Mapped[int | None] = mapped_column(ForeignKey("LabGroup.id"))
    subject_id: Mapped[int] = mapped_column(ForeignKey("Subject.id"))
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey("User.id"))
    lesson_type: Mapped[str] = mapped_column(String(20))
    semester_hours: Mapped[int]
    assessment: Mapped[str] = mapped_column(String(20), default="none")
    equipment_ids: Mapped[list] = mapped_column(JSON, default=list)
    preferred_daily_max: Mapped[int | None]


class Occurrence(Base):
    __tablename__ = "LessonOccurrence"
    __table_args__ = (UniqueConstraint("component_id", "ordinal"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    component_id: Mapped[int] = mapped_column(ForeignKey("CurriculumComponent.id"))
    ordinal: Mapped[int]


class ScheduleVersion(Base):
    __tablename__ = "ScheduleVersion"
    id: Mapped[int] = mapped_column(primary_key=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("AcademicTerm.id"))
    name: Mapped[str] = mapped_column(Unicode(150))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    revision: Mapped[int] = mapped_column(default=1)
    cohort_ids: Mapped[list] = mapped_column(JSON)
    base_versions: Mapped[dict[str, int | None] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    report: Mapped[dict] = mapped_column(JSON, default=dict)
    configuration: Mapped[dict] = mapped_column(JSON, default=dict)


class Assignment(Base):
    __tablename__ = "LessonAssignment"
    __table_args__ = (UniqueConstraint("version_id", "occurrence_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("ScheduleVersion.id"))
    occurrence_id: Mapped[int] = mapped_column(ForeignKey("LessonOccurrence.id"))
    day: Mapped[date] = mapped_column(Date)
    slot: Mapped[int]
    starts_at: Mapped[time] = mapped_column(Time)
    ends_at: Mapped[time] = mapped_column(Time)
    room_id: Mapped[int | None] = mapped_column(ForeignKey("Room.id"))
    pinned: Mapped[bool] = mapped_column(default=False)
    cancelled: Mapped[bool] = mapped_column(default=False)


class PublishedGroup(Base):
    __tablename__ = "PublishedGroupSchedule"
    term_id: Mapped[int] = mapped_column(
        ForeignKey("AcademicTerm.id"), primary_key=True
    )
    course_group_id: Mapped[int] = mapped_column(
        ForeignKey("CourseGroup.id"), primary_key=True
    )
    version_id: Mapped[int] = mapped_column(ForeignKey("ScheduleVersion.id"))


class Disruption(Base):
    __tablename__ = "LessonDisruption"
    __table_args__ = (UniqueConstraint("version_id", "occurrence_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("ScheduleVersion.id"))
    occurrence_id: Mapped[int] = mapped_column(ForeignKey("LessonOccurrence.id"))
    original_day: Mapped[date] = mapped_column(Date)
    original_slot: Mapped[int]
    reason: Mapped[str] = mapped_column(Unicode(500))


class ScheduleSuggestion(Base):
    __tablename__ = "ScheduleSuggestion"
    __table_args__ = (
        Index("ix_suggestion_status_created", "status", "created_at"),
        Index("ix_suggestion_author_status", "author_id", "status"),
        Index("ix_suggestion_version", "version_id"),
        Index("ix_suggestion_occurrence", "occurrence_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("User.id"))
    version_id: Mapped[int] = mapped_column(ForeignKey("ScheduleVersion.id"))
    base_revision: Mapped[int]
    occurrence_id: Mapped[int | None] = mapped_column(ForeignKey("LessonOccurrence.id"))
    course_group_id: Mapped[int | None] = mapped_column(ForeignKey("CourseGroup.id"))
    kind: Mapped[str] = mapped_column(String(20))
    anchor: Mapped[dict] = mapped_column(JSON, default=dict)
    proposed_day: Mapped[date | None] = mapped_column(Date)
    proposed_slot: Mapped[int | None]
    proposed_room_id: Mapped[int | None] = mapped_column(ForeignKey("Room.id"))
    title: Mapped[str] = mapped_column(Unicode(150))
    body: Mapped[str] = mapped_column(UnicodeText)
    status: Mapped[str] = mapped_column(String(20), default="open")
    decision_note: Mapped[str | None] = mapped_column(Unicode(1000))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("User.id"))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    implemented_in_version_id: Mapped[int | None] = mapped_column(ForeignKey("ScheduleVersion.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class SuggestionComment(Base):
    __tablename__ = "SuggestionComment"
    id: Mapped[int] = mapped_column(primary_key=True)
    suggestion_id: Mapped[int] = mapped_column(ForeignKey("ScheduleSuggestion.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("User.id"))
    content: Mapped[str] = mapped_column(UnicodeText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class GenerationRun(Base):
    __tablename__ = "GenerationRun"
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("ScheduleVersion.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("BackgroundJob.id"))
    snapshot_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    source_revision: Mapped[int]
    status: Mapped[str] = mapped_column(String(30))
    seed: Mapped[int]
    algorithm: Mapped[str] = mapped_column(String(20))
    input_hash: Mapped[str] = mapped_column(String(64))
    comparison_hash: Mapped[str | None] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    request_id: Mapped[str | None] = mapped_column(String(32))
    actor_id: Mapped[int | None] = mapped_column(Integer)
    progress: Mapped[dict | None] = mapped_column(JSON)


class AuditEvent(Base):
    __tablename__ = "AuditEvent"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, index=True)
    actor_id: Mapped[int | None] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(String(32), index=True)
    action: Mapped[str] = mapped_column(String(60))
    resource: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    changes: Mapped[dict] = mapped_column(JSON, default=dict)


class Note(Base):
    __tablename__ = "PersonalLessonNote"
    __table_args__ = (UniqueConstraint("user_id", "occurrence_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("User.id"))
    occurrence_id: Mapped[int] = mapped_column(ForeignKey("LessonOccurrence.id"))
    content: Mapped[str] = mapped_column(UnicodeText)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class Feedback(Base):
    __tablename__ = "FeedbackThread"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("User.id"))
    subject: Mapped[str] = mapped_column(Unicode(150))
    status: Mapped[str] = mapped_column(String(20), default="new")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class FeedbackMessage(Base):
    __tablename__ = "FeedbackMessage"
    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("FeedbackThread.id"))
    author_id: Mapped[int] = mapped_column(ForeignKey("User.id"))
    content: Mapped[str] = mapped_column(UnicodeText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class DataRevision(Base):
    """Serializes catalog edits, publication and job application across processes."""

    __tablename__ = "ApplicationRevision"
    id: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int]


# Register queue tables after the domain classes to avoid circular metadata imports.
from app.jobs import models as _job_models  # noqa


class ScheduleChangeEvent(Base):
    __tablename__ = 'ScheduleChangeEvent'
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey('ScheduleVersion.id'), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(Unicode(500))
    cohort_ids: Mapped[list] = mapped_column(JSON)
    request_id: Mapped[int | None] = mapped_column(ForeignKey('ScheduleSuggestion.id'))
    created_by: Mapped[int] = mapped_column(ForeignKey('User.id'))


class LessonOverride(Base):
    __tablename__ = 'LessonOverride'
    __table_args__ = (UniqueConstraint('version_id', 'occurrence_id', name='uq_override_occurrence'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey('ScheduleVersion.id'), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('ScheduleChangeEvent.id'))
    occurrence_id: Mapped[int] = mapped_column(ForeignKey('LessonOccurrence.id'))
    original: Mapped[dict] = mapped_column(JSON)


class SystemSetting(Base):
    """Admin-editable setting; absent rows fall back to environment configuration."""

    __tablename__ = "SystemSetting"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Unicode(4000))
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("User.id"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
