from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.observability import MetricsSnapshotInfo


class ReportCorpusInfo(BaseModel):
    """年报语料健康信息：统计 raw/ 下的 PDF 数量与体积。"""

    pdf_count: int = 0
    total_mb: float = 0.0
    ready: bool = False
    status: Literal["ok", "empty", "unavailable"] = "unavailable"


class ReportIndexInfo(BaseModel):
    """年报向量索引健康信息：collection 名与实测 chunk 数。"""

    collection: str = ""
    chunk_count: int = 0
    vector_dim: int = 0
    status: Literal["ok", "empty", "unavailable"] = "unavailable"


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, str]
    # 独立字段而非塞进 checks：保持既有 checks 键集合稳定（database/qdrant）。
    report_corpus: ReportCorpusInfo = Field(default_factory=ReportCorpusInfo)
    report_index: ReportIndexInfo = Field(default_factory=ReportIndexInfo)
    metrics: MetricsSnapshotInfo = Field(default_factory=MetricsSnapshotInfo)
