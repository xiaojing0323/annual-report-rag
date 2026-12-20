import json
from types import SimpleNamespace

import pytest

from app.core.config import DATA_DIR
from app.evaluation.report_metrics import (
    answer_relevancy,
    build_layer_scores,
    context_precision,
    context_precision_relaxed,
    faithfulness,
    recall_at_k,
    recall_at_k_relaxed,
    reciprocal_rank,
    reciprocal_rank_relaxed,
)
from app.evaluation.report_runner import load_golden, run_evaluation

RUNS_DIR = DATA_DIR / "evaluation" / "runs"


class FakeRetriever:
    """确定性假检索器：返回若干带 page_start/text 的候选。"""

    def __init__(self, page_map: dict[str, int] | None = None):
        self.page_map = page_map or {}

    def search(self, query: str, top_n: int = 5, **kwargs):
        page = 111
        for keyword, candidate_page in self.page_map.items():
            if keyword in query:
                page = candidate_page
                break
        chunks = [
            SimpleNamespace(
                chunk_id=f"c{i}",
                page_start=page,
                text="货币资金 333,512,927 千元 固定资产 146,400,592 千元",
            )
            for i in range(top_n)
        ]
        return SimpleNamespace(chunks=chunks)


def test_load_golden():
    items = load_golden()
    assert len(items) == 150
    assert items[0].id == "G001"


def test_metric_primitives():
    relevant = {111, 112}
    pages = [111, 200, 112, 300, 400]
    assert recall_at_k(pages, relevant, 5) == 1.0
    assert recall_at_k(pages, relevant, 1) == 0.5
    assert reciprocal_rank(pages, relevant) == 1.0
    assert context_precision(pages[:2], relevant) == 0.5


def _qe(qid, qtype, recall5, expected_refusal=False):
    return {
        "question_id": qid,
        "type": qtype,
        "expected_refusal": expected_refusal,
        "recall_at": {"1": recall5, "5": recall5},
        "recall_at_relaxed": {"1": recall5, "5": recall5},
        "reciprocal_rank": recall5,
        "reciprocal_rank_relaxed": recall5,
        "context_precision": recall5,
        "context_precision_relaxed": recall5,
        "faithfulness": 1.0,
        "answer_relevancy": 1.0,
    }


def test_retrieval_metrics_skip_negative_questions():
    """负题 evidence 是占位页码，不得拉低 recall/MRR/context precision。"""
    positives = [_qe("P1", "事实型", 1.0), _qe("P2", "数值型", 0.8)]
    negatives = [
        _qe("N1", "无答案型", 0.0, True),
        _qe("N2", "注入型", 0.0, True),
    ]
    items = [
        {"id": q["question_id"], "type": q["type"]}
        for q in positives + negatives
    ]
    statuses = {q["question_id"]: "refused" for q in negatives}
    statuses.update({q["question_id"]: "answered" for q in positives})

    with_neg = build_layer_scores(
        positives + negatives, statuses=statuses, items=items, latencies_ms=[100]
    )
    without_neg = build_layer_scores(
        positives, statuses=statuses, items=items, latencies_ms=[100]
    )
    # 加不加负题，检索层指标完全一致；正题 recall@5 = (1.0+0.8)/2 = 0.9
    assert with_neg["retrieval"]["recall@5"] == without_neg["retrieval"]["recall@5"] == 0.9
    assert with_neg["retrieval"]["recall@5_relaxed"] == 0.9
    assert with_neg["retrieval"]["mrr"] == 0.9
    assert with_neg["retrieval"]["context_precision"] == 0.9
    # 业务层仍以全部负题计算拒答准确率
    assert with_neg["business"]["refusal_accuracy"] == 1.0


def test_faithfulness_and_relevancy():
    evidence = ["货币资金 333,512,927 千元"]
    assert faithfulness("货币资金为333,512,927千元", evidence) == 1.0
    assert faithfulness("货币资金为999,999,999千元", evidence) == 0.0
    assert answer_relevancy("营收423,701,834千元", "营收423,701,834千元") == 1.0


def test_relaxed_metric_hits_range_and_section():
    """宽松口径：页码区间覆盖与同章节命中都应算相关，严格口径仅看 page_start。"""
    relevant = {111}
    page_by_section = {"二、财务报表 / 1、合并资产负债表": {111}}
    # page_start=110 不在 relevant；但区间 [110,113] 覆盖证据页 111
    range_candidate = {
        "chunk_id": "bs", "page_start": 110, "page_end": 113,
        "section": "", "section_hint": "",
    }
    # page_start/section 都对不上，但 section_hint 命中证据章节
    section_candidate = {
        "chunk_id": "sec", "page_start": 200, "page_end": 200,
        "section": "", "section_hint": "二、财务报表 / 1、合并资产负债表",
    }
    strict_pages = [110, 200]
    assert recall_at_k(strict_pages, relevant, 5) == 0.0  # 严格口径不命中
    cands = [range_candidate, section_candidate]
    assert recall_at_k_relaxed(cands, relevant, 5, page_by_section) == 1.0
    assert reciprocal_rank_relaxed(cands, relevant, page_by_section) == 1.0
    assert context_precision_relaxed(cands, relevant, page_by_section) == 1.0


def test_relaxed_section_does_not_light_unrelated_pages():
    """同章节命中只点亮该章节的证据页，不得把其他章节证据页一起点亮。"""
    relevant = {111, 177}
    page_by_section = {
        "二、财务报表 / 1、合并资产负债表": {111},
        "固定资产": {177},
    }
    candidate = {
        "chunk_id": "bs", "page_start": 999, "page_end": 999,
        "section": "二、财务报表 / 1、合并资产负债表", "section_hint": "",
    }
    assert recall_at_k_relaxed([candidate], relevant, 5, page_by_section) == 0.5


def test_relaxed_is_upper_bound_of_strict():
    """宽松口径是严格口径的上界（逐题与聚合都成立）。"""
    result = run_evaluation(retriever=FakeRetriever(), limit=30)
    retro = result["scores"]["retrieval"]
    for k in (1, 5):
        assert retro[f"recall@{k}_relaxed"] >= retro[f"recall@{k}"]
    assert retro["mrr_relaxed"] >= retro["mrr"]
    assert retro["context_precision_relaxed"] >= retro["context_precision"]


def test_run_evaluation_parallel_reporting():
    """严格/宽松口径并列上报：scores、by_type、questions 三层都带宽松字段。"""
    result = run_evaluation(retriever=FakeRetriever(), limit=30)
    retro = result["scores"]["retrieval"]
    assert {"recall@1", "recall@5", "mrr", "context_precision"} <= set(retro)
    assert {
        "recall@1_relaxed", "recall@5_relaxed", "mrr_relaxed", "context_precision_relaxed"
    } <= set(retro)
    first_type = next(iter(result["by_type"].values()))
    assert "recall@5" in first_type and "recall@5_relaxed" in first_type
    assert "mrr" in first_type and "mrr_relaxed" in first_type
    assert "recall_at" in result["questions"][0] and "recall_at_relaxed" in result["questions"][0]
    assert result["recall_policy"]["strict"] and result["recall_policy"]["relaxed"]


class DepthAwareRetriever:
    """前 5 个候选给无关页 999；更大 top_n 时在更深位置给证据页 111。

    用于验证诊断能区分：top_k 未命中但深池有相关块（rank_late）vs 深池也无（missed）。
    """

    def __init__(self, deep_page: int | None = 111):
        self.deep_page = deep_page

    def search(self, query: str, top_n: int = 5, **kwargs):
        chunks = []
        for i in range(top_n):
            # 第 6 位开始放证据页（仅当深池模式且 top_n > 5）
            page = self.deep_page if (self.deep_page is not None and i >= 5) else 999
            chunks.append(
                SimpleNamespace(
                    chunk_id=f"c{i}", page_start=page, page_end=page,
                    section="", section_hint="", text="",
                )
            )
        return SimpleNamespace(chunks=chunks)


def test_candidates_have_rank_chunk_id_and_relaxed_hit():
    result = run_evaluation(retriever=FakeRetriever(), limit=5)
    cand = result["questions"][0]["candidates"][0]
    assert cand["rank"] == 1
    assert cand["chunk_id"] == "c0"
    assert "hit" in cand and "hit_relaxed" in cand
    ranks = [c["rank"] for c in result["questions"][0]["candidates"]]
    assert ranks == list(range(1, len(ranks) + 1))


def test_diagnosis_distinguishes_rank_late_from_missed_recall():
    # 深池第 6 位有证据页 111 → top_k 未命中但深池有 → rank_late
    rank_late = run_evaluation(
        retriever=DepthAwareRetriever(deep_page=111),
        golden_path=DATA_DIR / "evaluation" / "golden_set.jsonl",
        limit=1, top_k=5, diagnose_ranking=True,
    )
    assert rank_late["questions"][0]["diagnosis"] == "rank_late"
    # 深池也没有证据页 → missed_recall
    missed = run_evaluation(
        retriever=DepthAwareRetriever(deep_page=None),
        golden_path=DATA_DIR / "evaluation" / "golden_set.jsonl",
        limit=1, top_k=5, diagnose_ranking=True,
    )
    assert missed["questions"][0]["diagnosis"] == "missed_recall"
    assert "rank_late" in rank_late["diagnosis_summary"]
    assert "missed_recall" in missed["diagnosis_summary"]


def test_diagnosis_does_not_change_metrics():
    """诊断开关只加观测字段，不改变任何严格/宽松指标。"""
    kwargs = dict(retriever=DepthAwareRetriever(deep_page=111), limit=30, top_k=5)
    off = run_evaluation(**kwargs, diagnose_ranking=False)
    on = run_evaluation(**kwargs, diagnose_ranking=True)
    # 质量指标必须完全一致；cost 为 perf_counter 实测值，不纳入可比性断言（沿用 T12 约定）
    for layer in ("retrieval", "generation", "business"):
        assert off["scores"][layer] == on["scores"][layer], f"{layer} 受诊断开关影响"
    assert off["by_type"] == on["by_type"]
    assert off["diagnosis_enabled"] is False and on["diagnosis_enabled"] is True


def test_query_rewrite_filter_is_recorded_and_applied():
    """use_query_rewrite 开关：默认关闭保历史可比；开启时把过滤条件传给检索器。"""

    class RecordingRetriever:
        def __init__(self):
            self.calls = []

        def search(self, query, top_n=5, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(chunks=[
                SimpleNamespace(chunk_id="c0", page_start=111, page_end=113,
                                section="", section_hint="", text="")
            ])

    plain = RecordingRetriever()
    run_evaluation(retriever=plain, limit=1, top_k=5)
    assert plain.calls[0] == {}  # 默认无过滤（历史口径）

    rewritten = RecordingRetriever()
    run_evaluation(retriever=rewritten, limit=1, top_k=5, use_query_rewrite=True)
    # G001 题干含「宁德时代2025年」→ 解析出结构化过滤
    first = rewritten.calls[0]
    assert first["company"] == "宁德时代"
    assert first["fiscal_year"] == 2025


def test_refusal_reason_is_persisted():
    """系统级生成器回传的 refusal_reason 必须落进逐题报告，便于定位偶发误拒答。"""

    class ReasonGenerator:
        def generate(self, question, candidates, *, expected_refusal=False):
            return {
                "answer": "抱歉，现有资料不足以回答。",
                "status": "refused",
                "source": "refused",
                "should_refuse": True,
                "refusal_reason": "LLM 判定现有证据不足以回答",
            }

    result = run_evaluation(
        retriever=FakeRetriever(),
        generator=ReasonGenerator(),
        golden_path=DATA_DIR / "evaluation" / "golden_set.jsonl",
        limit=1,
    )
    assert result["questions"][0]["refusal_reason"] == "LLM 判定现有证据不足以回答"


def test_run_evaluation_layers_separated():
    result = run_evaluation(retriever=FakeRetriever(), limit=150)
    assert set(result["scores"]) == {"retrieval", "generation", "business", "cost"}
    assert "recall@5" in result["scores"]["retrieval"]
    assert "mrr" in result["scores"]["retrieval"]
    assert "faithfulness" in result["scores"]["generation"]
    assert "answer_relevancy" in result["scores"]["generation"]
    assert "refusal_accuracy" in result["scores"]["business"]
    assert "p95_latency_ms" in result["scores"]["cost"]
    assert result["sample_size"] == 150
    assert "事实型" in result["by_type"]
    assert "无答案型" in result["by_type"]


def test_determinism_two_runs():
    r1 = run_evaluation(retriever=FakeRetriever(), limit=60, seed=42)
    r2 = run_evaluation(retriever=FakeRetriever(), limit=60, seed=42)
    # 质量指标确定性（延迟为实测值，不纳入可比性断言）
    for layer in ("retrieval", "generation", "business"):
        assert r1["scores"][layer] == r2["scores"][layer], f"{layer} 两次运行不一致"
    assert r1["by_type"] == r2["by_type"]
    assert [q["candidates"] for q in r1["questions"]] == [
        q["candidates"] for q in r2["questions"]
    ]


def test_dataset_sha256_and_version():
    result = run_evaluation(retriever=FakeRetriever(), limit=10)
    assert len(result["dataset_sha256"]) == 64
    assert result["dataset_version"] == "v1"


def test_baseline_file_exists_and_real():
    """基线由真实检索器跑出（非 mock）；检查数字真实落在 [0,1]。"""
    path = RUNS_DIR / "baseline.json"
    assert path.exists(), "请先运行 scripts/run_ablations.py 生成真实基线"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["sample_size"] == 150
    assert 0 <= data["scores"]["retrieval"]["recall@5"] <= 1
    assert 0 <= data["scores"]["retrieval"]["mrr"] <= 1
    assert data["scores"]["cost"]["p95_latency_ms"] > 0
    assert data["strategy"] == "parent_child"
    # collection 名是年报 collection
    assert data["config_name"] == "baseline"


def test_ablation_files_exist():
    expected = [
        "ablation_topk_3.json", "ablation_topk_10.json",
        "ablation_rerank_off.json", "ablation_chunk_parent_child.json",
    ]
    for name in expected:
        assert (RUNS_DIR / name).exists(), f"缺少对照结果：{name}"
        data = json.loads((RUNS_DIR / name).read_text(encoding="utf-8"))
        assert data["sample_size"] == 150
        assert data["runs"] >= 1
