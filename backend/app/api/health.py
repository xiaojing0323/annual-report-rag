import httpx
from fastapi import APIRouter

from app.core.config import DATA_DIR, get_settings
from app.db.session import check_database
from app.observability.metrics import get_metrics_snapshot
from app.schemas.health import HealthResponse, ReportCorpusInfo, ReportIndexInfo

router = APIRouter(tags=["health"])

RAW_PDF_DIR = DATA_DIR / "annual_reports" / "raw"


def check_report_index() -> ReportIndexInfo:
    """实测年报 collection 名与 chunk 数；Qdrant 不可用时降级为 unavailable。"""
    settings = get_settings()
    base = ReportIndexInfo(
        collection=settings.report_collection,
        vector_dim=settings.embedding_dimension,
    )
    try:
        from app.indexing.qdrant_store import QdrantStore

        store = QdrantStore()
        if not store.client.collection_exists(settings.report_collection):
            return base.model_copy(update={"status": "empty"})
        count = store.count()
        return base.model_copy(
            update={"chunk_count": count, "status": "ok" if count else "empty"}
        )
    except Exception:  # noqa: BLE001 - 健康检查必须返回结构化降级结果
        return base


def check_qdrant() -> str:
    settings = get_settings()
    url = f"{settings.qdrant_url.rstrip('/')}/healthz"
    try:
        response = httpx.get(url, timeout=settings.qdrant_timeout_seconds)
    except httpx.HTTPError as exc:
        return f"error: {exc.__class__.__name__}"
    if response.status_code == 200:
        return "ok"
    return f"error: HTTP {response.status_code}"


def check_report_corpus() -> ReportCorpusInfo:
    """统计年报语料目录的 PDF 数量与体积，反映索引前置数据是否就绪。

    任何读取失败都降级为 unavailable，不影响 /health 本身可用性；
    status 仍只由 database/qdrant 决定，避免既有契约变化。
    """
    try:
        if not RAW_PDF_DIR.exists():
            return ReportCorpusInfo(status="empty")
        pdfs = list(RAW_PDF_DIR.glob("*.pdf"))
        total_mb = round(sum(p.stat().st_size for p in pdfs) / 1024 / 1024, 2)
        status = "ok" if pdfs else "empty"
        return ReportCorpusInfo(
            pdf_count=len(pdfs),
            total_mb=total_mb,
            ready=bool(pdfs),
            status=status,
        )
    except Exception:  # noqa: BLE001 - 健康检查必须返回结构化结果
        return ReportCorpusInfo()


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    checks = {
        "database": check_database(),
        "qdrant": check_qdrant(),
    }
    status = "ok" if all(value == "ok" for value in checks.values()) else "degraded"
    return HealthResponse(
        status=status,
        checks=checks,
        report_corpus=check_report_corpus(),
        report_index=check_report_index(),
        metrics=get_metrics_snapshot(),
    )
