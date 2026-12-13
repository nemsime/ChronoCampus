"""Timetable limits that administrators set from the web.

Each rule has a limit and a priority: "must" rules are hard constraints of the
generator and the validator; "try" rules are soft and only add to the soft cost.
With nothing saved there are no rules and generation behaves exactly as before.
"""

import json
from collections import Counter, defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.db.models import Account, SystemSetting
from app.db.utc import utc_now

RULES_KEY = "timetable_rules"
DAILY_RULES = ("group_daily_max", "teacher_daily_max")
RULE_NAMES = (*DAILY_RULES, "max_gap")
Priority = Literal["must", "try"]


class DailyRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(ge=1, le=24)
    priority: Priority = "must"


class GapRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(ge=0, le=23)
    priority: Priority = "must"


class TimetableRulesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_daily_max: DailyRule | None = None
    teacher_daily_max: DailyRule | None = None
    max_gap: GapRule | None = None

    def data(self) -> dict:
        return {
            name: value
            for name, value in self.model_dump().items()
            if value is not None
        }


def timetable_rules(db: Session) -> dict:
    """Saved rules; an unreadable or invalid value counts as no rules."""
    row = db.get(SystemSetting, RULES_KEY)
    if row is None:
        return {}
    try:
        return TimetableRulesInput.model_validate(json.loads(row.value)).data()
    except ValueError:
        return {}


def save_timetable_rules(db: Session, actor: Account, rules: dict) -> None:
    row = db.get(SystemSetting, RULES_KEY)
    if row is None:
        row = SystemSetting(key=RULES_KEY)
        db.add(row)
    row.value = json.dumps(rules, sort_keys=True)
    row.updated_by = actor.id
    row.updated_at = utc_now()


def rules_view(rules: dict) -> dict:
    return {name: rules.get(name) for name in RULE_NAMES}


def teacher_base(snapshot: dict) -> Counter:
    """Lessons per (teacher resource, ISO day) that the search cannot move: the
    teacher's published lessons in other cohorts and, during a neighbourhood
    search, the rest of the campus (`rule_base`)."""
    base = Counter()
    if not (snapshot.get("rules") or {}).get("teacher_daily_max"):
        return base
    for item in snapshot.get("external", ()):
        if item.get("teacher_id") is not None and not item.get("cancelled"):
            base[f"teacher:{item['teacher_id']}", str(item["day"])[:10]] += 1
    base.update(snapshot.get("rule_base") or {})
    return base


def too_long_gaps(slots, limit: int) -> int:
    """Gaps between neighbouring lessons of one day that are longer than `limit`."""
    ordered = sorted(slots)
    return sum(b - a - 1 > limit for a, b in zip(ordered, ordered[1:]))


def rule_costs(rules: dict, cohort_days: dict, teacher_days: dict) -> dict:
    """Excess per rule: lessons over a daily limit, or the number of too-long gaps.

    `cohort_days` maps (cohort, day) to the set of slots the cohort is taught in;
    `teacher_days` maps (teacher, day) to the number of the teacher's lessons.
    """
    costs = Counter()
    rule = rules.get("group_daily_max")
    if rule:
        costs["group_daily_max"] = sum(
            max(0, len(slots) - rule["limit"]) for slots in cohort_days.values()
        )
    rule = rules.get("max_gap")
    if rule:
        costs["max_gap"] = sum(
            too_long_gaps(slots, rule["limit"]) for slots in cohort_days.values()
        )
    rule = rules.get("teacher_daily_max")
    if rule:
        costs["teacher_daily_max"] = sum(
            max(0, count - rule["limit"]) for count in teacher_days.values()
        )
    return costs


def rule_issues(rules: dict, cohort_days: dict, teacher_days: dict) -> list[dict]:
    """Validator issues for broken "must" rules, one per cohort or teacher day."""
    issues = []
    for (group_id, day), slots in sorted(cohort_days.items(), key=str):
        rule = rules.get("group_daily_max")
        if rule and rule["priority"] == "must" and len(slots) > rule["limit"]:
            issues.append(
                {
                    "code": "rule_group_daily_max",
                    "course_group_id": group_id,
                    "day": str(day),
                    "limit": rule["limit"],
                    "actual": len(slots),
                }
            )
        rule = rules.get("max_gap")
        if rule and rule["priority"] == "must" and too_long_gaps(slots, rule["limit"]):
            issues.append(
                {
                    "code": "rule_max_gap",
                    "course_group_id": group_id,
                    "day": str(day),
                    "limit": rule["limit"],
                }
            )
    rule = rules.get("teacher_daily_max")
    if rule and rule["priority"] == "must":
        for (teacher_id, day), count in sorted(teacher_days.items(), key=str):
            if count > rule["limit"]:
                issues.append(
                    {
                        "code": "rule_teacher_daily_max",
                        "teacher_id": teacher_id,
                        "day": str(day),
                        "limit": rule["limit"],
                        "actual": count,
                    }
                )
    return issues


class RuleLimits:
    """The hard ("must") rules of one snapshot in a form the search can check fast.

    `base` holds lessons per (teacher resource, day) fixed outside the current
    search (the rest of the campus during a neighbourhood search).
    """

    def __init__(self, snapshot: dict, rules: dict):
        self.group_max = _must(rules, "group_daily_max")
        self.teacher_max = _must(rules, "teacher_daily_max")
        self.gap_max = _must(rules, "max_gap")
        self.group_of = {c["id"]: c["course_group_id"] for c in snapshot["workloads"]}
        self.teacher_of = {
            c["id"]: f"teacher:{c['teacher_id']}"
            for c in snapshot["workloads"]
            if c["teacher_id"] is not None
        }
        self.base = teacher_base(snapshot)

    def daily_excess(self, items) -> bool:
        """Whether `items` alone already break a "must" daily limit."""
        cohort_slots, teacher_counts = self.state()
        for item in items:
            self.add(item, cohort_slots, teacher_counts)
        return (
            self.group_max is not None
            and any(len(slots) > self.group_max for slots in cohort_slots.values())
        ) or (
            self.teacher_max is not None
            and any(
                count + self.base.get(key, 0) > self.teacher_max
                for key, count in teacher_counts.items()
            )
        )

    def state(self):
        return defaultdict(Counter), Counter()

    def fits(self, candidate, cohort_slots, teacher_counts) -> bool:
        if candidate.cancelled:
            return True
        key = self.group_of[candidate.component_id], candidate.day
        slots = cohort_slots.get(key)
        if self.group_max is not None or self.gap_max is not None:
            taken = set(slots or ()) | {candidate.slot}
            if self.group_max is not None and len(taken) > self.group_max:
                return False
            if self.gap_max is not None and too_long_gaps(taken, self.gap_max):
                return False
        teacher = self.teacher_of.get(candidate.component_id)
        if self.teacher_max is not None and teacher is not None:
            count = teacher_counts[teacher, candidate.day] + self.base.get(
                (teacher, candidate.day), 0
            )
            if count + 1 > self.teacher_max:
                return False
        return True

    def add(self, candidate, cohort_slots, teacher_counts, sign=1):
        if candidate.cancelled:
            return
        cohort_slots[self.group_of[candidate.component_id], candidate.day][
            candidate.slot
        ] += sign
        if sign < 0:
            slots = cohort_slots[self.group_of[candidate.component_id], candidate.day]
            if slots[candidate.slot] <= 0:
                del slots[candidate.slot]
        teacher = self.teacher_of.get(candidate.component_id)
        if teacher is not None:
            teacher_counts[teacher, candidate.day] += sign


def _must(rules: dict, name: str):
    rule = rules.get(name)
    return rule["limit"] if rule and rule["priority"] == "must" else None


def rule_limits(snapshot: dict) -> RuleLimits | None:
    """Hard-rule checker for the search, or None when no "must" rule is set."""
    rules = snapshot.get("rules") or {}
    if not any(rule and rule["priority"] == "must" for rule in rules.values()):
        return None
    return RuleLimits(snapshot, rules)
