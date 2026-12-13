"""Two-week pattern search with stable dated occurrences and independent validation."""

import ctypes
import gc
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta

from ortools.sat.python import cp_model

from app.calendar.rules import (
    allowed_slots,
    as_date,
    audience_leaves,
    audiences_overlap,
    cohort_compactness,
    lesson_slot,
    minutes,
    resource_rule_matches,
    teaching_dates,
    week_index,
    window_count,
)
from app.scheduling.timetable_rules import (
    rule_audiences,
    rule_costs,
    rule_limits,
    teacher_base,
)
from app.scheduling.validation import (
    occupancy_errors,
    placement_errors,
    room_static_errors,
    time_errors,
    validate,
    validation_context,
)

# Candidate rooms kept per workload, best fit first. A campus where no workload has
# more suitable rooms than this is solved exactly as before; on larger campuses the
# remaining rooms are restored for any workload the construction could not place.
ROOM_CANDIDATE_LIMIT = 16
# Largest candidate count solved as one CP-SAT model. Today's campuses (about 210k)
# stay below it; larger inputs are optimised by neighbourhood search, which keeps the
# solver inside its memory limit (about 2.7 KB of peak memory per candidate).
CP_CANDIDATE_LIMIT = 250_000
# Neighbourhood size (candidates, about one or two cohorts) and the least time it gets:
# small models build in under a second, so most of each slice is spent solving.
NEIGHBOURHOOD_CANDIDATES = 60_000
NEIGHBOURHOOD_MIN_SECONDS = 8.0
ROOM_TYPE_PREFERENCE = {
    "practical": {"classroom": 0, "language_lab": 1, "lab": 2},
    "lab": {"lab": 0, "language_lab": 1},
}


@dataclass(frozen=True, slots=True)
class Candidate:
    occurrence_id: int
    component_id: int
    day: str
    slot: int
    starts_at: str
    ends_at: str
    room_id: int | None
    cancelled: bool
    pinned: bool
    series: str
    pattern: tuple | None
    resources: tuple
    preference_cost: int
    pe_week: int | None = None
    # Weekdays the series uses elsewhere that are not teaching days in this member's
    # week (a partial first week, a non-exempt holiday, a closure). When the series
    # pattern falls on one of them, this member may take any slot of its own week.
    loose: frozenset = frozenset()

    def assignment(self):
        return {
            key: getattr(self, key)
            for key in (
                "occurrence_id",
                "day",
                "slot",
                "starts_at",
                "ends_at",
                "room_id",
                "cancelled",
                "pinned",
            )
        }


def follows(candidate, pattern):
    """Whether `candidate` may be chosen when its series uses `pattern`."""
    return candidate.pattern == pattern or (
        pattern[0] == candidate.pattern[0] and pattern[1] in candidate.loose)


def series_agree(a, b):
    """Whether two members of one series can both be chosen under one series pattern.

    Both follow it exactly, or one sits on a weekday the other's week lacks, or both
    deviate because the pattern weekday is missing from both of their weeks.
    """
    return (follows(a, b.pattern) or follows(b, a.pattern)
            or (a.pattern[0] == b.pattern[0] and bool(a.loose & b.loose)))


def series_weeks(count: int, weeks: list[int]):
    whole, remainder = divmod(count, len(weeks))
    series = [[weeks] for _ in range(whole)]
    if remainder:
        parity_options = [[w for w in weeks if w % 2 == parity] for parity in (0, 1)]
        alternatives = [option for option in parity_options if len(option) == remainder]
        if not alternatives:
            alternatives = [
                [weeks[i * len(weeks) // remainder] for i in range(remainder)]
            ]
        series.append(alternatives)
    return series


def occurrence_series(occurrences, weeks, term):
    """Bind ordinals to weeks before giving odd and even runs their own slots."""
    offset = 0
    for alternatives in series_weeks(len(occurrences), weeks):
        members = occurrences[offset:offset + len(alternatives[0])]
        offset += len(members)
        # A short series with a choice of parity must keep that choice intact.
        if term.get("week_pattern") != "alternating" or len(alternatives) > 1:
            yield members, alternatives
            continue
        for parity in (0, 1):
            pairs = [(member, week) for member, week in zip(members, alternatives[0], strict=True)
                     if week % 2 == parity]
            if pairs:
                group, sequence = zip(*pairs, strict=True)
                yield group, [sequence]


def candidate_rooms(component, rooms, context, limit, demand=None, lessons=0):
    """Statically suitable rooms (in catalog order), the unsuitable ones, and whether
    the suitable list was cut to `limit` rooms.

    The cut keeps the best fit: no specialist room a lesson does not need, then the
    smallest adequate capacity. Among equally fitting rooms it keeps the ones the
    workloads processed so far requested least (`demand`, lessons per room), so the
    cap shares interchangeable rooms out evenly instead of crowding a few of them.
    """
    suitable, unsuitable = [], []
    for room in rooms:
        errors = room_static_errors(component, room, context)
        (unsuitable if errors else suitable).append((room, errors))
    rooms_ok = [room for room, _ in suitable]
    if not limit or len(rooms_ok) <= limit:
        return rooms_ok, unsuitable, False
    size = context["sizes"][component["id"]]
    preference = ROOM_TYPE_PREFERENCE.get(component["lesson_type"], {})
    needed = set(component["equipment_ids"])
    demand = demand if demand is not None else Counter()

    def fit(room):
        return (preference.get(room["room_type"], 0), room["capacity"] - size,
                len(context["room_equipment"][room["id"]] - needed),
                demand[room["id"]], room["id"])

    chosen = sorted(rooms_ok, key=fit)[:limit]
    for room in chosen:
        demand[room["id"]] += lessons / limit
    keep = {room["id"] for room in chosen}
    return [room for room in rooms_ok if room["id"] in keep], unsuitable, True


def candidates_for(snapshot, room_limit=None, components=None, unlimited=frozenset()):
    """Candidate placements per occurrence.

    room_limit caps the rooms considered per workload (None keeps every suitable room);
    workloads in `unlimited` ignore the cap. `components` restricts the build to those
    workload IDs. Returns pools, reasons, leaf weights and the set of capped workloads.
    """
    context = validation_context(snapshot)
    by_occurrence, reasons, weights = {}, {}, {}
    capped = set()
    term, config = snapshot["term"], snapshot["calendar"]
    first = as_date(term["starts_on"])
    anchor = first - timedelta(days=first.weekday())
    pins = {p["occurrence_id"]: p for p in snapshot["pins"]}
    disruptions = {d["occurrence_id"]: d for d in snapshot.get("disruptions", [])}
    holidays = {str(h["day"]) for h in snapshot["holidays"]}
    exempt = term["holiday_policy"] == "exempt"
    holiday_dates = {as_date(h["day"]) for h in snapshot["holidays"]}
    closures = [(set(c["cohort_ids"]), as_date(c["starts_on"]), as_date(c["ends_on"]))
                for c in snapshot.get("closures", [])]
    regular_days = {}

    def regular(group_id, day, days):
        """Whether a recurring lesson of this cohort can take place on `day` at all."""
        key = group_id, day
        if key not in regular_days:
            regular_days[key] = day in days and not (day in holiday_dates and not exempt) and not any(
                group_id in cohorts and start <= day <= end for cohorts, start, end in closures)
        return regular_days[key]
    room_stability = snapshot.get("room_stability", True)
    occurrences_by_component = defaultdict(list)
    for occurrence in snapshot["occurrences"]:
        occurrences_by_component[occurrence["component_id"]].append(occurrence)
    preferred_teacher, preferred_room = defaultdict(list), defaultdict(list)
    for rule in snapshot["availability"]:
        if rule["kind"] == "preferred":
            if rule["teacher_id"] is not None:
                preferred_teacher[rule["teacher_id"]].append(rule)
            if rule["room_id"] is not None:
                preferred_room[rule["room_id"]].append(rule)
    dates_by_group, slots_by_day, iso, times = {}, {}, {}, {}
    room_checks, room_preferences = {}, {}
    # Millions of candidates on a large campus: share equal tuples and strings.
    shared = {}

    def intern(value):
        return shared.setdefault(value, value)
    room_resource = {room["id"]: f"room:{room['id']}" for room in snapshot["rooms"]}
    room_demand = Counter()

    def preference_state(rules, day, start, end):
        """(any rule active on this date, any active rule containing the lesson)."""
        active = [r for r in rules if as_date(r["starts_on"]) <= day <= as_date(r["ends_on"])]
        return bool(active), any(
            resource_rule_matches(r, snapshot, day, start, end)
            and minutes(r["from_time"]) <= minutes(start)
            and minutes(end) <= minutes(r["until_time"])
            for r in active
        )

    for component in snapshot["workloads"]:
        if components is not None and component["id"] not in components:
            continue
        occurrences = sorted(occurrences_by_component[component["id"]], key=lambda o: o["ordinal"])
        is_pe = component["lesson_type"] == "pe"
        teacher_id = component["teacher_id"]
        leaves = audience_leaves(snapshot, component)
        weights.update(leaves)
        group_id = component["course_group_id"]
        if group_id not in dates_by_group:
            days_list = teaching_dates(snapshot, group_id)
            dates_by_group[group_id] = (set(days_list), sorted(
                {week_index(term["starts_on"], day) for day in days_list}))
        days, weeks = dates_by_group[group_id]
        if not weeks or len(weeks) != config["teaching_weeks"]:
            for occurrence in occurrences:
                by_occurrence[occurrence["id"]] = []
                reasons[occurrence["id"]] = [
                    {
                        "code": "teaching_week_count_mismatch",
                        "configured": config["teaching_weeks"],
                        "actual": len(weeks),
                    }
                ]
            continue
        if is_pe:
            rooms, unsuitable = [None], []
        else:
            limit = None if component["id"] in unlimited else room_limit
            rooms, unsuitable, was_capped = candidate_rooms(
                component, snapshot["rooms"], context, limit, room_demand, len(occurrences))
            if was_capped:
                capped.add(component["id"])
        unsuitable_codes = Counter(code for _, errors in unsuitable for code in errors)
        people = tuple(f"student:{leaf}" for leaf in leaves)
        if teacher_id is not None:
            people += (f"teacher:{teacher_id}",)
        teacher_rules = preferred_teacher.get(teacher_id, ()) if teacher_id is not None else ()
        time_checks = {}

        def evaluate(option, room, pattern, identifier, pinned, series_index,
                     found, rejected, fast, loose=frozenset()):
            """Append a Candidate for one option or count its rejection codes."""
            room_id = option["room_id"]
            if fast:
                errors = sorted(set(fast[0]).union(fast[1](room)))
            else:
                errors = placement_errors(snapshot, option, component, context)
            if errors:
                rejected.update(errors)
                return
            cancelled = option.get("cancelled", False)
            resources = ()
            if not cancelled:
                resources = people if room_id is None else intern(people + (room_resource[room_id],))
            day = as_date(option["day"])
            start, end = str(option["starts_at"])[:5], str(option["ends_at"])[:5]
            has_t, ok_t = preference_state(teacher_rules, day, start, end) if teacher_rules else (False, False)
            if room_id is not None and preferred_room.get(room_id):
                key = (room_id, day, start, end)
                if key not in room_preferences:
                    room_preferences[key] = preference_state(preferred_room[room_id], day, start, end)
                has_r, ok_r = room_preferences[key]
            else:
                has_r, ok_r = False, False
            found.append(
                Candidate(
                    identifier,
                    component["id"],
                    option["day"] if fast else str(option["day"]),
                    option["slot"],
                    start,
                    end,
                    room_id,
                    cancelled,
                    bool(pinned),
                    intern(f"{component['id']}:{series_index}"),
                    None if pattern is None else intern(pattern),
                    resources,
                    int((has_t or has_r) and not (ok_t or ok_r)),
                    week_index(term["starts_on"], option["day"]) if is_pe else None,
                    loose,
                )
            )

        for series_index, (members, alternatives) in enumerate(
            occurrence_series(occurrences, weeks, term)
        ):
            # A pin or makeup has no recurring pattern and only affects its own date.
            series_patterns = []
            # Per alternative and member: weekdays this series can use in other weeks
            # but not in the member's own week. Without them a partial first week
            # (a term starting on Wednesday) or one holiday Monday would rule that
            # weekday out for the whole series.
            loose_by = []
            for sequence in alternatives:
                present = [frozenset(weekday for weekday in config["weekdays"]
                                     if regular(group_id, anchor + timedelta(weeks=week, days=weekday), days))
                           for week in sequence]
                used = frozenset().union(*present)
                loose_by.append([intern(used - weekdays) for weekdays in present])
            for index, occurrence in enumerate(members):
                identifier = occurrence["id"]
                found, rejected = [], Counter()
                pinned = pins.get(identifier)
                any_option = False
                if pinned:
                    any_option = True
                    evaluate({**pinned, "occurrence_id": identifier}, None, None, identifier,
                             pinned, series_index, found, rejected, None)
                elif identifier in disruptions:
                    day = as_date(disruptions[identifier]["original_day"])
                    for slot in allowed_slots(snapshot, group_id, day):
                        if slot <= config["ordinary_slots"]:
                            continue
                        start, end = lesson_slot(config, slot)
                        any_option = any_option or bool(rooms or unsuitable)
                        for room in rooms:
                            option = {
                                "occurrence_id": identifier,
                                "day": day.isoformat(),
                                "slot": slot,
                                "starts_at": start,
                                "ends_at": end,
                                "room_id": None if room is None else room["id"],
                                "cancelled": False,
                            }
                            evaluate(option, room, None, identifier, False, series_index,
                                     found, rejected, None)
                        rejected.update(unsuitable_codes)
                else:
                    for option_index, sequence in enumerate(alternatives):
                        for weekday in config["weekdays"]:
                            day = anchor + timedelta(weeks=sequence[index], days=weekday)
                            if day not in days:
                                continue
                            if day not in iso:
                                iso[day] = day.isoformat()
                            day_text = iso[day]
                            cancelled = day_text in holidays and exempt
                            slot_key = (group_id, day)
                            if slot_key not in slots_by_day:
                                slots_by_day[slot_key] = allowed_slots(snapshot, group_id, day)
                            for slot in slots_by_day[slot_key]:
                                if slot not in times:
                                    times[slot] = lesson_slot(config, slot)
                                start, end = times[slot]
                                base = {
                                    "occurrence_id": identifier,
                                    "day": day_text,
                                    "slot": slot,
                                    "starts_at": start,
                                    "ends_at": end,
                                    "room_id": None,
                                    "cancelled": cancelled,
                                }
                                check = (day, slot)
                                if check not in time_checks:
                                    # Everything except the room: period, closure, slot,
                                    # holiday, lecturer and audience occupancy.
                                    time_checks[check] = time_errors(snapshot, base, component, context) + \
                                        occupancy_errors(snapshot, base, component, context, room=False)
                                common = time_checks[check]

                                def room_part(room, base=base, cancelled=cancelled):
                                    if room is None:
                                        return ()
                                    key = (base["day"], base["starts_at"], base["ends_at"], room["id"], cancelled)
                                    if key not in room_checks:
                                        room_checks[key] = occupancy_errors(
                                            snapshot, {**base, "room_id": room["id"]}, component,
                                            context, people=False)
                                    return room_checks[key]

                                for room in rooms:
                                    room_id = None if room is None else room["id"]
                                    option = {**base, "room_id": room_id}
                                    evaluate(
                                        option, room,
                                        (option_index, weekday, slot, room_id)
                                        if room_stability else (option_index, weekday, slot),
                                        identifier, False, series_index, found, rejected,
                                        (common, room_part), loose_by[option_index][index],
                                    )
                                if unsuitable:
                                    # Counted for diagnostics without per-date room checks.
                                    for code in set(common):
                                        rejected[code] += len(unsuitable)
                                    rejected.update(unsuitable_codes)
                                any_option = True
                by_occurrence[identifier] = found
                # Rejection counts establish local restrictions, not a global impossibility proof.
                reasons[identifier] = [
                    {"code": code, "rejected_candidates": count}
                    for code, count in rejected.most_common()
                ]
                if not any_option and identifier in disruptions:
                    reasons[identifier] = [
                        {"code": "emergency_extra_permission_required"}
                    ]
                member_loose = any(loose[index] for loose in loose_by)
                if room_stability and not pinned and identifier not in disruptions and not member_loose:
                    series_patterns.append((identifier, {c.pattern for c in found}))
            # Distinguish a proven local room-pattern failure from a search timeout.
            if len(series_patterns) > 1:
                patterns = [p for _, p in series_patterns]
                shared_times = set.intersection(*[{p[:3] for p in choices} for choices in patterns])
                if shared_times and not set.intersection(*patterns):
                    for identifier, _ in series_patterns:
                        reasons[identifier].insert(0, {"code": "room_pattern_unsatisfiable",
                                                      "series": f"{component['id']}:{series_index}"})
    return by_occurrence, reasons, weights, capped


def metrics(selected, weights, snapshot):
    occupied = defaultdict(set)
    cohort_slots = defaultdict(set)
    components = {c["id"]: c for c in snapshot["workloads"]}
    for candidate in selected:
        if not candidate.cancelled:
            cohort_slots[components[candidate.component_id]["course_group_id"], candidate.day].add(candidate.slot)
        for resource in candidate.resources:
            occupied[resource, candidate.day].add(candidate.slot)
    student_gaps, teacher_gaps, balance = 0, 0, 0
    weekly_counts = defaultdict(list)
    for (resource, day), slots in occupied.items():
        gap = max(slots) - min(slots) + 1 - len(slots)
        if resource.startswith("student:"):
            weight = weights.get(resource.removeprefix("student:"), 1)
            student_gaps += gap * weight
            weekly_counts[
                resource, week_index(snapshot["term"]["starts_on"], day)
            ].append(len(slots))
        elif resource.startswith("teacher:"):
            teacher_gaps += gap
    for (resource, week), counts in weekly_counts.items():
        # Days without lessons count as zero, so with any free day this is the
        # busiest day's load: the objective spreads lessons over the week rather
        # than concentrating them to create free days (a deliberate policy).
        counts += [0] * max(0, len(snapshot["calendar"]["weekdays"]) - len(counts))
        balance += (max(counts) - min(counts)) * weights.get(
            resource.removeprefix("student:"), 1
        )
    limits = preferred_limits(snapshot)
    overload = sum(
        max(0, len(slots) - limits[resource])
        for (resource, day), slots in occupied.items()
        if resource in limits
    )
    compactness = cohort_compactness(cohort_slots)
    inverted = 0
    if snapshot["calendar"].get("lecture_order") == "same_day":
        # An inversion needs the same date, subject and cohort (audiences_overlap
        # is false across cohorts), so only compare lessons inside those groups.
        grouped = defaultdict(lambda: ([], []))
        for candidate in selected:
            if candidate.cancelled:
                continue
            component = components[candidate.component_id]
            key = candidate.day, component["subject_id"], component["course_group_id"]
            grouped[key][component["lesson_type"] == "lecture"].append((candidate, component))
        for others, lectures in grouped.values():
            for first, a in others:
                for second, b in lectures:
                    if first.slot < second.slot and audiences_overlap(a, b):
                        inverted += 1
    quality = snapshot["calendar"].get("quality_weights", {})
    preference = sum(c.preference_cost for c in selected)
    soft_rules = {name: rule for name, rule in (snapshot.get("rules") or {}).items()
                  if rule["priority"] == "try"}
    rule_penalty = 0
    if soft_rules:
        base = teacher_base(snapshot)
        # As in rule_terms: fixed lessons count only up to the limit, so only this
        # timetable's own lessons can add to the penalty.
        cap = (soft_rules.get("teacher_daily_max") or {}).get("limit", 0)
        teacher_days = {key: len(slots) + min(base.get(key, 0), cap)
                        for key, slots in occupied.items() if key[0].startswith("teacher:")}
        audience_days = defaultdict(set)
        if "group_daily_max" in soft_rules or "max_gap" in soft_rules:
            audiences = rule_audiences(snapshot)
            for candidate in selected:
                if not candidate.cancelled:
                    for audience in audiences.get(candidate.component_id, ()):
                        audience_days[audience, candidate.day].add(candidate.slot)
        rule_penalty = sum(rule_costs(soft_rules, audience_days, teacher_days).values())
    soft_cost = (
        quality.get("teacher_gaps", 1) * teacher_gaps
        + quality.get("preferences", 1) * preference
        + quality.get("daily_overload", 1) * overload
        + quality.get("lecture_order", 1) * inverted
        + quality.get("late_start", 1) * compactness["cohort_late_starts"]
        + quality.get("rules", 1) * rule_penalty
    )
    return {
        "placed": len(selected),
        **compactness,
        "student_gaps": compactness["cohort_windows"],
        "student_leaf_gaps": student_gaps,
        "daily_imbalance": balance,
        "teacher_gaps": teacher_gaps,
        "preference_cost": preference,
        "daily_overload": overload,
        "lecture_order_violations": inverted,
        "rule_penalty": rule_penalty,
        "soft_cost": soft_cost,
    }


def teacher_load(items, snapshot):
    """Lessons per (teacher resource, day) among `items`."""
    teacher_of = {c["id"]: f"teacher:{c['teacher_id']}" for c in snapshot["workloads"]
                  if c["teacher_id"] is not None}
    load = Counter()
    for candidate in items:
        teacher = teacher_of.get(candidate.component_id)
        if teacher is not None and not candidate.cancelled:
            load[teacher, candidate.day] += 1
    return load


def rule_terms(model, by_day, snapshot, options):
    """Add the timetable rules to the model: hard constraints for "must" rules and
    the penalty terms (excess lessons, too-long gaps) for "try" rules.

    The group rules count each student audience (see rule_audiences) on its own, so a
    subgroup's day is limited, not just the union of the course group's lessons."""
    rules = snapshot.get("rules") or {}
    base = teacher_base(snapshot)
    penalties = []

    def limit(count, rule, high):
        if rule["priority"] == "must":
            model.add(count <= rule["limit"])
        else:
            over = model.new_int_var(0, max(0, high), "rule_over")
            model.add_max_equality(over, [0, count - rule["limit"]])
            penalties.append(over)

    if rules.get("group_daily_max") or rules.get("max_gap"):
        audiences = rule_audiences(snapshot)
        cells = defaultdict(list)
        for candidate, variable in options:
            if not candidate.cancelled:
                for audience in audiences.get(candidate.component_id, ()):
                    cells[audience, candidate.day, candidate.slot].append(variable)
        audience_days = defaultdict(dict)
        for (audience, day, slot), variables in cells.items():
            # A student leaf already has an occupancy flag over the same lessons.
            flag = by_day.get((audience, day), {}).get(slot)
            if flag is None:
                flag = model.new_bool_var("audience_slot")
                model.add_max_equality(flag, variables)
            audience_days[audience, day][slot] = flag
        for slots in audience_days.values():
            rule = rules.get("group_daily_max")
            if rule:
                limit(sum(slots.values()), rule, len(slots))
            rule = rules.get("max_gap")
            if not rule:
                continue
            ordered = sorted(slots)
            for index, first in enumerate(ordered):
                for last in ordered[index + 1:]:
                    if last - first - 1 <= rule["limit"]:
                        continue
                    between = sum(slots[k] for k in ordered if first < k < last)
                    if rule["priority"] == "must":
                        model.add(slots[first] + slots[last] - 1 <= between)
                    else:
                        gap = model.new_bool_var("rule_gap")
                        model.add(gap >= slots[first] + slots[last] - 1 - between)
                        penalties.append(gap)
    rule = rules.get("teacher_daily_max")
    if rule:
        for (resource, day), slots in by_day.items():
            if resource.startswith("teacher:"):
                # Lessons fixed elsewhere use up the limit first. Only this search's own
                # lessons are bounded or penalised, so fixed lessons above the limit
                # neither make the model infeasible nor add a constant to the cost.
                room = max(0, rule["limit"] - base.get((resource, day), 0))
                limit(sum(slots.values()), {**rule, "limit": room}, len(slots))
    return penalties


def preferred_limits(snapshot):
    result = {}
    for component in snapshot["workloads"]:
        maximum = component.get("preferred_daily_max")
        if maximum:
            for leaf, members in audience_leaves(snapshot, component).items():
                if not members:
                    continue
                resource = "student:" + leaf
                result[resource] = min(maximum, result.get(resource, maximum))
    return result


class Occupancy:
    """Incremental index of chosen candidates with the exact rules of compatible().

    A candidate fits when its occurrence is not yet placed, no chosen candidate holds
    one of its resources at the same date and slot, it agrees with every chosen member
    of its series (series_agree), and a PE component keeps distinct days and at most
    two lessons per week. With `limits` (the snapshot's "must" timetable rules) it
    also keeps every cohort and teacher day inside those limits.
    """

    def __init__(self, items=(), limits=None):
        self.limits = limits
        if limits is not None:
            self.audience_slots, self.teacher_counts = limits.state()
        self.by_occurrence = {}
        self.cells = defaultdict(list)
        self.series = defaultdict(Counter)
        self.series_members = defaultdict(list)
        self.loose_members = defaultdict(list)
        self.pe = defaultdict(list)
        for item in items:
            self.add(item)

    def fits(self, candidate):
        if candidate.occurrence_id in self.by_occurrence:
            return False
        if candidate.pe_week is not None:
            same_week = self.pe[candidate.component_id, candidate.pe_week]
            if len(same_week) >= 2 or any(other.day == candidate.day for other in same_week):
                return False
        if candidate.pattern:
            # Members without loose weekdays are counted per pattern: one check per
            # distinct pattern instead of one per member.
            chosen = self.series.get(candidate.series)
            if chosen and any(count and not follows(candidate, pattern)
                              for pattern, count in chosen.items()):
                return False
            if any(not series_agree(candidate, other)
                   for other in self.loose_members.get(candidate.series, ())):
                return False
        cells = self.cells
        if any(cells.get((candidate.day, candidate.slot, resource))
               for resource in candidate.resources):
            return False
        return self.limits is None or self.limits.fits(
            candidate, self.audience_slots, self.teacher_counts)

    def fits_without(self, candidate, removed):
        """fits() as if the candidates in `removed` (id -> candidate) were not chosen."""
        for item in removed.values():
            self.remove(item)
        try:
            return self.fits(candidate)
        finally:
            for item in removed.values():
                self.add(item)

    def conflicts(self, candidate):
        """Chosen candidates that are individually incompatible with `candidate`."""
        found = {}
        other = self.by_occurrence.get(candidate.occurrence_id)
        if other is not None:
            found[id(other)] = other
        if candidate.pe_week is not None:
            for other in self.pe[candidate.component_id, candidate.pe_week]:
                if other.day == candidate.day:
                    found[id(other)] = other
        if candidate.pattern:
            for other in self.series_members.get(candidate.series, ()):
                if other.pattern and not series_agree(candidate, other):
                    found[id(other)] = other
        for resource in candidate.resources:
            for other in self.cells.get((candidate.day, candidate.slot, resource), ()):
                found[id(other)] = other
        return found

    def add(self, candidate):
        if self.limits is not None:
            self.limits.add(candidate, self.audience_slots, self.teacher_counts)
        self.by_occurrence[candidate.occurrence_id] = candidate
        for resource in candidate.resources:
            self.cells[candidate.day, candidate.slot, resource].append(candidate)
        if candidate.pattern:
            if candidate.loose:
                self.loose_members[candidate.series].append(candidate)
            else:
                self.series[candidate.series][candidate.pattern] += 1
            self.series_members[candidate.series].append(candidate)
        if candidate.pe_week is not None:
            self.pe[candidate.component_id, candidate.pe_week].append(candidate)

    def remove(self, candidate):
        if self.limits is not None:
            self.limits.add(candidate, self.audience_slots, self.teacher_counts, sign=-1)
        del self.by_occurrence[candidate.occurrence_id]
        for resource in candidate.resources:
            self.cells[candidate.day, candidate.slot, resource].remove(candidate)
        if candidate.pattern:
            if candidate.loose:
                self.loose_members[candidate.series].remove(candidate)
            else:
                self.series[candidate.series][candidate.pattern] -= 1
            self.series_members[candidate.series].remove(candidate)
        if candidate.pe_week is not None:
            self.pe[candidate.component_id, candidate.pe_week].remove(candidate)


def compatible(candidate, selected):
    """Whether `candidate` can join `selected` (a list or an Occupancy)."""
    if not isinstance(selected, Occupancy):
        selected = Occupancy(selected)
    return selected.fits(candidate)


def hands_on_keys(snapshot):
    keys = {}
    for component in snapshot["workloads"]:
        kind = component["lesson_type"]
        if kind in {"practical", "lab"}:
            group = component["course_group_id"], component["subject_id"], component["teacher_id"]
            keys[component["id"]] = group, (*group, kind)
    return keys


def hands_on_cost(items, keys):
    counts = Counter(
        (key, candidate.day)
        for candidate in items
        for key in keys.get(candidate.component_id, ())
    )
    return sum(count * (count - 1) // 2 for count in counts.values())


def greedy_search(pools, snapshot, weights, seed, deadline, iterations=200, progress=None):
    if progress:
        progress("constructing", total=len(pools))
    randomizer = random.Random(seed)
    selected = [pool[0] for pool in pools.values() if pool and pool[0].pinned]
    order = sorted(pools, key=lambda identifier: (len(pools[identifier]), identifier))
    groups = {c["id"]: c["course_group_id"] for c in snapshot["workloads"]}
    days = defaultdict(set)
    keys = hands_on_keys(snapshot)
    counts = Counter()

    def record_choice(candidate):
        if not candidate.cancelled:
            days[groups[candidate.component_id], candidate.day].add(candidate.slot)
        for key in keys.get(candidate.component_id, ()):
            counts[key, candidate.day] += 1

    for candidate in selected:
        record_choice(candidate)

    def choice_cost(candidate):
        slots = days.get((groups[candidate.component_id], candidate.day), set())
        delta = 0 if candidate.cancelled else window_count(slots | {candidate.slot}) - window_count(slots)
        spread = sum(counts[key, candidate.day] for key in keys.get(candidate.component_id, ()))
        return spread, delta, candidate.preference_cost, candidate.slot, candidate.day, candidate.room_id

    state = Occupancy(selected, rule_limits(snapshot))
    for identifier in order:
        if identifier in state.by_occurrence:
            continue
        options = sorted(pools[identifier], key=choice_cost)
        candidate = next((c for c in options if state.fits(c)), None)
        if candidate:
            selected.append(candidate)
            state.add(candidate)
            record_choice(candidate)

    def score(items):
        m = metrics(items, weights, snapshot)
        return (-len(items), hands_on_cost(items, keys), m["student_gaps"], m["daily_imbalance"], m["soft_cost"])

    best_score = score(selected) if iterations else None
    limits = state.limits
    # Taking a lesson out of a day can open a gap there that no later fits() sees.
    watch_gaps = limits is not None and limits.gap_max is not None
    if progress:
        progress("improving", placed=len(selected), total=len(pools))
    if not order:
        return selected, "HEURISTIC", []
    # Bounded displacement/reinsertion; pinned placements are never displaced.
    # Each trial edits the shared index and is undone unless it improves the score.
    for _ in range(iterations):
        if time.monotonic() >= deadline:
            break
        identifier = randomizer.choice(order)
        if not pools[identifier] or pools[identifier][0].pinned:
            continue
        option = randomizer.choice(pools[identifier])
        current = state.by_occurrence.get(identifier)
        removed = [current] if current is not None else []
        gaps_before = {}
        if watch_gaps:
            limits.remember_gaps(removed, state.audience_slots, gaps_before)
        for item in removed:
            state.remove(item)
        conflicts = state.conflicts(option)
        if any(c.pinned for c in conflicts.values()) or not state.fits_without(option, conflicts):
            for item in removed:
                state.add(item)
            continue
        if watch_gaps:
            # Days `current` left are already noted with their count from before.
            limits.remember_gaps(conflicts.values(), state.audience_slots, gaps_before)
        for item in conflicts.values():
            state.remove(item)
        removed += conflicts.values()
        added = [option]
        state.add(option)
        for missing in order:
            if missing not in state.by_occurrence:
                replacement = next((c for c in pools[missing] if state.fits(c)), None)
                if replacement:
                    state.add(replacement)
                    added.append(replacement)
        gone = {id(item) for item in removed}
        trial = [c for c in selected if id(c) not in gone] + added
        broken = watch_gaps and limits.gaps_grew(state.audience_slots, gaps_before)
        value = None if broken else score(trial)
        if not broken and value < best_score:
            selected, best_score = trial, value
            if progress:
                progress("improving", placed=len(selected), total=len(pools))
        else:
            for item in added:
                state.remove(item)
            for item in removed:
                state.add(item)
    return selected, "HEURISTIC", []


def gap_terms(model, slots):
    low, high = min(slots), max(slots)
    for slot in range(low + 1, high):
        left = model.new_bool_var("left")
        right = model.new_bool_var("right")
        model.add_max_equality(left, [v for k, v in slots.items() if k < slot])
        model.add_max_equality(right, [v for k, v in slots.items() if k > slot])
        gap = model.new_bool_var("gap")
        occupied_here = slots.get(slot, 0)
        model.add(gap >= left + right - occupied_here - 1)
        model.add(gap <= left)
        model.add(gap <= right)
        model.add(gap <= 1 - occupied_here)
        yield gap


def release_memory():
    """Return freed native solver memory to the OS between phases (glibc keeps it).

    Solvers are freed by reference counting; a full gc.collect() would only rescan
    millions of candidates (about a second each time on a large campus)."""
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # not glibc (Windows, macOS, musl)
        pass


def solution_score(selected, weights, snapshot, keys):
    """The CP phase priorities as one lexicographic key: coverage, cohort windows,
    balance plus same-day hands-on spread, then the weighted soft cost."""
    m = metrics(selected, weights, snapshot)
    return (-len(selected), m["student_gaps"],
            m["daily_imbalance"] + hands_on_cost(selected, keys), m["soft_cost"])


def neighbourhood_search(pools, snapshot, weights, seed, deadline, incumbent, limit, progress=None):
    """Large neighbourhood search for campuses too big for one CP-SAT model.

    Repeatedly frees the lessons of a few cohorts, keeps every other lesson fixed as
    occupied resources, and re-optimises the freed part with the same CP-SAT phases.
    Memory follows the neighbourhood size, not the campus. A neighbourhood result is
    kept only if the whole-campus score does not get worse, so hard constraints and
    the phase priorities hold exactly as in the single-model search.
    """
    keys = hands_on_keys(snapshot)
    component_group = {c["id"]: c["course_group_id"] for c in snapshot["workloads"]}
    occurrence_group = {o["id"]: component_group[o["component_id"]] for o in snapshot["occurrences"]}
    by_group = defaultdict(list)
    for identifier in pools:
        by_group[occurrence_group[identifier]].append(identifier)
    size = {group: sum(len(pools[i]) for i in ids) for group, ids in by_group.items()}
    if not by_group:
        return list(incumbent), "HEURISTIC_FALLBACK", []
    randomizer = random.Random(seed)
    selected, best = list(incumbent), solution_score(incumbent, weights, snapshot, keys)
    phases, improved_any, solved_any = [], False, False
    queue = []
    limits = rule_limits(snapshot)
    while True:
        remaining = deadline - time.monotonic()
        if remaining < 2:
            break
        if not queue:
            # Each round visits every cohort; the most windowed cohorts go first.
            windows = defaultdict(set)
            for candidate in selected:
                if not candidate.cancelled:
                    windows[component_group[candidate.component_id], candidate.day].add(candidate.slot)
            badness = Counter()
            for (group, _), slots in windows.items():
                badness[group] += window_count(slots)
            queue = sorted(by_group, key=lambda g: (-badness[g], randomizer.random()))
        chosen, total = [], 0
        target = min(limit, NEIGHBOURHOOD_CANDIDATES)
        while queue and (not chosen or total + size[queue[0]] <= target):
            group = queue.pop(0)
            chosen.append(group)
            total += size[group]
        freed = {i for group in chosen for i in by_group[group]}
        fixed = [c for c in selected if c.occurrence_id not in freed]
        state = Occupancy(fixed, limits)
        sub_pools = {i: [c for c in pools[i] if state.fits(c)] for i in by_group_order(by_group, chosen)}
        sub_incumbent = [c for c in selected if c.occurrence_id in freed]
        chosen_set = set(chosen)
        sub_snapshot = {
            **snapshot,
            "workloads": [w for w in snapshot["workloads"] if w["course_group_id"] in chosen_set],
            "cp_candidate_limit": None,
            # Lessons the rest of the campus keeps, for the teacher daily limit.
            "rule_base": teacher_load(fixed, snapshot),
        }
        rounds_left = max(1, len(queue) // max(1, len(chosen)) + 1)
        budget = min(remaining, max(NEIGHBOURHOOD_MIN_SECONDS, remaining / rounds_left))
        if progress:
            progress("neighbourhood", placed=len(selected), total=len(pools), cohorts=len(chosen))
        sub_selected, sub_status, _ = constraint_search(
            sub_pools, sub_snapshot, weights, seed, time.monotonic() + budget,
            incumbent=sub_incumbent,
        )
        release_memory()
        # A neighbourhood can be infeasible because of the lessons kept around it, so
        # INVALID_PINS there only means this round found nothing.
        solved_any = solved_any or sub_status not in {
            "HEURISTIC_FALLBACK", "MODEL_INVALID", "INVALID_PINS"}
        trial = fixed + sub_selected
        value = solution_score(trial, weights, snapshot, keys)
        improved = value < best
        if value <= best:
            selected, best = trial, value
            improved_any = improved_any or improved
        phases.append({"objective": "neighbourhood", "cohort_ids": chosen, "status": sub_status,
                       "candidates": total, "improved": improved})
    return selected, ("FEASIBLE" if solved_any else "HEURISTIC_FALLBACK"), phases


def by_group_order(by_group, chosen):
    return [identifier for group in chosen for identifier in by_group[group]]


def constraint_search(pools, snapshot, weights, seed, deadline, progress=None, incumbent=None):
    if incumbent is None:
        incumbent, _, _ = greedy_search(
            pools, snapshot, weights, seed, deadline, iterations=0, progress=progress
        )
    limit = snapshot.get("cp_candidate_limit", CP_CANDIDATE_LIMIT)
    if limit and sum(map(len, pools.values())) > limit and time.monotonic() < deadline:
        return neighbourhood_search(pools, snapshot, weights, seed, deadline, incumbent,
                                    limit, progress)
    if time.monotonic() >= deadline:
        # No time is left to build or solve a model: keep the constructive result.
        return incumbent, "HEURISTIC_FALLBACK", []
    if progress:
        progress("building_model", placed=len(incumbent), total=len(pools))
    incumbent_set = set(incumbent)
    # The bounds below take the incumbent as a valid timetable. Greedy can keep a gap
    # that pins left open, which a "must" rule forbids: such an incumbent is only a hint.
    hard_rules = rule_limits(snapshot)
    trusted = hard_rules is None or not hard_rules.broken_by(incumbent)
    complete = trusted and len(incumbent) == len(pools)
    model = cp_model.CpModel()
    options, occupancy, patterns = [], defaultdict(list), {}
    pe_days, pe_weeks = defaultdict(list), defaultdict(list)
    hands_on = defaultdict(list)
    keys = hands_on_keys(snapshot)
    # A complete incumbent proves maximum coverage. With rooms locked, selecting
    # a recurring pattern then selects exactly one candidate on each regular date.
    # Reuse that Boolean across weeks; partial cases retain dated decision variables.
    common = {}
    # Members with loose weekdays may leave the series pattern, so they keep dated
    # variables; the shared pattern Boolean applies to the other members.
    loose_member = {identifier for identifier, pool in pools.items()
                    if any(c.loose for c in pool)}
    deviations = []
    if complete and snapshot.get("room_stability", True):
        for identifier, pool in pools.items():
            if pool and pool[0].pattern is not None and identifier not in loose_member:
                key = pool[0].series
                choices = {c.pattern for c in pool}
                common[key] = choices if key not in common else common[key] & choices
    for identifier, pool in pools.items():
        choices = []
        for candidate in pool:
            key = (candidate.series, candidate.pattern)
            loose = identifier in loose_member and candidate.pattern is not None
            recurring = (candidate.series in common and candidate.pattern is not None
                         and not loose)
            if recurring and candidate.pattern not in common[candidate.series]:
                continue
            if recurring and key in patterns:
                variable = patterns[key]
            else:
                variable = model.new_bool_var(f"x{len(options)}")
                model.add_hint(variable, int(candidate in incumbent_set))
                if recurring:
                    patterns[key] = variable
            options.append((candidate, variable))
            choices.append(variable)
            for group in keys.get(candidate.component_id, ()):
                hands_on[group, candidate.day].append((identifier, variable))
            if candidate.pe_week is not None:
                pe_days[candidate.component_id, candidate.day].append(variable)
                pe_weeks[candidate.component_id, candidate.pe_week].append(variable)
            for resource in candidate.resources:
                occupancy[resource, candidate.day, candidate.slot].append(variable)
            if loose:
                if candidate.series not in common and key not in patterns:
                    patterns[key] = model.new_bool_var(f"p{len(patterns)}")
                deviations.append((candidate, variable))
            elif candidate.pattern is not None and not recurring:
                if key not in patterns:
                    patterns[key] = model.new_bool_var(f"p{len(patterns)}")
                model.add(variable <= patterns[key])
        if pool and pool[0].pinned:
            model.add(sum(choices) == 1)
        elif pool and (pool[0].pattern is None or pool[0].series not in common
                       or identifier in loose_member):
            model.add(sum(choices) <= 1)
    for variables in pe_days.values():
        model.add_at_most_one(variables)
    for variables in pe_weeks.values():
        model.add(sum(variables) <= 2)
    series = defaultdict(list)
    for (key, pattern), variable in patterns.items():
        series[key].append(variable)
    for variables in series.values():
        model.add_at_most_one(variables)
    # A loose member follows the chosen series pattern, or any slot of its own week
    # when that pattern's weekday is missing there (see follows()).
    by_series = defaultdict(list)
    for (key, pattern) in patterns:
        by_series[key].append(pattern)
    for candidate, variable in deviations:
        allowed = [patterns[candidate.series, pattern] for pattern in by_series[candidate.series]
                   if follows(candidate, pattern)]
        if allowed:
            model.add(variable <= sum(allowed))
        else:
            model.add(variable == 0)
    occupied = {}
    for key, variables in occupancy.items():
        model.add_at_most_one(variables)
        flag = model.new_bool_var(f"o{len(occupied)}")
        model.add(flag == sum(variables))
        occupied[key] = flag
    by_day = defaultdict(dict)
    for (resource, day, slot), variable in occupied.items():
        if not resource.startswith(("room:", "student:cross:")):
            by_day[resource, day][slot] = variable
    groups = {c["id"]: c["course_group_id"] for c in snapshot["workloads"]}
    cohort_slots = defaultdict(list)
    for candidate, variable in options:
        if not candidate.cancelled:
            cohort_slots[groups[candidate.component_id], candidate.day, candidate.slot].append(variable)
    for (group, day, slot), variables in cohort_slots.items():
        flag = model.new_bool_var("cohort_slot")
        model.add_max_equality(flag, variables)
        by_day[f"cohort:{group}", day][slot] = flag
    student_gaps, teacher_gaps, overloads, late_starts = [], [], [], []
    limits = preferred_limits(snapshot)
    daily_counts = defaultdict(dict)
    for (resource, day), slots in by_day.items():
        low, high = min(slots), max(slots)
        if resource.startswith("cohort:"):
            student_gaps.extend(gap_terms(model, slots))
            active = model.new_bool_var("active_day")
            model.add_max_equality(active, list(slots.values()))
            # Empty days use high + 1 as a sentinel and contribute zero to late starts.
            first = model.new_int_var(low, high + 1, "first_pair")
            model.add_min_equality(first, [high + 1 - (high + 1 - k) * v for k, v in slots.items()])
            late_starts.append(first - 1 - high * (1 - active))
        elif resource.startswith("teacher:"):
            teacher_gaps.extend(gap_terms(model, slots))
        if resource.startswith("student:"):
            count = model.new_int_var(0, high, "daily")
            model.add(count == sum(slots.values()))
            if resource in limits:
                over = model.new_int_var(0, high, "overload")
                model.add_max_equality(over, [0, count - limits[resource]])
                overloads.append(over)
            daily_counts[resource, week_index(snapshot["term"]["starts_on"], day)][
                as_date(day).weekday()
            ] = count
    rule_penalties = rule_terms(model, by_day, snapshot, options)
    balances = []
    limit = max((c.slot for c, _ in options), default=1)
    for (resource, week), days in daily_counts.items():
        counts = [days.get(day, 0) for day in snapshot["calendar"]["weekdays"]]
        high, low = (
            model.new_int_var(0, limit, "high"),
            model.new_int_var(0, limit, "low"),
        )
        model.add_max_equality(high, counts)
        model.add_min_equality(low, counts)
        balances.append(
            (high - low) * weights.get(resource.removeprefix("student:"), 1)
        )
    # Penalize every same-day pair of sessions for the same cohort/subject/lecturer.
    # Count each type separately as well as the combined practical and lab load.
    spread_penalties = []
    for entries in hands_on.values():
        limit = len({identifier for identifier, _ in entries})
        if limit < 2:
            continue
        daily_count = model.new_int_var(0, limit, "hands_on_daily")
        model.add(daily_count == sum(variable for _, variable in entries))
        costs = [n * (n - 1) // 2 for n in range(limit + 1)]
        penalty = model.new_int_var(0, costs[-1], "hands_on_penalty")
        model.add_element(daily_count, costs, penalty)
        spread_penalties.append(penalty)
    spread = sum(spread_penalties)
    count = sum(variable for _, variable in options)
    if trusted:
        model.add(count >= len(incumbent))
    lecture_order_cost = []
    if snapshot["calendar"].get("lecture_order") == "same_day":
        component_slots = defaultdict(list)
        components = {c["id"]: c for c in snapshot["workloads"]}
        for candidate, variable in options:
            if not candidate.cancelled:
                component_slots[
                    candidate.component_id, candidate.day, candidate.slot
                ].append(variable)
        flags = {}
        for key, variables in component_slots.items():
            flag = model.new_bool_var("component_slot")
            model.add_max_equality(flag, variables)
            flags[key] = flag
        by_date = defaultdict(lambda: ([], []))
        for (component_id, day, slot), flag in flags.items():
            component = components[component_id]
            key = day, component["subject_id"], component["course_group_id"]
            by_date[key][component["lesson_type"] == "lecture"].append((component, slot, flag))
        for others, lectures in by_date.values():
            for a, first_slot, first_flag in others:
                for b, second_slot, second_flag in lectures:
                    if first_slot >= second_slot or not audiences_overlap(a, b):
                        continue
                    inversion = model.new_bool_var("lecture_order")
                    model.add(inversion >= first_flag + second_flag - 1)
                    model.add(inversion <= first_flag)
                    model.add(inversion <= second_flag)
                    lecture_order_cost.append(inversion)
    quality = snapshot["calendar"].get("quality_weights", {})
    preferences = (
        sum(c.preference_cost * v for c, v in options) * quality.get("preferences", 1)
        + sum(teacher_gaps) * quality.get("teacher_gaps", 1)
        + sum(overloads) * quality.get("daily_overload", 1)
        + sum(lecture_order_cost) * quality.get("lecture_order", 1)
        + sum(late_starts) * quality.get("late_start", 1)
        + sum(rule_penalties) * quality.get("rules", 1)
    )
    objectives = [
        ("coverage", -count),
        ("student_gaps", sum(student_gaps)),
        ("balance", sum(balances) + spread),
        ("preferences", preferences),
    ]
    selected, phases, status_name = incumbent, [], "HEURISTIC_FALLBACK"
    remaining = deadline - time.monotonic()
    if incumbent and remaining > 1:
        if progress:
            progress("initial_solution", placed=len(incumbent), total=len(pools))
        warm = cp_model.CpSolver()
        warm.parameters.num_search_workers = 1
        warm.parameters.max_time_in_seconds = min(5, remaining * 0.2)
        warm.parameters.fix_variables_to_their_hinted_value = True
        warm_status = warm.solve(model)
        phases.append(
            {
                "objective": "initial_solution",
                "status": warm.status_name(warm_status),
                "seconds": warm.wall_time,
            }
        )
        if warm_status in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
            model.clear_hints()
            for index, value in enumerate(warm.response_proto.solution):
                model.add_hint(model.get_int_var_from_proto_index(index), value)
            status_name = "FEASIBLE"
        del warm  # release the native solver (and its model copy) before the next phase
        release_memory()
    if complete:
        # The one-choice upper bound proves full coverage without spending a solve on it.
        model.add(count == len(pools))
        if spread_penalties:
            model.add(spread <= hands_on_cost(incumbent, keys))
        objectives = objectives[1:]
        phases.append(
            {
                "objective": "coverage",
                "status": "OPTIMAL",
                "value": -len(pools),
                "seconds": 0.0,
            }
        )
        if metrics(incumbent, weights, snapshot)["student_gaps"] == 0:
            model.add(sum(student_gaps) == 0)
            objectives = objectives[1:]
            phases.append(
                {
                    "objective": "student_gaps",
                    "status": "OPTIMAL",
                    "value": 0,
                    "seconds": 0.0,
                }
            )
    for index, (name, expression) in enumerate(objectives):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        solver = cp_model.CpSolver()
        solver.parameters.random_seed = seed
        solver.parameters.num_search_workers = 1
        # Retain the complete constructive hint; large table-free Boolean models otherwise
        # spend the whole diploma-scale time budget in presolve on modest laptops.
        solver.parameters.cp_model_presolve = False
        solver.parameters.max_time_in_seconds = (
            remaining
            if index == len(objectives) - 1
            else remaining * (0.55 if index == 0 else 0.65)
        )
        if name != "coverage":
            # A time-limited phase must never discard a better known incumbent.
            current = metrics(selected, weights, snapshot)
            key = {"student_gaps": "student_gaps", "balance": "daily_imbalance",
                   "preferences": "soft_cost"}[name]
            limit = current[key]
            if name == "balance":
                limit += hands_on_cost(selected, keys)
            model.add(expression <= limit)
        model.minimize(expression)
        if progress:
            progress(name, objective=name, placed=len(selected), total=len(pools))
        callback = SearchProgress(progress, count, len(pools), name) if progress else None
        status = solver.solve(model, callback)
        status_name = solver.status_name(status)
        phases.append(
            {"objective": name, "status": status_name, "seconds": solver.wall_time}
        )
        if status not in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
            if (name == "coverage" and status == cp_model.INFEASIBLE
                    and not (trusted and incumbent)
                    and any(pool and pool[0].pinned for pool in pools.values())):
                # With no bound from the incumbent, every lesson but a pin may stay
                # unplaced in the coverage phase, so only the pins can make it infeasible
                # (with the "must" timetable rules, say a pinned gap nothing can close):
                # report them, do not hide it. A trusted incumbent already holds the
                # pins, so infeasibility then says nothing about them.
                status_name = "INVALID_PINS"
            elif index == 0 and incumbent and status != cp_model.MODEL_INVALID:
                status_name = "HEURISTIC_FALLBACK"
            break
        selected = [
            candidate for candidate, variable in options if solver.value(variable)
        ]
        value = (
            int(solver.value(expression))
            if not isinstance(expression, int)
            else expression
        )
        phases[-1]["value"] = value
        if progress:
            progress(name, objective=name, placed=len(selected), total=len(pools), solver_status=status_name)
        if (
            name == "coverage"
            and len(selected) < len(pools)
            and status == cp_model.FEASIBLE
        ):
            # Preserve the priority of completion: spend the rest on coverage.
            solver.parameters.max_time_in_seconds = max(
                0.001, deadline - time.monotonic()
            )
            if progress:
                progress("coverage_continued", placed=len(selected), total=len(pools))
            status = solver.solve(model, SearchProgress(progress, count, len(pools), "coverage_continued") if progress else None)
            phases.append(
                {
                    "objective": "coverage_continued",
                    "status": solver.status_name(status),
                    "seconds": solver.wall_time,
                }
            )
            if status in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
                result = [c for c, v in options if solver.value(v)]
                if len(result) >= len(selected):
                    selected = result
            break
        model.add(expression == value)
        del solver, callback  # one native solver at a time keeps peak memory flat
        release_memory()
        model.clear_hints()
        selected_set = set(selected)
        hinted = set()
        for candidate, variable in options:
            if variable.index not in hinted:
                model.add_hint(variable, int(candidate in selected_set))
                hinted.add(variable.index)
    if selected and status_name not in {"MODEL_INVALID", "HEURISTIC_FALLBACK", "INVALID_PINS"}:
        proven = {p["objective"] for p in phases if p["status"] == "OPTIMAL"}
        status_name = (
            "OPTIMAL"
            if {"coverage", "student_gaps", "balance", "preferences"} <= proven
            else "FEASIBLE"
        )
    return selected, status_name, phases


class SearchProgress(cp_model.CpSolverSolutionCallback):
    def __init__(self, progress, count, total, stage):
        super().__init__()
        self.progress, self.count, self.total, self.stage = progress, count, total, stage
        self.last = 0.

    def on_solution_callback(self):
        now = time.monotonic()
        if now - self.last >= 1:
            self.last = now
            self.progress(self.stage, placed=int(self.value(self.count)), total=self.total)


def generate(snapshot: dict, algorithm="cp_sat", seed=1, seconds=60, progress=None) -> dict:
    started = time.perf_counter()
    if progress:
        progress("preparing", total=len(snapshot["occurrences"]))
    room_limit = snapshot.get("room_candidate_limit", ROOM_CANDIDATE_LIMIT)
    pools, reasons, weights, capped = candidates_for(snapshot, room_limit)
    # Candidates live until the end of the run and contain no reference cycles:
    # keep the cyclic collector from rescanning millions of them during the search.
    gc.freeze()
    try:
        return _search(snapshot, algorithm, seed, seconds, progress, started,
                       pools, reasons, weights, capped, room_limit)
    finally:
        gc.unfreeze()


def _search(snapshot, algorithm, seed, seconds, progress, started,
            pools, reasons, weights, capped, room_limit):
    preparation_seconds = time.perf_counter() - started
    if progress:
        progress("candidates_ready", total=len(pools), candidate_count=sum(map(len, pools.values())),
                 preparation_seconds=preparation_seconds)
    invalid_pins = [
        pin["occurrence_id"]
        for pin in snapshot["pins"]
        if not pools.get(pin["occurrence_id"])
    ]
    if invalid_pins:
        return {
            "status": "INVALID_PINS",
            "assignments": [],
            "invalid_pins": invalid_pins,
            "diagnostics": reasons,
            "report": validate(snapshot, []),
            "elapsed_seconds": time.perf_counter() - started,
        }
    pins = [pool[0] for pool in pools.values() if pool and pool[0].pinned]
    pinned_state, pins_compatible = Occupancy(), True
    for pin in pins:
        if not pinned_state.fits(pin):
            pins_compatible = False
            break
        pinned_state.add(pin)
    limits = rule_limits(snapshot)
    others = (c for pool in pools.values() for c in pool if not c.pinned)
    if pins_compatible and limits is not None and limits.broken_by(pins, others):
        # Pins alone break a "must" rule: no timetable can satisfy both, and the
        # report names the broken rule.
        return {
            "status": "INVALID_PINS",
            "assignments": [],
            "diagnostics": reasons,
            "report": validate(snapshot, [pin.assignment() for pin in pins]),
            "elapsed_seconds": time.perf_counter() - started,
        }
    if not pins_compatible:
        return {
            "status": "INVALID_PINS",
            "assignments": [],
            "diagnostics": reasons,
            "report": validate(snapshot, []),
            "elapsed_seconds": time.perf_counter() - started,
        }
    deadline = time.monotonic() + seconds
    widened, incumbent = set(), None
    if capped:
        # The room cap is a search-space reduction, not a restriction: give every
        # capped workload that the construction cannot fully place all its rooms.
        trial, _, _ = greedy_search(pools, snapshot, weights, seed, deadline, iterations=0)
        placed = {c.occurrence_id for c in trial}
        component_of = {o["id"]: o["component_id"] for o in snapshot["occurrences"]}
        widened = {component_of[i] for i in pools if i not in placed} & capped
        if widened:
            extra_pools, extra_reasons, _, _ = candidates_for(
                snapshot, room_limit, components=widened, unlimited=widened)
            pools.update(extra_pools)
            reasons.update(extra_reasons)
            if progress:
                progress("candidates_widened", total=len(pools),
                         candidate_count=sum(map(len, pools.values())))
        else:
            incumbent = trial
    if algorithm == "cp_sat":
        selected, status, phases = constraint_search(
            pools, snapshot, weights, seed, deadline, progress=progress, incumbent=incumbent
        )
        if status == "INVALID_PINS":
            # The pins cannot all hold together with the hard rules; the report names
            # what the pins alone already break.
            return {
                "status": "INVALID_PINS",
                "assignments": [],
                "diagnostics": reasons,
                "report": validate(snapshot, [pin.assignment() for pin in pins]),
                "phases": phases,
                "elapsed_seconds": time.perf_counter() - started,
            }
    else:
        selected, status, phases = greedy_search(
            pools, snapshot, weights, seed, deadline, progress=progress
        )
    assignments = [c.assignment() for c in selected]
    if progress:
        progress("validating", placed=len(assignments), total=len(pools), solver_status=status)
    report = validate(snapshot, assignments)
    unplaced = {
        identifier: reasons[identifier] or [{"code": "search_incomplete"}]
        for identifier in report["unplaced_occurrences"]
    }
    return {
        "status": status,
        "assignments": assignments,
        "report": report,
        "diagnostics": unplaced,
        "metrics": metrics(selected, weights, snapshot),
        "phases": phases,
        "elapsed_seconds": time.perf_counter() - started,
        "preparation_seconds": preparation_seconds,
        "algorithm": algorithm,
        "seed": seed,
        "room_candidates": {
            "limit": room_limit,
            "capped_workloads": len(capped),
            "widened_workloads": len(widened),
        },
    }
