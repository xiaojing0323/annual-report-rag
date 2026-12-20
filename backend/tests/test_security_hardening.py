"""安全加固回归测试：生产环境配置基线、会话令牌校验。"""

from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import AppError
from app.core.session_guard import issue_session_token, verify_session_token


# ---------- H1：生产环境安全基线 ----------


def test_production_requires_secure_config():
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            app_api_key="",
            admin_api_key="",
            cors_origins="http://localhost:5173",
        )


def test_production_rejects_weak_or_shared_keys():
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            app_api_key="short",
            admin_api_key="short",
            cors_origins="http://localhost:5173",
        )
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            app_api_key="same-key-value-1234",
            admin_api_key="same-key-value-1234",
            cors_origins="http://localhost:5173",
        )


def test_production_rejects_wildcard_cors():
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            app_api_key="a-strong-user-key-123",
            admin_api_key="a-strong-admin-key-456",
            cors_origins="*",
        )


def test_test_env_allows_empty_keys():
    cfg = Settings(app_env="test", app_api_key="", admin_api_key="")
    assert cfg.app_api_key == ""


# ---------- H2：会话令牌 ----------


def test_session_token_issue_and_verify():
    with patch("app.core.session_guard.get_settings") as mocked:
        mocked.return_value.app_api_key = "shared-secret-key"
        token = issue_session_token("session-abc")
        verify_session_token("session-abc", token)  # 合法令牌放行
        with pytest.raises(AppError) as exc:
            verify_session_token("session-abc", "forged")
        assert exc.value.code == "INVALID_SESSION_TOKEN"
        with pytest.raises(AppError):
            verify_session_token("session-abc", None)


def test_session_token_skipped_when_no_api_key():
    with patch("app.core.session_guard.get_settings") as mocked:
        mocked.return_value.app_api_key = ""
        verify_session_token("any-session", None)  # 不抛异常
