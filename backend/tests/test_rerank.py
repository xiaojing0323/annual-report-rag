import json
from types import SimpleNamespace

import pytest

from app.core.config import DATA_DIR
from app.retrieval import rerank as rerank_module
from app.retrieval.rerank import (
    RerankUnavailableError,
    cross_encoder_rerank,
)

RUNS_DIR = DATA_DIR / "evaluation" / "runs"


def make_candidates():
    """构造 6 个候选，chunk_id 便于观察精排前后顺序变化。"""
    return [
        SimpleNamespace(chunk_id=f"c{i}", point_id=f"p{i}", text=f"文本{i}", page_start=111 + i)
        for i in range(6)
    ]


class FakeCrossEncoder:
    """假精排模型：分数按 chunk_id 倒序，制造与输入顺序不同的精排结果。"""

    def predict(self, pairs):
        scores = []
        for _, text in pairs:
            idx = int(text.replace("文本", ""))
            scores.append(float(idx) / 10.0)
        return scores


def test_rerank_changes_order(monkeypatch):
    monkeypatch.setattr(
        rerank_module, "_load_cross_encoder", lambda *a, **k: FakeCrossEncoder()
    )
    candidates = make_candidates()
    ranked = cross_encoder_rerank("查询", candidates, top_n=5)
    assert len(ranked) == 5
    # 假模型按文本编号倒序打分：c5 > c4 > c3 > c2 > c1
    assert [hit.chunk_id for hit in ranked] == ["c5", "c4", "c3", "c2", "c1"]
    assert ranked[0].before_rank == 6  # c5 在输入中是第 6 位
    assert ranked[0].after_rank == 1
    assert ranked[0].score == pytest.approx(0.5)


def test_before_after_ranks_reported(monkeypatch):
    monkeypatch.setattr(
        rerank_module, "_load_cross_encoder", lambda *a, **k: FakeCrossEncoder()
    )
    ranked = cross_encoder_rerank("查询", make_candidates(), top_n=3)
    assert [hit.before_rank for hit in ranked] == [6, 5, 4]
    assert [hit.after_rank for hit in ranked] == [1, 2, 3]


def test_empty_candidates():
    assert cross_encoder_rerank("查询", []) == []


def test_model_unavailable_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise RerankUnavailableError("模型未下载")

    monkeypatch.setattr(rerank_module, "_load_cross_encoder", boom)
    with pytest.raises(RerankUnavailableError, match="模型未下载"):
        cross_encoder_rerank("查询", make_candidates())


def test_ablation_result_file_exists():
    """rerank 对照结果文件（真实跑通或 BLOCKERS 跳过）必须存在。"""
    path = RUNS_DIR / "ablation_rerank.json"
    assert path.exists(), "请先运行 scripts/run_rerank_ablation.py"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] in {"completed", "skipped"}
    if data["status"] == "completed":
        assert data["sample_size"] == 150
        assert "mrr" in data["rerank_off"] and "mrr" in data["rerank_on"]
        assert "avg_rerank_latency_ms" in data
        assert data["p95_rerank_latency_ms"] < 30000
    else:
        assert data["reason"]
        assert data["fallback"] == "RRF 基线（T12 baseline）"


def test_default_rerank_disabled():
    """开关语义：rerank 默认关闭由各调用点显式传 False，模块本身不自动启用。"""
    from app.api.eval import EvalRunRequest

    request = EvalRunRequest(config_name="x")
    assert request.rerank is False
