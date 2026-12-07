"""Measure generation on a campus k times larger than the synthetic demo.

Run from backend: python -m scripts.scale_benchmark --scale 1 2 4 8 --seconds 60

The 840-student synthetic demo is seeded into an in-memory SQLite database (no SQL
Server and no accounts with real passwords), its full-time solver snapshot is built
by the production code, and every cohort, subgroup, lab group, room, lecturer and
workload is cloned k times with new IDs. Each size runs in its own process so the
reported peak memory belongs to that size alone. Production limits to compare with:
SOLVER_MEMORY_MB (default 2048) and search_seconds + SOLVER_GRACE_SECONDS (240 s).
"""

import argparse
import copy
import json
import multiprocessing
import resource
import time
from types import SimpleNamespace

ID_STRIDE = 10**6


def demo_snapshot():
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app import demo
    from app.db import models as m
    from app.demo_synthetic import load_fixture, populate_synthetic_demo
    from app.jobs.models import QueueAdmission
    from app.scheduling.snapshot import build_snapshot

    # Demo accounts are never used here: skip password hashing entirely.
    demo.secrets = SimpleNamespace(token_urlsafe=lambda _: "unused")
    demo.password_hash = lambda _: "unused"
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    m.Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all([m.DataRevision(id=1, revision=0), QueueAdmission(id=1, name="generation")])
        db.commit()
        populate_synthetic_demo(db, load_fixture(), {})
        term = next(t for t in db.scalars(select(m.Term)) if "present" in t.name)
        cohorts = sorted(set(db.scalars(
            select(m.Workload.course_group_id).where(m.Workload.term_id == term.id))))
        version = m.ScheduleVersion(term_id=term.id, name="scale", cohort_ids=cohorts,
                                    base_versions={})
        db.add(version)
        db.flush()
        return build_snapshot(db, version, materialize=True)


def scale(snapshot, k):
    """Clone the campus k times; clones share the calendar but no people or rooms."""
    out = copy.deepcopy(snapshot)
    references = ("course_group_id", "small_group_id", "lab_group_id", "teacher_id",
                  "room_id", "subject_id", "component_id")
    for key in ("groups", "subgroups", "lab_groups", "rooms", "teachers", "workloads",
                "occurrences", "availability"):
        out[key] = [
            {**row, "id": row["id"] + i * ID_STRIDE,
             **{ref: row[ref] + i * ID_STRIDE for ref in references if row.get(ref) is not None}}
            for i in range(k) for row in snapshot[key]
        ]
    out["cohort_ids"] = [c + i * ID_STRIDE for i in range(k) for c in snapshot["cohort_ids"]]
    if any(p["course_group_id"] is not None for p in out["periods"]):
        raise SystemExit("cohort-specific teaching periods are not cloned")
    return out


def run(snapshot, k, seconds, algorithm, queue):
    from app.scheduling.solver import generate
    from app.scheduling.validation import validate

    campus = scale(snapshot, k)
    started = time.perf_counter()
    result = generate(campus, algorithm=algorithm, seconds=seconds)
    total = time.perf_counter() - started
    report = validate(campus, result["assignments"])
    cohorts = set(campus["cohort_ids"])
    queue.put({
        "scale": k,
        "students": sum(g["capacity"] for g in campus["groups"] if g["id"] in cohorts),
        "lessons": len(campus["occurrences"]),
        "rooms": len(campus["rooms"]),
        "preparation_seconds": round(result["preparation_seconds"], 1),
        "total_seconds": round(total, 1),
        "peak_memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
        "status": result["status"],
        "unplaced": len(report["unplaced_occurrences"]),
        "issues": len(report["issues"]),
        "cohort_windows": report["compactness"]["cohort_windows"],
        "room_candidates": result["room_candidates"],
        "neighbourhoods": sum(p["objective"] == "neighbourhood" for p in result["phases"]),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scale", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--algorithm", choices=["cp_sat", "greedy_local"], default="cp_sat")
    args = parser.parse_args()
    snapshot = demo_snapshot()
    context = multiprocessing.get_context("spawn")
    for k in args.scale:
        queue = context.Queue()
        process = context.Process(target=run, args=(snapshot, k, args.seconds, args.algorithm, queue))
        process.start()
        process.join()
        print(json.dumps(queue.get() if not queue.empty() else {"scale": k, "failed": process.exitcode}),
              flush=True)


if __name__ == "__main__":
    main()
