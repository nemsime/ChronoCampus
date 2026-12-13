"""Shared calendar rules expressed in dates and integer minutes."""

from datetime import date, timedelta


def minutes(value) -> int:
    parts = str(value).split(":")
    return int(parts[0]) * 60 + int(parts[1])


def clock(value: int) -> str:
    if not 0 <= value < 1440:
        raise ValueError("outside_operating_hours")
    return f"{value // 60:02d}:{value % 60:02d}"


def lesson_slot(config: dict, number: int) -> tuple[str, str]:
    if number < 1:
        raise ValueError("invalid_slot")
    start = minutes(config["first_start"])
    for previous in range(1, number):
        start += config["lesson_minutes"] + config["break_overrides"].get(
            str(previous), config["break_minutes"]
        )
    end = start + config["lesson_minutes"]
    if config.get("operating_end") and end > minutes(config["operating_end"]):
        raise ValueError("outside_operating_hours")
    return clock(start), clock(end)


def as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def academic_start_year(academic_year, starts_on) -> int:
    label = (academic_year or "")[:4]
    if label.isdigit():
        return int(label)
    start = as_date(starts_on)
    return start.year - (start.month < 9)


def week_index(start, day) -> int:
    first = as_date(start)
    monday = first - timedelta(days=first.weekday())
    return (as_date(day) - monday).days // 7


def parity(start, day) -> str:
    return "numerator" if week_index(start, day) % 2 == 0 else "denominator"


def dates_between(start, end):
    current = as_date(start)
    while current <= as_date(end):
        yield current
        current += timedelta(days=1)


def teaching_dates(snapshot: dict, group_id: int) -> list[date]:
    """Eligible days before holiday policy. Exams never shift term week parity."""
    term, config = snapshot["term"], snapshot["calendar"]
    periods = [p for p in snapshot["periods"] if p["course_group_id"] == group_id]
    if not periods:
        periods = [p for p in snapshot["periods"] if p["course_group_id"] is None]
    if not periods:
        return []
    exam_days = {
        day
        for exam in term.get("exam_weeks", ())
        for day in dates_between(exam["starts_on"], exam["ends_on"])
    }
    every_other = term.get("week_pattern") == "every_other"
    selected_parity = "denominator" if term.get("first_week") == "even" else "numerator"
    return [
        day
        for day in dates_between(term["starts_on"], term["ends_on"])
        if day.weekday() in config["weekdays"]
        and day not in exam_days
        and (not every_other or parity(term["starts_on"], day) == selected_parity)
        and any(as_date(p["starts_on"]) <= day <= as_date(p["ends_on"]) for p in periods)
    ]


def allowed_slots(snapshot: dict, group_id: int, day) -> list[int]:
    day = as_date(day)
    config = snapshot["calendar"]
    allowed = set(range(1, config["ordinary_slots"] + 1))
    for permission in snapshot["extra_permissions"]:
        if permission["course_group_id"] not in {None, group_id}:
            continue
        if (
            not as_date(permission["starts_on"])
            <= day
            <= as_date(permission["ends_on"])
        ):
            continue
        if permission["weekday"] is not None and day.weekday() != permission["weekday"]:
            continue
        for number in permission["slots"]:
            try:
                start, end = lesson_slot(config, number)
            except ValueError:
                continue
            if minutes(permission["from_time"]) <= minutes(start) and minutes(
                end
            ) <= minutes(permission["until_time"]):
                allowed.add(number)
    result = []
    for number in sorted(allowed):
        try:
            lesson_slot(config, number)
            result.append(number)
        except ValueError:
            continue
    return result


def overlaps(start_a, end_a, start_b, end_b) -> bool:
    return minutes(start_a) < minutes(end_b) and minutes(start_b) < minutes(end_a)


def resource_rule_matches(rule: dict, snapshot: dict, day, start, end) -> bool:
    day = as_date(day)
    return (
        as_date(rule["starts_on"]) <= day <= as_date(rule["ends_on"])
        and (rule["weekday"] is None or rule["weekday"] == day.weekday())
        and rule["parity"] in {"every", parity(snapshot["term"]["starts_on"], day)}
        and overlaps(start, end, rule["from_time"], rule["until_time"])
    )


def audience_size(snapshot: dict, component: dict) -> int:
    for collection, key in (
        ("lab_groups", "lab_group_id"),
        ("subgroups", "small_group_id"),
        ("groups", "course_group_id"),
    ):
        if component.get(key):
            return next(
                item["capacity"]
                for item in snapshot[collection]
                if item["id"] == component[key]
            )
    raise ValueError("invalid_audience")


def audiences_overlap(first: dict, second: dict, independent_labs=()) -> bool:
    if first["course_group_id"] != second["course_group_id"]:
        return False
    small_a, small_b = first.get("small_group_id"), second.get("small_group_id")
    lab_a, lab_b = first.get("lab_group_id"), second.get("lab_group_id")
    if lab_a and lab_b:
        # Missing parent on a historical nested workload meant broad membership.
        # New independent labs have their own explicit cohort parent in the catalog.
        if bool(small_a) == bool(small_b) or lab_a in independent_labs or lab_b in independent_labs:
            return lab_a == lab_b
    return not (small_a and small_b and small_a != small_b)


def audience_leaves(snapshot: dict, component: dict) -> dict[str, int]:
    """Conflict resources and known audience sizes, including unpartitioned remainders."""
    group_id = component["course_group_id"]
    group = next(g for g in snapshot["groups"] if g["id"] == group_id)
    smalls = [s for s in snapshot["subgroups"] if s["course_group_id"] == group_id]
    leaves = {}
    independent = [lab for lab in snapshot["lab_groups"] if lab.get("small_group_id") is None
                   and lab.get("course_group_id") == group_id]
    if independent and snapshot["calendar"].get("cross_partition_overlap", "assume_overlap") != "assume_overlap":
        raise ValueError("invalid_cross_partition_overlap")
    for lab in independent:
        lab_id = lab["id"]
        if component.get("lab_group_id") == lab_id:
            # One token per possible intersection enforces P/L exclusion without
            # treating a hypothetical intersection as a known number of students.
            return {f"lab:{lab_id}": lab["capacity"],
                    **{f"cross:{s['id']}:{lab_id}": 0 for s in smalls}}
        if not component.get("lab_group_id"):
            if component.get("small_group_id"):
                leaves[f"cross:{component['small_group_id']}:{lab_id}"] = 0
            else:
                leaves[f"lab:{lab_id}"] = lab["capacity"]
    for small in smalls:
        if (
            component.get("small_group_id")
            and component["small_group_id"] != small["id"]
        ):
            continue
        labs = [
            lab
            for lab in snapshot["lab_groups"]
            if lab["small_group_id"] == small["id"]
        ]
        for lab in labs:
            if (
                not component.get("lab_group_id")
                or component["lab_group_id"] == lab["id"]
            ):
                leaves[f"lab:{lab['id']}"] = lab["capacity"]
        remainder = small["capacity"] - sum(lab["capacity"] for lab in labs)
        if remainder > 0 and not component.get("lab_group_id"):
            leaves[f"small:{small['id']}:rest"] = remainder
    remainder = group["capacity"] - sum(s["capacity"] for s in smalls)
    if remainder > 0 and not component.get("small_group_id"):
        leaves[f"group:{group_id}:rest"] = remainder
    return leaves


def required_pairs(hours: int, units: int | None) -> int:
    if not units:
        raise ValueError("academic_units_required")
    if hours <= 0 or hours % units:
        raise ValueError("indivisible_workload")
    return hours // units


def requires_pe(group, term) -> bool:
    academic_year = academic_start_year(term.get("academic_year"), term["starts_on"])
    return group.get("admission_year") in {academic_year, academic_year - 1}


def pe_workload_errors(component, group, term, calendar) -> list[str]:
    errors = []
    if not requires_pe(group, term):
        errors.append("pe_year_ineligible")
    units = calendar["academic_hours_per_lesson"]
    if not units or component["semester_hours"] != 2 * calendar["teaching_weeks"] * units:
        errors.append("pe_weekly_hours")
    if component["small_group_id"] is not None or component["lab_group_id"] is not None:
        errors.append("pe_whole_cohort_required")
    if component["teacher_id"] is not None:
        errors.append("pe_teacher_not_permitted")
    if component["equipment_ids"]:
        errors.append("pe_equipment_not_permitted")
    return errors


def window_count(slots) -> int:
    return max(slots) - min(slots) + 1 - len(slots) if slots else 0


def cohort_compactness(occupied) -> dict:
    """Summarize the union of delivered slots per occupied (cohort, date)."""
    gaps = [window_count(slots) for slots in occupied.values()]
    with_windows = sum(gap > 0 for gap in gaps)
    return {
        "occupied_cohort_days": len(gaps),
        "cohort_windows": sum(gaps),
        "cohort_days_with_windows": with_windows,
        "cohort_window_day_percent": round(100 * with_windows / len(gaps), 2) if gaps else 0,
        "cohort_late_starts": sum(min(slots) - 1 for slots in occupied.values()),
    }
