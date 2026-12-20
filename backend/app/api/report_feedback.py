"""/api/report/* 年报侧反馈与可观测性端点（T14）。

反馈通过 trace_id 关联原 /api/ask 请求。
"""

import threading
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import require_api_key
from app.observability.report_trace import report_trace_store

router = APIRouter(
    prefix="/api/report", tags=["report-observability"], dependencies=[Depends(require_api_key)]
)

Rating = Literal["up", "down"]


class ReportFeedbackRequest(BaseModel):
    trace_id: str = Field(min_length=1, max_length=64)
    rating: Rating
    error_type: str | None = Field(default=None, max_length=40)
    comment: str | None = Field(default=None, max_length=1000)


class _FeedbackStore:
    """进程内反馈存储，按 trace_id 关联。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, ReportFeedbackRequest] = {}

    def put(self, item: ReportFeedbackRequest) -> None:
        with self._lock:
            self._items[item.trace_id] = item

    def get(self, trace_id: str) -> ReportFeedbackRequest | None:
        with self._lock:
            return self._items.get(trace_id)

    def count(self) -> int:
        with self._lock:
            return len(self._items)


feedback_store = _FeedbackStore()


@router.post("/feedback")
def submit_report_feedback(request: ReportFeedbackRequest) -> dict:
    if report_trace_store.get(request.trace_id) is None:
        raise HTTPException(status_code=404, detail="trace_id 未找到，无法关联原请求")
    feedback_store.put(request)
    return {"status": "ok", "trace_id": request.trace_id, "rating": request.rating}


@router.get("/trace/{trace_id}")
def get_report_trace(trace_id: str) -> dict:
    trace = report_trace_store.get(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="trace 未找到")
    return trace.model_dump()


@router.get("/perf")
def get_perf_stats() -> dict:
    stats = report_trace_store.stats()
    stats["feedback_count"] = feedback_store.count()
    return stats
