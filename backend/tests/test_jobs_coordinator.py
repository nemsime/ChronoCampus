from itertools import chain, repeat
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.config import Settings
from app.jobs import coordinator


@pytest.mark.parametrize("state", ["HYT00", "HYT01", "28000"])
def test_coordinator_retries_only_timed_out_polls(monkeypatch, state):
    settings = Settings(_env_file=None, job_poll_seconds=2, worker_instance_id="test")
    engine, stop = Mock(), Mock()
    stop.is_set.side_effect = [False, False, True]
    failure = OperationalError(None, None, Exception(state))
    heartbeat = Mock(side_effect=chain([failure], repeat(None)))
    claim, execute = Mock(), Mock()
    monkeypatch.setattr(coordinator, "get_settings", lambda: settings)
    monkeypatch.setattr(coordinator, "get_engine", lambda: engine)
    monkeypatch.setattr(coordinator, "shutdown_event", lambda: stop)
    monkeypatch.setattr(coordinator, "recover_expired", Mock())
    monkeypatch.setattr(coordinator, "worker_heartbeat", heartbeat)
    monkeypatch.setattr(coordinator, "claim_job", claim)
    monkeypatch.setattr(coordinator, "execute_claim", execute)
    monkeypatch.setattr(coordinator.telemetry, "configure", Mock())
    monkeypatch.setattr(coordinator.telemetry, "exception_event", Mock())

    if state == "28000":
        with pytest.raises(OperationalError):
            coordinator.main()
        stop.wait.assert_not_called()
        claim.assert_not_called()
    else:
        coordinator.main()
        stop.wait.assert_called_once_with(2)
        claim.assert_called_once_with(engine, "generation", "test")
        execute.assert_called_once_with(engine, claim.return_value, shutdown=stop)
    engine.dispose.assert_called_once()


def run_coordinator(monkeypatch, *, stops, heartbeat=None, claim=None):
    settings = Settings(_env_file=None, job_poll_seconds=2, worker_instance_id="test")
    engine, stop = Mock(), Mock()
    stop.is_set.side_effect = stops
    heartbeat = heartbeat or Mock()
    claim = claim or Mock()
    execute, events = Mock(), Mock()
    monkeypatch.setattr(coordinator, "get_settings", lambda: settings)
    monkeypatch.setattr(coordinator, "get_engine", lambda: engine)
    monkeypatch.setattr(coordinator, "shutdown_event", lambda: stop)
    monkeypatch.setattr(coordinator, "recover_expired", Mock())
    monkeypatch.setattr(coordinator, "worker_heartbeat", heartbeat)
    monkeypatch.setattr(coordinator, "claim_job", claim)
    monkeypatch.setattr(coordinator, "execute_claim", execute)
    monkeypatch.setattr(coordinator.telemetry, "configure", Mock())
    monkeypatch.setattr(coordinator.telemetry, "exception_event", events)
    return engine, stop, execute, events


def timeout(state="HYT00"):
    return OperationalError(None, None, Exception(state))


@pytest.mark.parametrize("state", ["HYT00", "08S01"])
def test_coordinator_retries_a_failed_claim(monkeypatch, state):
    claim = Mock(side_effect=chain([timeout(state)], repeat(None)))
    engine, stop, execute, _ = run_coordinator(
        monkeypatch, stops=[False, False, True], claim=claim
    )
    coordinator.main()
    assert claim.call_count == 2
    execute.assert_not_called()
    assert stop.wait.call_args_list == [((2,),), ((2,),)]
    engine.dispose.assert_called_once()


def test_coordinator_records_the_job_left_claimed_by_a_timeout(monkeypatch):
    # recover, poll heartbeat, then the post-claim "running" heartbeat times out.
    heartbeat = Mock(side_effect=chain([None, timeout()], repeat(None)))
    claim = Mock(side_effect=chain([Mock(job_id=7)], repeat(None)))
    _, stop, execute, events = run_coordinator(
        monkeypatch, stops=[False, True], heartbeat=heartbeat, claim=claim
    )
    coordinator.main()
    execute.assert_not_called()
    names = [call.args[0] for call in events.call_args_list]
    assert names == ["coordinator.claim_interrupted", "coordinator.poll_retry"]
    assert events.call_args_list[0].kwargs == {"job_id": 7}
    stop.wait.assert_called_once_with(2)


def test_coordinator_backs_off_through_a_lasting_outage(monkeypatch):
    # Twelve failures, one empty poll, then one more failure before stopping.
    outcomes = [timeout()] * 12 + [None, timeout()]
    claim = Mock(side_effect=outcomes)
    engine, stop, _, events = run_coordinator(
        monkeypatch, stops=[False] * 14 + [True], claim=claim
    )
    coordinator.main()
    waits = [call.args[0] for call in stop.wait.call_args_list]
    # The backoff stops at the heartbeat interval (10 s) so the coordinator never shows
    # as stale; the empty poll waits the normal interval and resets the backoff.
    assert waits == [2, 4, 8] + [10] * 9 + [2, 2]
    assert [call.kwargs["count"] for call in events.call_args_list] == [
        *range(1, 13),
        1,
    ]
    engine.dispose.assert_called_once()


def test_coordinator_retries_a_pool_timeout(monkeypatch):
    claim = Mock(side_effect=chain([PoolTimeoutError()], repeat(None)))
    _, stop, _, events = run_coordinator(
        monkeypatch, stops=[False, False, True], claim=claim
    )
    coordinator.main()
    assert claim.call_count == 2
    assert events.call_args.args[0] == "coordinator.poll_retry"
    assert stop.wait.call_args_list == [((2,),), ((2,),)]


def test_coordinator_retries_a_deadlock(monkeypatch):
    # pyodbc has no class for 40001, so SQLAlchemy raises a plain DBAPIError.
    deadlock = DBAPIError(None, None, Exception("40001"))
    claim = Mock(side_effect=chain([deadlock], repeat(None)))
    _, stop, _, events = run_coordinator(
        monkeypatch, stops=[False, False, True], claim=claim
    )
    coordinator.main()
    assert claim.call_count == 2
    assert events.call_args.args[0] == "coordinator.poll_retry"


def test_coordinator_does_not_report_a_finished_job_as_claimed(monkeypatch):
    # recover, poll and running heartbeats succeed; the idle one after the job fails.
    heartbeat = Mock(side_effect=chain([None, None, timeout()], repeat(None)))
    claim = Mock(side_effect=chain([Mock(job_id=7)], repeat(None)))
    _, _, execute, events = run_coordinator(
        monkeypatch, stops=[False, True], heartbeat=heartbeat, claim=claim
    )
    coordinator.main()
    execute.assert_called_once()
    assert [call.args[0] for call in events.call_args_list] == [
        "coordinator.poll_retry"
    ]


def test_coordinator_keeps_the_original_error_when_stopping_fails(monkeypatch):
    login = timeout("28000")
    heartbeat = Mock(side_effect=login)
    engine, _, _, events = run_coordinator(
        monkeypatch, stops=[False], heartbeat=heartbeat
    )
    with pytest.raises(OperationalError) as raised:
        coordinator.main()
    assert raised.value is login
    events.assert_called_once()
    assert events.call_args.args[0] == "coordinator.stop_heartbeat_failed"
    engine.dispose.assert_called_once()
