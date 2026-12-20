def test_unknown_route_returns_unified_error(client):
    response = client.get("/api/v1/not-exists")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert error["trace_id"] == response.headers["X-Trace-Id"]


def test_trace_id_is_propagated(client):
    response = client.get("/health", headers={"X-Trace-Id": "fixed-trace-123"})

    assert response.headers["X-Trace-Id"] == "fixed-trace-123"
