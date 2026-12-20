import logging
import re
import time

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.trace import new_trace_id, set_trace_id

logger = logging.getLogger("app.request")

# 只接受长度受限、纯安全字符的 trace_id，拒绝超长/特殊字符污染日志与审计链。
# 兼容既有客户端传入的自定义关联 ID（如 t15-trace-001）。
TRACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class TraceMiddleware(BaseHTTPMiddleware):
    """为每个请求生成或复用合法 trace_id，并记录请求耗时。"""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        inbound = (request.headers.get("X-Trace-Id") or "").strip()
        trace_id = inbound if TRACE_ID_RE.fullmatch(inbound) else new_trace_id()
        set_trace_id(trace_id)

        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)

        response.headers["X-Trace-Id"] = trace_id
        logger.info(
            "request_completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response
