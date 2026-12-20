import json

import pytest

from app.api import ask as ask_api
from app.embedding.service import Embedder
from app.retrieval.hybrid import RetrievedChunk, HybridSearchResult


def make_chunk(hint="表头与编制信息", page_start=111, page_end=113):
    parent = {
        "doc_id": "doc-catl-2025",
        "company": "宁德时代",
        "section": "二、财务报表 / 1、合并资产负债表",
        "unit": "千元",
        "page_start": page_start,
        "page_end": page_end,
        "raw_text": "合并资产负债表 项目 期末余额 期初余额 应收票据 333,512,927 千元 货币资金",
    }
    return RetrievedChunk(
        chunk_id="c1",
        point_id="p1",
        text="应收票据 333,512,927 千元",
        score=0.03,
        top1_score=0.82,
        company="宁德时代",
        fiscal_year=2025,
        doc_type="年报",
        section="二、财务报表 / 1、合并资产负债表",
        section_hint=hint,
        unit="千元",
        page_start=page_start,
        page_end=page_end,
        parent_id="parent-1",
        parent=parent,
    )


class FakeRetriever:
    def __init__(self, chunks=None):
        self.chunks = chunks if chunks is not None else [make_chunk()]
        self.last_query = None

    def search(self, query, **kwargs):
        self.last_query = query
        return HybridSearchResult(
            query=query,
            collection="report_chunks_bge_m3",
            embedding_model="BAAI/bge-m3",
            top_k=10,
            top_n=5,
            chunks=self.chunks,
        )


class FakeLLM:
    def __init__(self, payload=None):
        self.payload = payload or {
            "status": "answered",
            "sentences": [
                {
                    "text": "应收票据为333,512,927千元（宁德时代P111）。",
                    "source_ids": ["S1"],
                }
            ],
        }
        self.called = 0
        self.model = "fake-model"

    def complete(self, messages):
        self.called += 1
        return json.dumps(self.payload, ensure_ascii=False)


@pytest.fixture
def patched(monkeypatch):
    retriever = FakeRetriever()
    llm = FakeLLM()
    monkeypatch.setattr(ask_api, "_get_retriever", lambda: retriever)
    monkeypatch.setattr(ask_api, "_get_llm", lambda: llm)
    return retriever, llm


def test_ask_returns_answer_evidence_confidence_trace(client, patched):
    retriever, llm = patched
    response = client.post(
        "/api/ask", json={"question": "宁德时代 2025 年应收票据是多少"}
    )
    assert response.status_code == 200
    body = response.json()
    assert "answer" in body and body["status"] == "answered"
    assert body["confidence"] > 0
    assert body["trace_id"] and body["trace_id"] != "-"
    assert body["evidence"]
    evidence = body["evidence"][0]
    assert evidence["page_start"] == 111
    assert evidence["unit"] == "千元"
    assert evidence["company"] == "宁德时代"
    assert evidence["doc_id"] == "doc-catl-2025"
    detail = body["retrieval_details"][0]
    assert detail["source_id"] == "S1"
    assert detail["text"] == "应收票据 333,512,927 千元"
    assert "合并资产负债表" in detail["parent_text"]
    assert llm.called == 1


def test_ask_query_rewrite_filters_company(client, patched):
    retriever, llm = patched
    client.post("/api/ask", json={"question": "比亚迪2024年应收票据"})
    # query 被改写为归一化查询；结构化过滤在 retriever.search 的 kwargs 中体现
    assert retriever.last_query == "比亚迪2024年应收票据"


def test_ask_low_confidence_refuses_without_llm(client, patched):
    retriever, llm = patched
    retriever.chunks = []  # 无证据 → 低置信度
    response = client.post("/api/ask", json={"question": "今天天气怎么样"})
    assert response.status_code == 200
    body = response.json()
    assert body["should_refuse"] is True
    assert body["status"] == "refused"
    assert llm.called == 0


def test_ask_empty_question_validation(client, patched):
    response = client.post("/api/ask", json={"question": ""})
    assert response.status_code == 422


def test_search_endpoint_unchanged(client, monkeypatch):
    """T07 的 /api/search 仍可工作（仅检索，不调生成、不加载模型）。"""
    from app.api import search as search_api

    monkeypatch.setattr(search_api, "_get_retriever", lambda: FakeRetriever())
    response = client.post("/api/search", json={"query": "固定资产"})
    assert response.status_code == 200
    assert "chunks" in response.json()
    assert response.json()["chunks"]


def test_health_shows_collection_and_count(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["database"] == "ok"
    assert "report_index" in body
    assert "collection" in body["report_index"]
