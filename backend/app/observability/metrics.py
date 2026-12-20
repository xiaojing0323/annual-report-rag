"""T14 运行时指标：进程内滑动窗口计数 + 告警判定。

指标来源复用已有的结构化日志事件，不侵入业务返回契约：
- ``request_completed``（status_code >= 500 计入错误率）
- ``answer_generated`` / ``answer_downgraded``（降级率分母）
- ``retrieval_unavailable``（检索不可用，出现 1 次即告警）
- 阶段事件仅计数，用于确认一次请求的链路完整性。

设计约束：
- 只统计本进程内存，不写入数据库；重启后窗口归零，符合告警语义。
- ``/health`` 与 ``/metrics`` 自身不计入请求指标，避免探针污染分母。
- 指标通过 ``/health`` 顶层 ``metrics`` 字段暴露，不修改 ``checks`` 键集合。
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.schemas.observability import MetricsSnapshotInfo

logger = logging.getLogger(__name__)

STAGE_EVENTS = ("answer_downgraded",)
COUNTED_EVENTS = frozenset(
    STAGE_EVENTS
    + (
        "request_completed",
        "answer_generated",
        "retrieval_unavailable",
    )
)
SELF_PROBE_PATHS = frozenset({"/health", "/metrics"})


@dataclass
class _Event:
    at: float
    name: str
    data: dict[str, Any] = field(default_factory=dict)


class MetricsStore:
    """线程安全的滑动窗口计数器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: deque[_Event] = deque()
        self._stage_counts: dict[str, int] = defaultdict(int)
        self._alert_signature: str = ""

    def _window_seconds(self) -> int:
        return get_settings().metrics_window_seconds

    def record(self, name: str, data: dict[str, Any] | None = None) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds()
        with self._lock:
            while self._events and self._events[0].at < cutoff:
                self._events.popleft()
            self._events.append(_Event(at=now, name=name, data=dict(data or {})))
            if name in STAGE_EVENTS:
                self._stage_counts[name] += 1

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._stage_counts.clear()
            self._alert_signature = ""

    def snapshot(self) -> MetricsSnapshotInfo:
        settings = get_settings()
        cutoff = time.monotonic() - self._window_seconds()
        requests_total = 0
        requests_error = 0
        answers_generated = 0
        answers_downgraded = 0
        retrieval_unavailable = 0
        with self._lock:
            events = [event for event in self._events if event.at >= cutoff]
            self._events = deque(events)
            for event in events:
                if event.name == "request_completed":
                    if event.data.get("path") in SELF_PROBE_PATHS:
                        continue
                    requests_total += 1
                    if int(event.data.get("status_code") or 0) >= 500:
                        requests_error += 1
                elif event.name == "answer_generated":
                    answers_generated += 1
                elif event.name == "answer_downgraded":
                    answers_downgraded += 1
                elif event.name == "retrieval_unavailable":
                    retrieval_unavailable += 1
            stage_counts = dict(self._stage_counts)

        error_rate = requests_error / requests_total if requests_total else 0.0
        answers_total = answers_generated + answers_downgraded
        downgrade_rate = answers_downgraded / answers_total if answers_total else 0.0

        alerts: list[str] = []
        if error_rate > settings.alert_error_rate_threshold:
            alerts.append("ERROR_RATE_ABOVE_THRESHOLD")
        if downgrade_rate > settings.alert_downgrade_rate_threshold:
            alerts.append("DOWNGRADE_RATE_ABOVE_THRESHOLD")
        if retrieval_unavailable >= 1:
            alerts.append("RETRIEVAL_UNAVAILABLE")

        signature = ",".join(alerts)
        if signature and signature != self._alert_signature:
            logger.warning(
                "metrics_alert",
                extra={
                    "alerts": alerts,
                    "error_rate": round(error_rate, 4),
                    "downgrade_rate": round(downgrade_rate, 4),
                    "retrieval_unavailable_count": retrieval_unavailable,
                },
            )
        with self._lock:
            self._alert_signature = signature

        return MetricsSnapshotInfo(
            window_seconds=self._window_seconds(),
            requests_total=requests_total,
            requests_error=requests_error,
            error_rate=round(error_rate, 4),
            answers_total=answers_total,
            answers_downgraded=answers_downgraded,
            downgrade_rate=round(downgrade_rate, 4),
            retrieval_unavailable_count=retrieval_unavailable,
            stage_events=stage_counts,
            alerts=alerts,
            status="alerting" if alerts else "ok",
        )


metrics_store = MetricsStore()


class MetricsHandler(logging.Handler):
    """把结构化日志事件转成指标；只识别白名单事件，忽略其它日志。"""

    def emit(self, record: logging.LogRecord) -> None:
        event = record.msg if isinstance(record.msg, str) else record.getMessage()
        if event not in COUNTED_EVENTS:
            return
        data = {
            key: value
            for key, value in record.__dict__.items()
            if key not in logging.LogRecord("", 0, "", 0, "", (), None).__dict__
            and not key.startswith("_")
        }
        try:
            metrics_store.record(event, data)
        except Exception:  # noqa: BLE001 - 指标采集不得影响业务日志
            pass


metrics_handler = MetricsHandler()


def get_metrics_snapshot() -> MetricsSnapshotInfo:
    """供 /health 与运维脚本调用的快照入口。"""
    return metrics_store.snapshot()
