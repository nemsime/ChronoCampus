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

from app.calendar.rules import audience_leaves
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


def longest_gap(slots) -> int:
    """Free periods in the longest gap between neighbouring lessons of one day."""
    ordered = sorted(slots)
    return max((b - a - 1 for a, b in zip(ordered, ordered[1:])), default=0)


def rule_audiences(snapshot: dict) -> dict:
    """The student audiences the group rules apply to, per workload id.

    An audience is a leaf of the course group's partition: students who share every
    lesson, as in the search's "student:" resources. So each subgroup's own day is
    checked, not the union of all subgroups' lessons. A workload whose audience has no
    known students counts for its whole course group ("cohort:<id>"). With
    independent lab groups the leaves only approximate one student's day, as they do
    for the solver's student gaps.
    """
    groups = {group["id"]: group for group in snapshot["groups"]}
    smalls, owner = defaultdict(list), {}
    for small in snapshot["subgroups"]:
        smalls[small["course_group_id"]].append(small)
        owner[small["id"]] = small["course_group_id"]
    labs = defaultdict(list)
    for lab in snapshot["lab_groups"]:
        labs[owner.get(lab.get("small_group_id")) or lab.get("course_group_id")].append(
            lab
        )
    found, result = {}, {}
    for component in snapshot["workloads"]:
        group_id = component["course_group_id"]
        key = group_id, component.get("small_group_id"), component.get("lab_group_id")
        if key not in found:
            # audience_leaves only reads this group's partition: hand it just that.
            local = {
                "groups": [groups[group_id]] if group_id in groups else [],
                "subgroups": smalls[group_id],
                "lab_groups": labs[group_id],
                "calendar": snapshot["calendar"],
            }
            try:
                leaves = audience_leaves(local, component)
            except (
                ValueError,
                StopIteration,
            ):  # a broken partition is reported elsewhere
                leaves = {}
            found[key] = tuple(
                sorted(f"student:{leaf}" for leaf, members in leaves.items() if members)
            ) or (f"cohort:{group_id}",)
        result[component["id"]] = found[key]
    return result


def rule_costs(rules: dict, audience_days: dict, teacher_days: dict) -> dict:
    """Excess per rule: lessons over a daily limit, or the number of too-long gaps.

    `audience_days` maps (audience, day) to the set of slots that audience is taught
    in; `teacher_days` maps (teacher, day) to the number of the teacher's lessons.
    """
    costs = Counter()
    rule = rules.get("group_daily_max")
    if rule:
        costs["group_daily_max"] = sum(
            max(0, len(slots) - rule["limit"]) for slots in audience_days.values()
        )
    rule = rules.get("max_gap")
    if rule:
        costs["max_gap"] = sum(
            too_long_gaps(slots, rule["limit"]) for slots in audience_days.values()
        )
    rule = rules.get("teacher_daily_max")
    if rule:
        costs["teacher_daily_max"] = sum(
            max(0, count - rule["limit"]) for count in teacher_days.values()
        )
    return costs


def rule_issues(
    rules: dict, audience_days: dict, teacher_days: dict, audience_group: dict
) -> list[dict]:
    """Validator issues for broken "must" rules, one per audience or teacher day.

    `audience_group` maps each audience to its course group.
    """
    issues = []
    for (audience, day), slots in sorted(audience_days.items(), key=str):
        where = {
            "course_group_id": audience_group.get(audience),
            "audience": audience,
            "day": str(day),
        }
        rule = rules.get("group_daily_max")
        if rule and rule["priority"] == "must" and len(slots) > rule["limit"]:
            issues.append(
                {
                    "code": "rule_group_daily_max",
                    **where,
                    "limit": rule["limit"],
                    "actual": len(slots),
                }
            )
        rule = rules.get("max_gap")
        gaps = too_long_gaps(slots, rule["limit"]) if rule else 0
        if rule and rule["priority"] == "must" and gaps:
            issues.append(
                {
                    "code": "rule_max_gap",
                    **where,
                    "limit": rule["limit"],
                    "actual": gaps,
                    "longest": longest_gap(slots),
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

    The counters live with the caller (see state()): per (audience, day) a Counter of
    taught slots, per (teacher resource, day) a lesson count. `base` holds lessons
    per (teacher resource, day) fixed outside the current search: published lessons
    of other cohorts and, during a neighbourhood search, the rest of the campus.
    """

    def __init__(self, snapshot: dict, rules: dict):
        self.group_max = _must(rules, "group_daily_max")
        self.teacher_max = _must(rules, "teacher_daily_max")
        self.gap_max = _must(rules, "max_gap")
        grouped = self.group_max is not None or self.gap_max is not None
        self.audiences_of = rule_audiences(snapshot) if grouped else {}
        self.teacher_of = {
            c["id"]: f"teacher:{c['teacher_id']}"
            for c in snapshot["workloads"]
            if c["teacher_id"] is not None
        }
        self.base = teacher_base(snapshot)

    def state(self):
        return defaultdict(Counter), Counter()

    def keys(self, candidate):
        """The (audience, day) keys the group rules count `candidate` in."""
        if candidate.cancelled:
            return ()
        return [
            (audience, candidate.day)
            for audience in self.audiences_of.get(candidate.component_id, ())
        ]

    def fits(self, candidate, audience_slots, teacher_counts) -> bool:
        if candidate.cancelled:
            return True
        for key in self.keys(candidate):
            slots = audience_slots.get(key) or {}
            taken = set(slots) | {candidate.slot}
            if self.group_max is not None and len(taken) > self.group_max:
                return False
            # Never add a too-long gap; a lesson inside one that pins left is fine.
            if self.gap_max is not None:
                gaps = too_long_gaps(taken, self.gap_max)
                if gaps and gaps > too_long_gaps(slots, self.gap_max):
                    return False
        teacher = self.teacher_of.get(candidate.component_id)
        if self.teacher_max is not None and teacher is not None:
            count = teacher_counts[teacher, candidate.day] + self.base.get(
                (teacher, candidate.day), 0
            )
            if count + 1 > self.teacher_max:
                return False
        return True

    def add(self, candidate, audience_slots, teacher_counts, sign=1):
        if candidate.cancelled:
            return
        for key in self.keys(candidate):
            slots = audience_slots[key]
            slots[candidate.slot] += sign
            if slots[candidate.slot] <= 0:
                del slots[candidate.slot]
        teacher = self.teacher_of.get(candidate.component_id)
        if teacher is not None:
            teacher_counts[teacher, candidate.day] += sign

    def remember_gaps(self, items, audience_slots, before: dict) -> None:
        """Note how many too-long gaps the days of `items` have now, keeping the
        first count seen for a day (the one from before a trial changed it)."""
        for item in items:
            for key in self.keys(item):
                if key not in before:
                    before[key] = too_long_gaps(
                        audience_slots.get(key, ()), self.gap_max
                    )

    def gaps_grew(self, audience_slots, before: dict) -> bool:
        """Whether a day noted by remember_gaps now has more too-long gaps."""
        return any(
            too_long_gaps(audience_slots.get(key, ()), self.gap_max) > count
            for key, count in before.items()
        )

    def broken_by(self, items, others=()) -> bool:
        """Whether `items` (the pins, or a whole timetable) already break a "must" rule.

        A too-long gap between them counts as broken unless `others` (the candidates
        still to place) can close it: enough distinct lessons in the right slots, and
        still within the daily limit once they are added. Each audience day is judged
        on its own, so this never rejects pins that can hold; pins that fail only in
        combination (one lesson needed in two gaps, a teacher limit on the fillers)
        make the CP model infeasible, which constraint_search reports as INVALID_PINS.
        """
        audience_slots, teacher_counts = self.state()
        for item in items:
            self.add(item, audience_slots, teacher_counts)
        if self.group_max is not None and any(
            len(slots) > self.group_max for slots in audience_slots.values()
        ):
            return True
        if self.teacher_max is not None and any(
            count + self.base.get(key, 0) > self.teacher_max
            for key, count in teacher_counts.items()
        ):
            return True
        if self.gap_max is None:
            return False
        open_gaps = {}
        for key, slots in audience_slots.items():
            ordered = sorted(slots)
            gaps = [
                (a, b) for a, b in zip(ordered, ordered[1:]) if b - a - 1 > self.gap_max
            ]
            if gaps:
                open_gaps[key] = gaps
        if not open_gaps:
            return False
        fillers = defaultdict(lambda: defaultdict(set))
        for candidate in others:
            for key in self.keys(candidate):
                if key in open_gaps:
                    fillers[key][candidate.slot].add(candidate.occurrence_id)
        for key, gaps in open_gaps.items():
            needed = self._fillers_needed(gaps, fillers[key])
            if needed is None:
                return True
            if (
                self.group_max is not None
                and len(audience_slots[key]) + needed > self.group_max
            ):
                return True
        return False

    def _fillers_needed(self, gaps, fillers) -> int | None:
        """Fewest extra lessons that split every gap into allowed ones, each candidate
        occurrence used once, or None when the candidates cannot do it. Taking the
        farthest reachable slot each time needs the fewest lessons."""
        used, needed = set(), 0
        for a, b in gaps:
            position = a
            while b - position - 1 > self.gap_max:
                reach = range(min(position + self.gap_max + 1, b - 1), position, -1)
                slot = next((s for s in reach if fillers.get(s, set()) - used), None)
                if slot is None:
                    return None
                used.add(min(fillers[slot] - used))
                position = slot
                needed += 1
        return needed


def _must(rules: dict, name: str):
    rule = rules.get(name)
    return rule["limit"] if rule and rule["priority"] == "must" else None


def rule_limits(snapshot: dict) -> RuleLimits | None:
    """Hard-rule checker for the search, or None when no "must" rule is set."""
    rules = snapshot.get("rules") or {}
    if not any(rule and rule["priority"] == "must" for rule in rules.values()):
        return None
    return RuleLimits(snapshot, rules)
