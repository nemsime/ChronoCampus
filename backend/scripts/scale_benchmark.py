"""Measure generation on a campus k times larger than the synthetic demo.

Run from backend: python -m scripts.scale_benchmark --scale 1 2 4 8 --seconds 60

Each size runs in its own process: it seeds k copies of the synthetic campus into an
in-memory SQLite database with the same code as `manage seed-demo-synthetic --copies k`
(no SQL Server and no real passwords), builds the full-time solver snapshot of every
present-form cohort through the production code, then generates and validates. The
reported peak memory belongs to that size alone. Production limits to compare with:
SOLVER_MEMORY_MB (default 2048) and search_seconds + SOLVER_GRACE_SECONDS (240 s).
"""

import argparse
import json
import multiprocessing
import resource
import time
from types import SimpleNamespace


def seeded_snapshot(copies):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app import demo
    from app.db import models as m
    from app.demo_synthetic import load_fixture, populate_synthetic_demo, scale_fixture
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
        populate_synthetic_demo(db, scale_fixture(load_fixture(), copies), {})
        term = next(t for t in db.scalars(select(m.Term)) if "present" in t.name)
        cohorts = sorted(set(db.scalars(
            select(m.Workload.course_group_id).where(m.Workload.term_id == term.id))))
        version = m.ScheduleVersion(term_id=term.id, name="scale", cohort_ids=cohorts,
                                    base_versions={})
        db.add(version)
        db.flush()
        started = time.perf_counter()
        snapshot = build_snapshot(db, version, materialize=True)
        return snapshot, time.perf_counter() - started


def run(k, seconds, algorithm, queue):
    from app.scheduling.solver import generate
    from app.scheduling.validation import validate

    started = time.perf_counter()
    campus, snapshot_seconds = seeded_snapshot(k)
    seeding = time.perf_counter() - started - snapshot_seconds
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
        "seeding_seconds": round(seeding, 1),
        "snapshot_seconds": round(snapshot_seconds, 1),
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
    context = multiprocessing.get_context("spawn")
    for k in args.scale:
        queue = context.Queue()
        process = context.Process(target=run, args=(k, args.seconds, args.algorithm, queue))
        process.start()
        process.join()
        print(json.dumps(queue.get() if not queue.empty() else {"scale": k, "failed": process.exitcode}),
              flush=True)


if __name__ == "__main__":
    main()
