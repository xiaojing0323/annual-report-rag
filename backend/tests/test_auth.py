"""验证共享 API-Key 鉴权的行为。

覆盖：
1. 未配置 APP_API_KEY 时全部接口放行（本地/测试默认行为）。
2. 配置了 APP_API_KEY 时，缺/错 header 返回 401，正确 header 放行。
"""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


@pytest.fixture()
def client() -> TestClient:
    with TestClient(app) as c:
        yield c


def test_open_when_api_key_not_configured(client):
    """默认 settings.app_api_key 为空时，旧行为不变。"""
    assert get_settings().app_api_key == ""
    resp = client.get("/health")
    assert resp.status_code == 200


def test_protected_requires_header_when_configured(client):
    with patch.object(get_settings(), "app_api_key", "test-secret-key"):
        # 缺 header
        resp = client.get("/api/report/perf")
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "UNAUTHORIZED"

        # 错 header
        resp = client.get("/api/report/perf", headers={"X-API-Key": "wrong"})
        assert resp.status_code == 401

        # 对 header：轻量端点正常放行。
        resp = client.get("/api/report/perf", headers={"X-API-Key": "test-secret-key"})
        assert resp.status_code == 200


def test_report_feedback_protected_when_configured(client):
    with patch.object(get_settings(), "app_api_key", "test-secret-key"):
        resp = client.post("/api/report/feedback", json={"trace_id": "x", "rating": "up"})
        assert resp.status_code == 401

        resp = client.post(
            "/api/report/feedback",
            json={"trace_id": "x", "rating": "up"},
            headers={"X-API-Key": "test-secret-key"},
        )
        assert resp.status_code != 401
