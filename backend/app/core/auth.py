"""API-Key 鉴权依赖。

设计要点：
- 单一共享 API-Key，通过 ``X-API-Key`` 请求头携带。
- 当 ``Settings.app_api_key`` 为空时视为未启用鉴权（本地开发与单元测试场景），
  直接放行；生产环境（``APP_ENV=production``）由 ``Settings`` 模型校验强制要求
  配置非空、足够长度的密钥（见 ``config.py``），不存在「生产忘配 Key 而放行」。
- 管理端使用独立 API-Key，未配置时一律拒绝（fail closed）。
- 密钥比较使用恒定时间算法，避免时序侧信道。
"""

import hmac

from fastapi import Request

from app.core.config import get_settings

# 请求头常量：保持与前端约定一致。
API_KEY_HEADER = "X-API-Key"
ADMIN_API_KEY_HEADER = "X-Admin-API-Key"


def _secure_equal(provided: str, expected: str) -> bool:
    """恒定时间比较，避免通过响应时间逐字节推断密钥。"""
    return hmac.compare_digest(provided, expected)


def require_api_key(request: Request) -> None:
    """FastAPI 依赖：校验共享 API-Key。未配置时放行（本地/测试默认行为）。"""

    settings = get_settings()
    expected = settings.app_api_key
    if not expected:
        # 生产环境在 Settings 模型校验阶段已被拒绝启动，此处仍显式兜底。
        if settings.app_env == "production":
            from app.core.errors import AppError

            raise AppError("AUTH_NOT_CONFIGURED", "生产环境未配置 API-Key", 500)
        return

    provided = request.headers.get(API_KEY_HEADER) or ""
    if _secure_equal(provided, expected):
        return

    from app.core.errors import AppError

    raise AppError("UNAUTHORIZED", "缺少或无效的 X-API-Key", 401)


def require_admin_api_key(request: Request) -> None:
    """FastAPI 依赖：管理端使用独立 API-Key，未配置时一律拒绝。

    与 ``require_api_key`` 的差异是 fail closed：管理端点涉及评测与批量
    操作，不能因「忘记配 Key」而退化为公开接口。
    """

    from app.core.errors import AppError

    settings = get_settings()
    expected = settings.admin_api_key
    if not expected:
        raise AppError("ADMIN_KEY_NOT_CONFIGURED", "管理端 API-Key 未配置", 401)

    provided = request.headers.get(ADMIN_API_KEY_HEADER) or ""
    if _secure_equal(provided, expected):
        return
    raise AppError("UNAUTHORIZED", "缺少或无效的 X-Admin-API-Key", 401)
