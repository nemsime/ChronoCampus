from fastapi.testclient import TestClient

from app.main import app


def test_health_without_database():
    with TestClient(app) as client:
        assert client.get('/api/health').json() == {'status': 'ok'}


def test_health_starts_when_database_is_not_configured(monkeypatch):
    from fastapi import HTTPException

    def unavailable():
        raise HTTPException(503, "database_not_configured")

    monkeypatch.setattr("app.main.get_engine", unavailable)
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}


def test_unauthenticated_raw_groups_route_is_gone():
    with TestClient(app) as client:
        assert client.get("/api/groups").status_code == 404
