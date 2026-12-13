"""Term-specific calendar overrides. Shared CalendarConfig rows stay unchanged."""

from collections import Counter, defaultdict
from datetime import date
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academics.schemas import Input
from app.calendar.rules import teaching_dates, week_index
from app.db import models as m
from app.db.utc import utc_now
from app.observability.audit import record_audit


class WeekPattern(Input):
    week_pattern: Literal["every", "every_other", "alternating"]
    first_week: Literal["odd", "even"] = "odd"

    def valid_parity(self) -> bool:
        return self.week_pattern == "every_other" or self.first_week == "odd"


class WeekSettings(WeekPattern):
    # The number of teaching weeks may differ from the shared calendar after
    # reserving exam periods or selecting just one parity.
    teaching_weeks: int | None = Field(default=None, ge=1, le=54, strict=True)

    @model_validator(mode="after")
    def check_parity(self):
        if not self.valid_parity():
            raise ValueError("invalid_week_pattern")
        return self


class Holiday(Input):
    day: date
    name: str = Field(min_length=1, max_length=150)


class ExamWeek(Input):
    starts_on: date
    ends_on: date


class AcademicCalendarInput(WeekPattern):
    starts_on: date
    ends_on: date
    holidays: list[Holiday] = Field(max_length=371)
    exam_weeks: list[ExamWeek] = Field(max_length=371)

    def check_calendar(self):
        if not self.valid_parity():
            raise HTTPException(422, "invalid_week_pattern")
        if not 0 <= (self.ends_on - self.starts_on).days <= 370 or self.ends_on == date.max:
            raise HTTPException(422, "invalid_dates")
        if any(not self.starts_on <= h.day <= self.ends_on for h in self.holidays):
            raise HTTPException(422, "outside_term")
        if len({h.day for h in self.holidays}) != len(self.holidays):
            raise HTTPException(422, "duplicate_holiday")
        self.holidays.sort(key=lambda h: h.day)
        self.exam_weeks.sort(key=lambda e: e.starts_on)
        previous = None
        for exam in self.exam_weeks:
            if exam.ends_on < exam.starts_on:
                raise HTTPException(422, "invalid_dates")
            if exam.starts_on < self.starts_on or exam.ends_on > self.ends_on:
                raise HTTPException(422, "outside_term")
            if previous and exam.starts_on <= previous:
                raise HTTPException(422, "overlapping_exam_weeks")
            previous = exam.ends_on


def setting_key(term_id: int) -> str:
    return f"academic_calendar.{term_id}"


def week_settings(db: Session, term_id: int) -> WeekSettings:
    row = db.get(m.SystemSetting, setting_key(term_id))
    if row:
        try:
            return WeekSettings.model_validate_json(row.value)
        except ValidationError:
            pass
    return WeekSettings(week_pattern="every")


def exam_ranges(db: Session, term_id: int) -> list[dict]:
    return [
        {"starts_on": start.isoformat(), "ends_on": end.isoformat()}
        for start, end in db.execute(
            select(m.ExamWeek.starts_on, m.ExamWeek.ends_on)
            .where(m.ExamWeek.term_id == term_id).order_by(m.ExamWeek.starts_on)
        )
    ]


def calendar_view(db: Session, term: m.Term) -> dict:
    weeks = week_settings(db, term.id)
    return {
        "starts_on": term.starts_on.isoformat(),
        "ends_on": term.ends_on.isoformat(),
        "week_pattern": weeks.week_pattern,
        "first_week": weeks.first_week,
        "holidays": [
            {"day": day.isoformat(), "name": name}
            for day, name in db.execute(
                select(m.Holiday.day, m.Holiday.name)
                .where(m.Holiday.term_id == term.id).order_by(m.Holiday.day, m.Holiday.id)
            )
        ],
        "exam_weeks": exam_ranges(db, term.id),
    }


def apply_calendar(db: Session, term: dict, calendar: dict) -> None:
    """Keep legacy snapshots and their hashes identical until a rule is set."""
    weeks = week_settings(db, term["id"])
    if weeks.week_pattern != "every":
        term.update(week_pattern=weeks.week_pattern, first_week=weeks.first_week)
    if weeks.teaching_weeks is not None:
        calendar["teaching_weeks"] = weeks.teaching_weeks
    exams = exam_ranges(db, term["id"])
    if exams:
        term["exam_weeks"] = exams


def _term_periods(db, term, body, actor):
    """Move full-term boundaries with the term, preserving custom periods."""
    periods = defaultdict(list)
    old = term.starts_on, term.ends_on
    new = body.starts_on, body.ends_on
    for period in db.scalars(select(m.TeachingPeriod).where(m.TeachingPeriod.term_id == term.id)):
        if old != new and (period.starts_on, period.ends_on) == old:
            record_audit(db, actor, "catalog.updated", "periods", period.id,
                         before={"starts_on": period.starts_on, "ends_on": period.ends_on},
                         after={"starts_on": body.starts_on, "ends_on": body.ends_on})
            period.starts_on, period.ends_on = new
        if period.starts_on < body.starts_on or period.ends_on > body.ends_on:
            raise HTTPException(422, "calendar_period_outside_term")
        periods[period.course_group_id].append((period.starts_on, period.ends_on))
    if db.scalar(select(m.ExtraPermission.id).where(
        m.ExtraPermission.term_id == term.id,
        (m.ExtraPermission.starts_on < body.starts_on) | (m.ExtraPermission.ends_on > body.ends_on),
    ).limit(1)):
        raise HTTPException(422, "calendar_period_outside_term")

    return {group: tuple(sorted(items)) for group, items in periods.items()}


def _teaching_weeks(db, term, calendar, body, periods):
    """Count each distinct set of periods once. PE uses its own cohort's dates."""
    whole_term = ((body.starts_on, body.ends_on),)
    ranges = set(periods.values()) or {whole_term}
    blocked = {h.day for h in body.holidays} if term.holiday_policy == "strict" else set()
    data = body.model_dump()
    counts = set()
    pe_capacity = {}
    for intervals in ranges:
        days = teaching_dates({
            "term": data,
            "calendar": {"weekdays": calendar.weekdays},
            "periods": [{"starts_on": a, "ends_on": b, "course_group_id": None}
                        for a, b in intervals],
        }, 0)
        weeks = {week_index(body.starts_on, day) for day in days}
        if not weeks:
            raise HTTPException(422, "no_teaching_dates")
        counts.add(len(weeks))
        available = Counter(week_index(body.starts_on, day) for day in days if day not in blocked)
        if all(available[week] >= 2 for week in weeks):
            pe_capacity[intervals] = 2 * len(weeks) * (calendar.academic_hours_per_lesson or 0)
    for group, hours in db.execute(select(m.Workload.course_group_id, m.Workload.semester_hours)
                                   .where(m.Workload.term_id == term.id, m.Workload.lesson_type == "pe")):
        intervals = periods.get(group, periods.get(None, whole_term))
        if hours != pe_capacity.get(intervals):
            raise HTTPException(422, "pe_insufficient_teaching_weeks")
    if len(counts) > 1:
        raise HTTPException(422, "teaching_week_count_mismatch")
    return counts.pop()


def _store_weeks(db, term_id, actor, pattern, weeks, configured):
    settings = WeekSettings(
        week_pattern=pattern.week_pattern, first_week=pattern.first_week,
        teaching_weeks=weeks if weeks != configured else None,
    )
    key = setting_key(term_id)
    row = db.get(m.SystemSetting, key) or m.SystemSetting(key=key)
    row.value = settings.model_dump_json(exclude_none=True)
    row.updated_by, row.updated_at = actor.id, utc_now()
    db.add(row)


def refresh_period_weeks(db: Session, term_id: int, actor: m.Account):
    """Semester setup can change the periods behind a saved term calendar."""
    if not db.get(m.SystemSetting, setting_key(term_id)):
        return
    previous = week_settings(db, term_id)
    term = db.get(m.Term, term_id)
    body = AcademicCalendarInput.model_validate(calendar_view(db, term))
    if previous.teaching_weeks is None and body.week_pattern != "every_other" and not body.exam_weeks:
        return
    calendar = db.get(m.CalendarConfig, term.calendar_id)
    periods = _term_periods(db, term, body, actor)
    if not periods:
        return  # No generation is possible until a period is added again.
    weeks = _teaching_weeks(db, term, calendar, body, periods)
    old_weeks = previous.teaching_weeks or calendar.teaching_weeks
    if weeks != old_weeks:
        _store_weeks(db, term.id, actor, body, weeks, calendar.teaching_weeks)
        record_audit(db, actor, "academic_calendar.updated", "academic_calendar", term.id,
                     before={"teaching_weeks": old_weeks}, after={"teaching_weeks": weeks})


def save_calendar(db: Session, term: m.Term, body: AcademicCalendarInput, actor: m.Account):
    before = calendar_view(db, term)
    after = body.model_dump(mode="json")
    calendar = db.get(m.CalendarConfig, term.calendar_id)
    previous = week_settings(db, term.id)
    old_weeks = previous.teaching_weeks or calendar.teaching_weeks
    periods = _term_periods(db, term, body, actor)
    weeks = _teaching_weeks(db, term, calendar, body, periods)
    # Editing a holiday or changing slot recurrence alone must not mask an
    # existing mismatch between teaching periods and the configured week count.
    if (
        previous.teaching_weeks is None
        and "every_other" not in (previous.week_pattern, body.week_pattern)
        and not before["exam_weeks"] and not body.exam_weeks
        and term.starts_on == body.starts_on and term.ends_on == body.ends_on
    ):
        weeks = old_weeks
    term.starts_on, term.ends_on = body.starts_on, body.ends_on
    # Match by date to preserve the catalog IDs of unchanged holidays and ranges.
    for model, field, values in (
        (m.Holiday, "day", body.holidays), (m.ExamWeek, "starts_on", body.exam_weeks),
    ):
        pending = {getattr(item, field): item for item in values}
        for row in db.scalars(select(model).where(model.term_id == term.id).order_by(model.id)):
            item = pending.pop(getattr(row, field), None)
            if item is None:
                db.delete(row)
            else:
                for key, value in item.model_dump().items():
                    setattr(row, key, value)
        db.add_all(model(term_id=term.id, **item.model_dump()) for item in pending.values())
    _store_weeks(db, term.id, actor, body, weeks, calendar.teaching_weeks)
    record_audit(db, actor, "academic_calendar.updated", "academic_calendar", term.id,
                 before=dict(before, teaching_weeks=old_weeks), after=dict(after, teaching_weeks=weeks))
    return after
