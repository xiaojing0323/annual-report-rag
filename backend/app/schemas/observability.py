"""T14 可观测性相关的 Pydantic 契约。"""

from typing import Literal

from pydantic import BaseModel, Field


class MetricsSnapshotInfo(BaseModel):
    """进程内滑动窗口指标与告警状态。"""

    window_seconds: int = 300
    requests_total: int = 0
    requests_error: int = 0
    error_rate: float = 0.0
    answers_total: int = 0
    answers_downgraded: int = 0
    downgrade_rate: float = 0.0
    retrieval_unavailable_count: int = 0
    stage_events: dict[str, int] = Field(default_factory=dict)
    alerts: list[str] = Field(default_factory=list)
    status: Literal["ok", "alerting"] = "ok"
