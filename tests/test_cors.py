ALLOWED = "http://localhost:3000"
PATH = "/api/approvals/1/approve"


def preflight(client, origin: str):
    return client.options(
        PATH,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-reviewer",
        },
    )


def test_configured_origin_is_allowed(client):
    response = preflight(client, ALLOWED)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED


def test_other_origins_are_refused(client):
    response = preflight(client, "https://attacker.example")
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_response_to_other_origin_is_not_readable(client):
    response = client.get("/api/audit", headers={"Origin": "https://attacker.example"})
    assert "access-control-allow-origin" not in response.headers


def test_simple_cross_site_post_is_not_accepted(client):
    # Browsers send text/plain without a preflight, so it must not be parsed as JSON.
    response = client.post(
        "/api/agent/run",
        content='{"task": "Find open tickets"}',
        headers={"Content-Type": "text/plain", "Origin": "https://attacker.example"},
    )
    assert response.status_code == 422


def test_unexpected_host_is_refused(client):
    assert client.get("/healthz", headers={"Host": "attacker.example"}).status_code == 400
