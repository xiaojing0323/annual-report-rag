import json
from types import SimpleNamespace

import pytest

from app.api import ask as ask_api
from app.generation.client import TokenUsage
from app.observability.report_trace import (
    ReportTrace,
    ReportTraceStore,
    TokenTrace,
    StageTiming,
    compute_cost,
    report_trace_store,
)
from app.retrieval.query_rewrite import rewrite_query


def make_llm(prompt=1200, completion=200):
    return SimpleNamespace(
        model="gpt-4o-mini",
        last_usage=TokenUsage(
            prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
        ),
    )


def make_trace(trace_id: str, total_ms: float = 100.0, prompt: int = 1200, completion: int = 200):
    return ReportTrace(
        trace_id=trace_id,
        query="宁德时代2025固定资产",
        rewritten_queries=["宁德时代2025固定资产"],
        timing=StageTiming(total_ms=total_ms),
        tokens=TokenTrace(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=prompt + completion,
            model="gpt-4o-mini",
        ),
        cost_yuan=compute_cost(prompt, completion, "gpt-4o-mini"),
    )


def test_compute_cost_uses_real_pricing():
    # 1200 prompt(0.00015/1k) + 200 completion(0.0006/1k) = 0.00018 + 0.00012
    cost = compute_cost(1200, 200, "gpt-4o-mini")
    assert cost == pytest.approx(0.0003, abs=1e-6)
    # 未知模型回退定价
    assert compute_cost(1000, 0, "unknown-model") > 0


def test_trace_store_stats_p50_p95():
    store = ReportTraceStore()
    for i in range(20):
        store.put(make_trace(f"t{i:02d}", total_ms=100.0 + i * 10))
    stats = store.stats()
    assert stats["sample_size"] == 20
    # p50 = 第10个(索引9)=190, p95 = 第19个(索引18)=280
    assert stats["p50_latency_ms"] == 190.0
    assert stats["p95_latency_ms"] == 280.0
    assert stats["avg_prompt_tokens"] == 1200.0
    assert stats["total_cost_yuan"] == pytest.approx(0.0003 * 20, abs=1e-5)


def test_trace_store_get_and_reset():
    store = ReportTraceStore()
    store.put(make_trace("abc"))
    assert store.get("abc") is not None
    assert store.get("nope") is None
    store.reset()
    assert store.stats()["sample_size"] == 0


# ---- 端到端：/api/ask 产出完整 trace ----
class FakeRetriever:
    def search(self, query, **kwargs):
        chunk = SimpleNamespace(
            chunk_id="c1", text="应收票据146,400,592千元", score=0.03,
            top1_score=0.82, bm25_rank=1, dense_rank=1, company="宁德时代",
            fiscal_year=2025, doc_type="年报", section="合并资产负债表",
            section_hint="固定资产", unit="千元",
            page_start=111, page_end=113, parent_id="parent-1",
            parent={
                "doc_id": "doc-catl-2025", "company": "宁德时代",
                "section": "合并资产负债表", "unit": "千元",
                "page_start": 111, "page_end": 113,
                "raw_text": "应收票据146,400,592千元",
            },
        )
        return SimpleNamespace(chunks=[chunk])


class FakeLLM:
    model = "gpt-4o-mini"
    last_usage = TokenUsage(prompt_tokens=1200, completion_tokens=200, total_tokens=1400)

    def complete(self, messages):
        return json.dumps(
            {
                "status": "answered",
                "sentences": [
                    {"text": "应收票据为146,400,592千元（宁德时代P111）。", "source_ids": ["S1"]}
                ],
            },
            ensure_ascii=False,
        )


def test_ask_produces_full_trace(client, monkeypatch):
    report_trace_store.reset()
    monkeypatch.setattr(ask_api, "_get_retriever", lambda: FakeRetriever())
    monkeypatch.setattr(ask_api, "_get_llm", lambda: FakeLLM())

    response = client.post(
        "/api/ask",
        json={"question": "宁德时代2025应收票据"},
        headers={"X-Trace-Id": "trace-t14-e2e"},
    )
    assert response.status_code == 200
    trace = report_trace_store.get("trace-t14-e2e")
    assert trace is not None
    # 完整链路字段
    assert trace.query == "宁德时代2025应收票据"
    assert trace.rewritten_queries
    assert trace.retrieval.bm25_hits and trace.retrieval.dense_hits
    assert trace.retrieval.rrf_scores
    assert trace.retrieval.parent_chunks
    assert trace.tokens.prompt_tokens == 1200
    assert trace.tokens.completion_tokens == 200
    assert trace.timing.total_ms > 0
    assert trace.cost_yuan > 0
    assert trace.answer_status == "answered"


def test_feedback_links_by_trace_id(client, monkeypatch):
    from app.api import report_feedback as rf

    report_trace_store.reset()
    rf.feedback_store._items.clear()
    monkeypatch.setattr(ask_api, "_get_retriever", lambda: FakeRetriever())
    monkeypatch.setattr(ask_api, "_get_llm", lambda: FakeLLM())

    client.post(
        "/api/ask",
        json={"question": "宁德时代2025应收票据"},
        headers={"X-Trace-Id": "trace-fb-001"},
    )
    # 反馈通过 trace_id 关联原请求
    response = client.post(
        "/api/report/feedback",
        json={"trace_id": "trace-fb-001", "rating": "up", "error_type": None, "comment": ""},
    )
    assert response.status_code == 200
    assert response.json()["trace_id"] == "trace-fb-001"
    assert rf.feedback_store.get("trace-fb-001").rating == "up"
    # 未知 trace_id 拒绝
    bad = client.post(
        "/api/report/feedback", json={"trace_id": "not-exist", "rating": "down"}
    )
    assert bad.status_code == 404


def test_perf_endpoint(client):
    response = client.get("/api/report/perf")
    assert response.status_code == 200
    assert "p50_latency_ms" in response.json()
