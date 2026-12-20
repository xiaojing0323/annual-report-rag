import logging
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.ask import router as ask_router
from app.api.eval import router as eval_router
from app.api.facts import router as facts_router
from app.api.health import router as health_router
from app.api.report_feedback import router as report_feedback_router
from app.api.search import router as search_router
from app.core.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import TraceMiddleware
from app.db.session import init_db

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)

# 离线模式兜底：真正的入口设置在 app/__init__.py 与 tests/conftest.py，
# 因为 huggingface_hub.constants 在首次 import 时就会缓存该开关。
os.environ.setdefault("HF_HUB_OFFLINE", "1")


def _warmup_embedder() -> None:
    """在后台线程预热 BGE-M3，将首次请求的冷启动延迟移到启动阶段。"""
    try:
        import time

        from app.embedding.service import get_embedder

        started = time.perf_counter()
        embedder = get_embedder()
        embedder.encode(["预热"])
        logger.info(
            "embedder_warmed",
            extra={
                "model": embedder.model_name,
                "warmup_ms": round((time.perf_counter() - started) * 1000),
            },
        )
    except Exception as exc:
        # 预热失败不阻断服务启动：health 接口仍可返回降级状态
        logger.warning(
            "embedder_warmup_failed",
            extra={"error": f"{exc.__class__.__name__}: {exc}"},
        )


def _dsn_host(dsn: str) -> str:
    """从数据库 DSN 中只提取 host，避免把账号密码写入日志。

    例：``postgresql://user:pass@db.internal:5432/app`` -> ``postgresql://db.internal:5432``；
    无法解析时回退为协议名，绝不返回原始 DSN。
    """
    if not dsn:
        return ""
    scheme, _, rest = dsn.partition("://")
    if not rest:
        return scheme
    # netloc = "user:pass@host:port"，路径 = "/db"。
    netloc, _, _path = rest.partition("/")
    _, _, host = netloc.rpartition("@")  # 去掉 user:pass@ 部分
    return f"{scheme}://{host}" if host else scheme


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "app_started",
        extra={
            "app_env": settings.app_env,
            "database_host": _dsn_host(settings.database_url),
            "qdrant_url": settings.qdrant_url,
        },
    )
    # 幂等建表：确保新增的年报事实表在已有库上也存在。
    init_db()

    # 后台线程预热 Embedding 模型，不阻塞 FastAPI 启动
    if settings.app_env != "test":
        threading.Thread(
            target=_warmup_embedder,
            name="embedder-warmup",
            daemon=True,
        ).start()
    yield
    logger.info("app_stopped")


app = FastAPI(
    title="A股年报 RAG 知识库问答系统",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(TraceMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)
# T07 /api/search；T10 /api/ask；T12 /api/eval/run；T14 /api/report/*；T15 /api/facts。
app.include_router(health_router)
app.include_router(search_router)
app.include_router(ask_router)
app.include_router(eval_router)
app.include_router(report_feedback_router)
app.include_router(facts_router)
