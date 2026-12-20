def test_health_returns_database_and_qdrant(client):
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert set(body["checks"]) == {"database", "qdrant"}
    assert body["checks"]["database"] == "ok"

    expected = "ok" if all(value == "ok" for value in body["checks"].values()) else "degraded"
    assert body["status"] == expected
    assert response.headers.get("X-Trace-Id")
