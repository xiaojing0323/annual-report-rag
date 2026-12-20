import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

from app.core.trace import get_trace_id

_RESERVED_KEYS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}

# 画像中的营收、员工数、证件号等只打印字段名与决策，不打印原文。
_SENSITIVE_KEY_TOKENS = (
    "revenue",
    "employee",
    "id_card",
    "idcard",
    "id_number",
    "national_id",
    "id_no",
    "phone",
    "mobile",
    "salary",
    "income",
    "amount",
    "annual_revenue",
    "身份证",
    "营收",
    "员工",
    "手机",
    "电话",
    "薪资",
    "金额",
)
_REDACTED = "[REDACTED]"
_ID_PATTERN = re.compile(r"\b\d{17}[\dXx]\b")
_PHONE_PATTERN = re.compile(r"\b1[3-9]\d{9}\b")
_AMOUNT_PATTERN = re.compile(
    r"¥\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:万元|万|元|RMB|¥)"
)


def redact_text(value: str) -> str:
    """对自由文本做兜底脱敏：身份证号、手机号、带单位金额。"""
    value = _ID_PATTERN.sub("[REDACTED_ID]", value)
    value = _PHONE_PATTERN.sub("[REDACTED_PHONE]", value)
    value = _AMOUNT_PATTERN.sub("[REDACTED_AMOUNT]", value)
    return value


def sanitize_log_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """日志载荷脱敏：敏感字段名只保留键名、值打码；自由文本正则兜底。"""
    sanitized: dict[str, Any] = {}
    for key, value in payload.items():
        if any(token in key.lower() for token in _SENSITIVE_KEY_TOKENS):
            sanitized[key] = _REDACTED
        elif isinstance(value, dict):
            sanitized[key] = sanitize_log_payload(value)
        elif isinstance(value, (list, tuple)):
            sanitized[key] = [
                sanitize_log_payload(item)
                if isinstance(item, dict)
                else redact_text(item)
                if isinstance(item, str)
                else item
                for item in value
            ]
        elif isinstance(value, str):
            sanitized[key] = redact_text(value)
        else:
            sanitized[key] = value
    return sanitized


class JsonFormatter(logging.Formatter):
    """将日志输出为单行 JSON，便于按 trace_id 检索。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": get_trace_id(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED_KEYS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(sanitize_log_payload(payload), ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    # 延迟导入避免 core.logging 与 observability.metrics 的循环引用。
    from app.observability.metrics import metrics_handler

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    if metrics_handler not in root.handlers:
        root.addHandler(metrics_handler)
    root.setLevel(level.upper())
