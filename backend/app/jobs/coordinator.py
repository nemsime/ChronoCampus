"""One local generation coordinator: python -m app.jobs.coordinator."""

import os
import uuid

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.config import get_settings
from app.core.shutdown import shutdown_event
from app.db.session import get_engine
from app.jobs.generation import execute_claim
from app.jobs.queue import claim_job, recover_expired, worker_heartbeat
from app.observability import telemetry

# pyodbc raises deadlocks (40001) as its base Error, which SQLAlchemy wraps as a plain
# DBAPIError, so catch that rather than only OperationalError.
DATABASE_ERRORS = (DBAPIError, PoolTimeoutError)


def transient(error):
    # Pool checkout timeouts, ODBC timeouts (HYT00, HYT01), lost connections (08xxx)
    # and deadlocks (40001) clear on their own.
    if isinstance(error, PoolTimeoutError):
        return True
    args = getattr(error.orig, "args", ())
    state = args[0] if args and isinstance(args[0], str) else ""
    return state.startswith("08") or state in ("HYT00", "HYT01", "40001")


def process_once(engine, instance_id, *, shutdown=None):
    recover_expired(engine, "generation")
    worker_heartbeat(engine, instance_id, "coordinator")
    claim = claim_job(engine, "generation", instance_id)
    if claim is None:
        return False
    try:
        worker_heartbeat(
            engine,
            instance_id,
            "coordinator",
            status="running",
            current_job_id=claim.job_id,
        )
        execute_claim(engine, claim, shutdown=shutdown)
    except DATABASE_ERRORS as error:
        # The database is failing, so the claim cannot be released here. Record which
        # job stays claimed: once its lease runs out, recover_expired retries it, or
        # fails it if no attempts are left.
        telemetry.exception_event(
            "coordinator.claim_interrupted", error, job_id=claim.job_id
        )
        raise
    # execute_claim has recorded the result, so a failure here leaves no job claimed.
    worker_heartbeat(engine, instance_id, "coordinator")
    return True


def main():
    settings = get_settings()
    instance = (
        settings.worker_instance_id or f"coordinator-{os.getpid()}-{uuid.uuid4().hex}"
    )
    telemetry.configure(
        settings.model_copy(
            update={"worker_role": "coordinator", "worker_instance_id": instance}
        )
    )
    engine = get_engine()
    stop = shutdown_event()
    poll = min(5, max(1, settings.job_poll_seconds))
    # The coordinator keeps polling rather than exiting, since the local runtime stops
    # every process when one exits. Backing off no further than the heartbeat interval
    # keeps it from showing as stale and notices the database's return within seconds.
    longest_wait = max(poll, settings.job_heartbeat_seconds)
    failures = 0
    try:
        while not stop.is_set():
            try:
                busy = process_once(engine, instance, shutdown=stop)
                failures = 0
                if busy:
                    continue
                stop.wait(poll)
            except DATABASE_ERRORS as error:
                if not transient(error):
                    raise
                failures += 1
                # Resume polling after a transient failure, backing off while it lasts.
                # The queue owns claim recovery.
                telemetry.exception_event(
                    "coordinator.poll_retry", error, count=failures
                )
                stop.wait(min(longest_wait, poll * 2 ** min(failures - 1, 6)))
    finally:
        try:
            worker_heartbeat(engine, instance, "coordinator", status="stopped")
        except Exception as error:  # noqa: BLE001 - keep the original error; still dispose
            telemetry.exception_event("coordinator.stop_heartbeat_failed", error)
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
