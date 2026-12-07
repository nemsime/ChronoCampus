"""Indexes and the room cap added for large campuses must not change any decision."""

import random
from copy import deepcopy

from test_scheduling import sample_snapshot

from app.calendar.rules import audiences_overlap, lesson_slot, overlaps
from app.scheduling.solver import Candidate, Occupancy, candidates_for, generate
from app.scheduling.validation import validate


def agree(a, b):
    """Some series pattern lets both members be chosen (written out over all patterns)."""
    def allows(member, pattern):
        return member.pattern == pattern or (
            member.pattern[0] == pattern[0] and pattern[1] in member.loose)
    options = {a.pattern, b.pattern} | {(a.pattern[0], weekday) + a.pattern[2:]
                                       for weekday in a.loose | b.loose}
    return any(allows(a, pattern) and allows(b, pattern) for pattern in options)


def naive_compatible(candidate, selected):
    """The original pairwise rule, kept as the specification of Occupancy.fits()."""
    pe_weekly_count = 0
    for other in selected:
        if candidate.occurrence_id == other.occurrence_id:
            return False
        if (candidate.pe_week is not None and candidate.component_id == other.component_id
                and candidate.pe_week == other.pe_week):
            pe_weekly_count += 1
            if candidate.day == other.day or pe_weekly_count >= 2:
                return False
        if (candidate.series == other.series and candidate.pattern and other.pattern
                and not agree(candidate, other)):
            return False
        if (candidate.day == other.day and candidate.slot == other.slot
                and set(candidate.resources).intersection(other.resources)):
            return False
    return True


def random_candidate(rng, identifier):
    pe = rng.random() < 0.3
    return Candidate(
        occurrence_id=rng.randint(1, 25), component_id=rng.randint(1, 3),
        day=rng.choice(["2026-09-07", "2026-09-08", "2026-09-14"]), slot=rng.randint(1, 3),
        starts_at="09:30", ends_at="10:50", room_id=None, cancelled=False, pinned=False,
        series=f"{rng.randint(1, 3)}:0",
        pattern=rng.choice([None, (0, 0, 1, 1), (0, 1, 2, 1), (1, 0, 1, 2)]),
        resources=tuple(rng.sample(["room:1", "room:2", "teacher:1", "student:a", "student:b"],
                                   rng.randint(0, 3))),
        preference_cost=identifier, pe_week=rng.choice([0, 1]) if pe else None,
        loose=rng.choice([frozenset(), frozenset(), frozenset({1}), frozenset({0, 1})]),
    )


def test_occupancy_matches_pairwise_rule_through_adds_and_removals():
    rng = random.Random(4)
    for _ in range(300):
        selected, state = [], Occupancy()
        for step in range(40):
            candidate = random_candidate(rng, step)
            assert state.fits(candidate) == naive_compatible(candidate, selected)
            conflicts = state.conflicts(candidate)
            assert {id(c) for c in conflicts.values()} == {
                id(c) for c in selected if not naive_compatible(candidate, [c])}
            if state.fits(candidate):
                selected.append(candidate)
                state.add(candidate)
            elif selected and rng.random() < 0.3:
                victim = selected.pop(rng.randrange(len(selected)))
                state.remove(victim)


def naive_pair_issues(snapshot, assignments):
    """All-pairs conflict check: the specification of the indexed one in validate()."""
    components = {c["id"]: c for c in snapshot["workloads"]}
    occurrences = {o["id"]: o for o in snapshot["occurrences"]}
    independent = {lab["id"] for lab in snapshot["lab_groups"] if lab.get("small_group_id") is None}
    issues, effective, seen = [], [], set()
    for assignment in assignments:
        identifier = assignment["occurrence_id"]
        if identifier not in occurrences or identifier in seen:
            continue
        seen.add(identifier)
        component = components[occurrences[identifier]["component_id"]]
        if assignment.get("cancelled"):
            continue
        for other, other_component in effective:
            if other["day"] != assignment["day"] or not overlaps(
                    other["starts_at"], other["ends_at"], assignment["starts_at"], assignment["ends_at"]):
                continue
            for condition, code in (
                (assignment["room_id"] is not None and other["room_id"] == assignment["room_id"], "room_conflict"),
                (component["teacher_id"] is not None and other_component["teacher_id"] == component["teacher_id"],
                 "teacher_conflict"),
                (audiences_overlap(component, other_component, independent), "group_conflict"),
            ):
                if condition:
                    issues.append({"occurrence_id": identifier,
                                   "other_occurrence_id": other["occurrence_id"], "code": code})
        effective.append((assignment, component))
    return issues


def test_indexed_conflicts_equal_all_pairs_check():
    rng = random.Random(9)
    snapshot = sample_snapshot()
    snapshot["groups"].append({"id": 2, "capacity": 20})
    snapshot["subgroups"] = [{"id": 1, "course_group_id": 1, "capacity": 10},
                             {"id": 2, "course_group_id": 1, "capacity": 10}]
    snapshot["teachers"].append({"id": 2, "is_active": True})
    snapshot["workloads"] = [
        dict(snapshot["workloads"][0], id=c, course_group_id=1 + c % 2, teacher_id=1 + c % 3 // 2,
             small_group_id=(None, 1, 2)[c % 3] if c % 2 else None, lesson_type="lecture", equipment_ids=[])
        for c in range(1, 9)
    ]
    snapshot["occurrences"] = [{"id": i, "component_id": 1 + i % 8, "ordinal": i // 8} for i in range(1, 60)]
    for _ in range(50):
        assignments = []
        for occurrence in rng.sample(snapshot["occurrences"], 40) + rng.sample(snapshot["occurrences"], 5):
            slot = rng.randint(1, 3)
            start, end = lesson_slot(snapshot["calendar"], slot)
            assignments.append(dict(occurrence_id=occurrence["id"], day=rng.choice(["2026-09-07", "2026-09-08"]),
                                    slot=slot, starts_at=start, ends_at=end, room_id=rng.choice([1, 2, None]),
                                    cancelled=rng.random() < 0.1))
        pair_codes = {"room_conflict", "teacher_conflict", "group_conflict"}
        indexed = [i for i in validate(snapshot, assignments)["issues"] if i["code"] in pair_codes]
        assert indexed == naive_pair_issues(snapshot, assignments)


def many_rooms_snapshot(count):
    snapshot = sample_snapshot()
    snapshot["workloads"] = snapshot["workloads"][:1]
    snapshot["occurrences"] = snapshot["occurrences"][:2]
    snapshot["rooms"] = [{"id": i, "capacity": 20 + i, "room_type": "classroom", "equipment_ids": []}
                         for i in range(1, count + 1)]
    return snapshot


def test_room_cap_keeps_best_fitting_rooms_and_is_exact_below_the_cap():
    snapshot = many_rooms_snapshot(6)
    full, _, _, capped = candidates_for(snapshot, room_limit=None)
    assert not capped and {c.room_id for c in full[1]} == set(range(1, 7))
    same, _, _, capped = candidates_for(snapshot, room_limit=6)
    assert not capped and same == full
    small, _, _, capped = candidates_for(snapshot, room_limit=2)
    assert capped == {1}
    assert {c.room_id for c in small[1]} == {1, 2}  # smallest adequate rooms


def test_capped_workload_is_widened_when_its_best_rooms_are_unavailable():
    snapshot = many_rooms_snapshot(6)
    snapshot["room_candidate_limit"] = 2
    snapshot["availability"] = [
        dict(room_id=room, teacher_id=None, starts_on="2026-09-07", ends_on="2026-09-18",
             parity="every", weekday=None, from_time="08:00", until_time="22:00", kind="unavailable")
        for room in (1, 2)
    ]
    for algorithm in ("cp_sat", "greedy_local"):
        result = generate(deepcopy(snapshot), algorithm, seconds=2)
        assert result["report"]["complete"], result["diagnostics"]
        assert result["room_candidates"] == {"limit": 2, "capped_workloads": 1, "widened_workloads": 1}
        assert {a["room_id"] for a in result["assignments"]} <= {3, 4, 5, 6}


def two_cohort_snapshot():
    snapshot = sample_snapshot()
    snapshot["groups"].append({"id": 2, "capacity": 20})
    snapshot["teachers"].append({"id": 2, "is_active": True})
    extra = [dict(component, id=component["id"] + 10, course_group_id=2, teacher_id=2)
             for component in snapshot["workloads"]]
    snapshot["workloads"] += extra
    snapshot["occurrences"] += [dict(o, id=o["id"] + 10, component_id=o["component_id"] + 10)
                                for o in snapshot["occurrences"]]
    return snapshot


def test_neighbourhood_search_keeps_a_valid_complete_timetable():
    whole = generate(two_cohort_snapshot(), seconds=4)
    assert whole["report"]["complete"]
    assert all(p["objective"] != "neighbourhood" for p in whole["phases"])

    snapshot = two_cohort_snapshot()
    snapshot["cp_candidate_limit"] = 1  # force one cohort per neighbourhood
    split = generate(snapshot, seconds=8)
    assert split["report"]["complete"], split["report"]["issues"]
    assert not split["report"]["issues"]
    neighbourhoods = [p for p in split["phases"] if p["objective"] == "neighbourhood"]
    assert neighbourhoods and all(len(p["cohort_ids"]) == 1 for p in neighbourhoods)
    assert split["metrics"]["cohort_windows"] <= whole["metrics"]["cohort_windows"]
