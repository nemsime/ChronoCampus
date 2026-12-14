from itertools import chain, repeat
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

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
