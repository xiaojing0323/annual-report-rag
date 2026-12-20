"""年报问答可观测性：完整链路 trace + 延迟/成本实测（T14）。

记录一次 /api/ask 的：原始 query、改写 queries、BM25/Dense 命中、RRF 分数、
Rerank 分数、父块、LLM token、各阶段耗时；按 trace_id 存储，供反馈打标关联。
"""

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

# 模型单价（元 / 1K token），按真实模型名可覆盖；默认值来自常见 OpenAI 兼容定价。
DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "gpt-4o-mini": {"prompt": 0.00015, "completion": 0.0006},
    "deepseek-flash": {"prompt": 0.0001, "completion": 0.0003},
    "qwen3.8-flash": {"prompt": 0.0001, "completion": 0.0003},
}
FALLBACK_PRICING = {"prompt": 0.00015, "completion": 0.0006}


class StageTiming(BaseModel):
    """各阶段耗时（毫秒）。"""

    total_ms: float = 0.0
    rewrite_ms: float = 0.0
    retrieval_ms: float = 0.0
    generation_ms: float = 0.0


class RetrievalTrace(BaseModel):
    """检索链路明细。"""

    bm25_hits: list[dict[str, Any]] = Field(default_factory=list)
    dense_hits: list[dict[str, Any]] = Field(default_factory=list)
    rrf_scores: dict[str, float] = Field(default_factory=dict)
    rerank_scores: dict[str, float] = Field(default_factory=dict)
    rerank_enabled: bool = False
    parent_chunks: list[dict[str, Any]] = Field(default_factory=list)
    top_n: int = 0


class TokenTrace(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model: str = ""


class ReportTrace(BaseModel):
    """一次问答的完整可回溯记录。"""

    trace_id: str
    query: str
    rewritten_queries: list[str] = Field(default_factory=list)
    company: str | None = None
    fiscal_year: int | None = None
    retrieval: RetrievalTrace = Field(default_factory=RetrievalTrace)
    tokens: TokenTrace = Field(default_factory=TokenTrace)
    timing: StageTiming = Field(default_factory=StageTiming)
    answer_status: str = ""
    confidence: float = 0.0
    cost_yuan: float = 0.0
    created_at: str = ""


def compute_cost(
    prompt_tokens: int,
    completion_tokens: int,
    model: str,
    pricing: dict[str, dict[str, float]] | None = None,
) -> float:
    """按真实 token 与单价算成本（元），保留 6 位小数。"""
    table = pricing or DEFAULT_PRICING
    price = table.get(model, FALLBACK_PRICING)
    cost = (prompt_tokens / 1000.0) * price["prompt"] + (
        completion_tokens / 1000.0
    ) * price["completion"]
    return round(cost, 6)


class ReportTraceStore:
    """进程内按 trace_id 存储年报 trace，供反馈关联与统计。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._traces: dict[str, ReportTrace] = {}

    def put(self, trace: ReportTrace) -> None:
        with self._lock:
            self._traces[trace.trace_id] = trace

    def get(self, trace_id: str) -> ReportTrace | None:
        with self._lock:
            return self._traces.get(trace_id)

    def all(self) -> list[ReportTrace]:
        with self._lock:
            return list(self._traces.values())

    def reset(self) -> None:
        with self._lock:
            self._traces.clear()

    def stats(self) -> dict[str, Any]:
        """从真实 trace 算 p50/p95 延迟、平均 token、总成本与样本量。"""
        traces = self.all()
        n = len(traces)
        if n == 0:
            return {
                "sample_size": 0,
                "p50_latency_ms": 0.0,
                "p95_latency_ms": 0.0,
                "avg_prompt_tokens": 0.0,
                "avg_completion_tokens": 0.0,
                "avg_cost_yuan": 0.0,
                "total_cost_yuan": 0.0,
            }
        latencies = sorted(trace.timing.total_ms for trace in traces)
        prompt_tokens = [trace.tokens.prompt_tokens for trace in traces]
        completion_tokens = [trace.tokens.completion_tokens for trace in traces]
        costs = [trace.cost_yuan for trace in traces]

        def percentile(values: list[float], p: float) -> float:
            ordered = sorted(values)
            index = max(0, math.ceil(p * len(ordered)) - 1)
            return round(ordered[index], 2)

        return {
            "sample_size": n,
            "p50_latency_ms": percentile(latencies, 0.50),
            "p95_latency_ms": percentile(latencies, 0.95),
            "avg_prompt_tokens": round(sum(prompt_tokens) / n, 2),
            "avg_completion_tokens": round(sum(completion_tokens) / n, 2),
            "avg_cost_yuan": round(sum(costs) / n, 6),
            "total_cost_yuan": round(sum(costs), 6),
        }


report_trace_store = ReportTraceStore()


def build_trace(
    *,
    trace_id: str,
    query: str,
    rewritten_queries: list[str],
    company: str | None,
    fiscal_year: int | None,
    search_result: Any,
    plan: Any,
    generation: Any,
    llm: Any,
    timing: dict[str, float],
    rerank_enabled: bool = False,
    rerank_scores: dict[str, float] | None = None,
) -> ReportTrace:
    """从检索 + 生成结果构造完整 trace（各层数据原样记录，不加工）。"""
    chunks = list(getattr(search_result, "chunks", []))
    bm25_hits = [
        {
            "chunk_id": chunk.chunk_id,
            "rank": getattr(chunk, "bm25_rank", None),
        }
        for chunk in chunks
        if getattr(chunk, "bm25_rank", None) is not None
    ]
    dense_hits = [
        {
            "chunk_id": chunk.chunk_id,
            "rank": getattr(chunk, "dense_rank", None),
            "score": getattr(chunk, "top1_score", 0.0),
        }
        for chunk in chunks
        if getattr(chunk, "dense_rank", None) is not None
    ]
    rrf_scores = {
        chunk.chunk_id: float(getattr(chunk, "score", 0.0)) for chunk in chunks
    }
    parent_chunks = [
        {
            "parent_id": getattr(chunk, "parent_id", ""),
            "page_start": getattr(chunk, "page_start", 0),
            "page_end": getattr(chunk, "page_end", 0),
            "unit": (getattr(chunk, "parent", {}) or {}).get("unit", ""),
        }
        for chunk in chunks
    ]

    usage = getattr(llm, "last_usage", None)
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
    model = getattr(generation, "llm_model", "") or getattr(llm, "model", "")
    cost = compute_cost(prompt_tokens, completion_tokens, model)

    return ReportTrace(
        trace_id=trace_id,
        query=query,
        rewritten_queries=list(getattr(plan, "queries", []) or []),
        company=getattr(plan, "company", None),
        fiscal_year=getattr(plan, "fiscal_year", None),
        retrieval=RetrievalTrace(
            bm25_hits=bm25_hits,
            dense_hits=dense_hits,
            rrf_scores=rrf_scores,
            rerank_scores=rerank_scores or {},
            rerank_enabled=rerank_enabled,
            parent_chunks=parent_chunks,
            top_n=len(chunks),
        ),
        tokens=TokenTrace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            model=model,
        ),
        timing=StageTiming(**timing),
        answer_status=str(getattr(generation, "status", "")),
        confidence=float(getattr(generation, "confidence", 0.0)),
        cost_yuan=cost,
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
    )
