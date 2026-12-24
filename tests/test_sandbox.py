"""Public sandbox mode: allowed hosts, demo reset, banner config and rate limiting."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from api.main import create_app
from api.ratelimit import SlidingWindowLimiter
from mcp_server.models import Customer, Refund
from settings import Settings

REFUND = {"task": "Refund 45 EUR on invoice INV-2003 for customer CUS-1003"}


@pytest.fixture
def public_settings(settings):
    return Settings(
        _env_file=None,
        database_url=settings.database_url,
        export_dir=settings.export_dir,
        public_demo_mode=True,
    )


# Allowed hosts


def test_default_hosts_reject_unknown_host(client):
    assert client.get("/healthz", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/healthz", headers={"Host": "localhost"}).status_code == 200


def test_allowed_hosts_from_comma_separated_env(monkeypatch, settings):
    monkeypatch.setenv("ALLOWED_HOSTS", "demo.example.com, other.example.com")
    loaded = Settings(_env_file=None, database_url=settings.database_url)
    assert loaded.allowed_hosts == ["demo.example.com", "other.example.com"]
    served = settings.model_copy(update={"allowed_hosts": loaded.allowed_hosts})
    with TestClient(create_app(served)) as c:
        assert c.get("/healthz", headers={"Host": "demo.example.com"}).status_code == 200
        assert c.get("/healthz", headers={"Host": "localhost"}).status_code == 400


def test_public_demo_mode_accepts_public_host_by_default(monkeypatch, settings, public_settings):
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "true")
    loaded = Settings(_env_file=None, database_url=settings.database_url)
    assert loaded.public_demo_mode is True
    assert loaded.allowed_hosts == ["*"]
    served = public_settings.model_copy(update={"allowed_hosts": loaded.allowed_hosts})
    with TestClient(create_app(served)) as c:
        assert c.get("/", headers={"Host": "guarded-mcp-server.onrender.com"}).status_code == 200


def test_public_demo_with_explicit_hosts_keeps_health_check_host(monkeypatch, settings):
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "true")
    monkeypatch.setenv("ALLOWED_HOSTS", "demo.example.com")
    loaded = Settings(_env_file=None, database_url=settings.database_url)
    assert loaded.allowed_hosts == ["demo.example.com", "localhost", "127.0.0.1"]


# Demo reset


def test_reset_is_disabled_outside_demo_mode(client):
    assert client.get("/api/config").json() == {
        "public_demo_mode": False,
        "demo_reset_enabled": False,
        "planner_mode": "rule",
    }
    assert client.post("/api/demo/reset").status_code == 404


def test_reset_restores_clean_seed_data(public_settings):
    with TestClient(create_app(public_settings)) as client:
        config = client.get("/api/config").json()
        assert config["public_demo_mode"] is True and config["demo_reset_enabled"] is True

        client.post("/api/agent/run", json=REFUND)
        approval_id = client.get("/api/approvals").json()[0]["id"]
        token = client.post(
            f"/api/approvals/{approval_id}/approve", headers={"X-Reviewer": "Demo Reviewer"}
        ).json()["token"]
        client.post(f"/api/approvals/{approval_id}/execute", json={"token": token})
        client.post("/api/agent/run", json={"task": "Suspend the account of customer CUS-1002"})
        client.post("/api/agent/run", json={"task": "Export a ticket summary report"})
        assert client.get("/api/audit").json()
        with Session(client.app.state.engine) as session:
            assert session.exec(select(Refund)).all()

        done = client.post("/api/demo/reset")
        assert done.status_code == 200
        assert done.json()["status"] == "reset"

        assert client.get("/api/approvals").json() == []
        assert client.get("/api/audit").json() == []
        with Session(client.app.state.engine) as session:
            assert session.exec(select(Refund)).all() == []
            customers = session.exec(select(Customer)).all()
            assert len(customers) == 5
            assert {customer.status for customer in customers} == {"active"}
        assert not list(public_settings.export_dir.glob("*.csv"))

        # The clean database still accepts new work.
        run = client.post("/api/agent/run", json=REFUND).json()
        assert run["status"] == "awaiting_approval"


def test_reset_can_be_enabled_explicitly(settings):
    enabled = settings.model_copy(update={"demo_reset_enabled": True})
    with TestClient(create_app(enabled)) as client:
        assert client.post("/api/demo/reset").status_code == 200


# Rate limiting


def test_rate_limiting_is_off_by_default(client):
    assert all(client.get("/api/tools").status_code == 200 for _ in range(150))


def test_rate_limit_returns_429_when_exceeded(settings):
    limited = settings.model_copy(update={"rate_limit_per_minute": 5})
    with TestClient(create_app(limited)) as client:
        statuses = [client.get("/api/tools").status_code for _ in range(6)]
        assert statuses == [200] * 5 + [429]
        blocked = client.get("/api/tools")
        assert blocked.json()["detail"].startswith("Too many requests")
        assert int(blocked.headers["retry-after"]) >= 1
        assert "default-src 'self'" in blocked.headers["content-security-policy"]
        # Health checks are never rate limited.
        assert all(client.get("/healthz").status_code == 200 for _ in range(10))


def test_public_demo_mode_enables_default_limit(public_settings):
    assert public_settings.effective_rate_limit == 120
    with TestClient(create_app(public_settings)) as client:
        statuses = [client.get("/api/tools").status_code for _ in range(121)]
        assert statuses[:120] == [200] * 120
        assert statuses[120] == 429


def test_sliding_window_recovers_after_window():
    limiter = SlidingWindowLimiter(limit=2, window_seconds=60)
    assert limiter.check("a", 0.0)[0]
    assert limiter.check("a", 1.0)[0]
    allowed, retry_after = limiter.check("a", 2.0)
    assert not allowed and retry_after == 58
    assert limiter.check("b", 2.0)[0]  # another IP has its own window
    assert limiter.check("a", 60.5)[0]
