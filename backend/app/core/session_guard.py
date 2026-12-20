"""会话所有权令牌（H2 修复）。

单一共享 API-Key 模型下没有真实用户身份，``session_id`` 是会话边界。
为防止客户端任意指定他人 ``session_id`` 越权访问问答记录，服务端为每个
会话签发 HMAC 令牌：令牌由服务端密钥派生，客户端无法伪造。

- 服务端在返回 ``session_id`` 的响应中通过 ``X-Session-Token`` 头下发令牌；
- 客户端后续携带该头访问会话，服务端校验令牌与 session_id 是否匹配；
- 未配置 ``APP_API_KEY``（本地开发/测试）时校验自动跳过，保持既有行为；
- 生产环境 ``APP_API_KEY`` 由 ``Settings`` 强制配置，校验始终生效。

令牌是纵深防御手段：它不替代用户级认证，但在现有共享 Key 架构下可阻断
「猜到 session_id 即可越权」的场景。
"""

import hashlib
import hmac

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import AppError

SESSION_TOKEN_HEADER = "X-Session-Token"


def issue_session_token(session_id: str) -> str:
    """基于服务端共享密钥为 session_id 签发 HMAC-SHA256 令牌。"""
    secret = get_settings().app_api_key
    return hmac.new(secret.encode("utf-8"), session_id.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_session_token(session_id: str | None, provided: str | None) -> None:
    """校验会话令牌；未启用鉴权（Key 为空）时放行。

    ``session_id`` 为空表示本次请求不访问既有会话（由服务端新生成），无需校验。
    """
    settings = get_settings()
    if not settings.app_api_key or not session_id:
        return
    expected = issue_session_token(session_id)
    if not provided or not hmac.compare_digest(provided, expected):
        raise AppError("INVALID_SESSION_TOKEN", "会话凭证缺失或无效", 403)


def token_from_request(request: Request) -> str | None:
    return request.headers.get(SESSION_TOKEN_HEADER)
