"""Rerank 开/关对照实验（T13）。

用冻结 golden set 在"RRF 基线"与"Cross-Encoder 精排"两种配置下评测，
对比 MRR / context precision，并记录精排前后 top5 的 chunk_id 与分数变化。

若模型下载失败或单次精排 > 30s，则跳过真实对照，写 BLOCKERS.md，用 RRF 基线交付。
"""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.evaluation.report_metrics import (  # noqa: E402
    context_precision,
    recall_at_k,
    reciprocal_rank,
)
from app.evaluation.report_runner import load_golden  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402
from app.retrieval.rerank import (  # noqa: E402
    RerankUnavailableError,
    cross_encoder_rerank,
)

RUNS_DIR = DATA_DIR / "evaluation" / "runs"
MODEL_CACHE = str(DATA_DIR / "model_cache")
MODEL_NAME = "BAAI/bge-reranker-base"
TIMEOUT_S = 30.0


def build_retriever() -> HybridRetriever:
    from app.embedding.service import get_embedder
    from app.indexing.qdrant_store import QdrantStore

    retriever = HybridRetriever(QdrantStore(), get_embedder())
    retriever.build_bm25()
    return retriever


def rerank_once(query: str, chunks: list):
    """对单次检索结果精排，同时返回耗时；超时抛 RerankUnavailableError。"""
    started = time.perf_counter()
    hits = cross_encoder_rerank(
        query, chunks, model_name=MODEL_NAME, cache_folder=MODEL_CACHE, top_n=5
    )
    elapsed = time.perf_counter() - started
    if elapsed > TIMEOUT_S:
        raise RerankUnavailableError(f"单次精排耗时 {elapsed:.1f}s > {TIMEOUT_S}s")
    return hits, elapsed


def main() -> None:
    items = load_golden()
    retriever = build_retriever()
    rerank_on_records: list[dict] = []
    off_records: list[dict] = []
    latencies: list[float] = []

    try:
        # 先做一次可用性探测（首个题）+ 超时检测
        probe = retriever.search(items[0].question, top_n=10)
        _, probe_elapsed = rerank_once(items[0].question, probe.chunks)
        print(f"rerank probe ok: {probe_elapsed:.2f}s")
    except RerankUnavailableError as exc:
        blockers = DATA_DIR.parent / "BLOCKERS.md"
        blockers.write_text(
            "# BLOCKERS\n\n"
            f"- T13 Rerank 对照跳过（{time.strftime('%Y-%m-%d')}）：{exc}\n"
            "- 处理：用 T12 的 RRF 基线交付；rerank 开关与模块已实现，"
            "待模型可用时在支持 GPU 的环境补跑。\n",
            encoding="utf-8",
        )
        # 记录 rerank=开 的不可用状态
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        (RUNS_DIR / "ablation_rerank.json").write_text(
            json.dumps(
                {
                    "status": "skipped",
                    "reason": str(exc),
                    "fallback": "RRF 基线（T12 baseline）",
                    "model": MODEL_NAME,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Rerank skipped -> {blockers}")
        return

    # 模型可用：完整跑开/关对照
    for item in items:
        result = retriever.search(item.question, top_n=10)
        chunks = list(result.chunks)
        relevant_pages = {e.page for e in item.evidence}
        candidate_pages = [int(getattr(c, "page_start", 0) or 0) for c in chunks]
        off_records.append(
            {
                "id": item.id,
                "type": item.type,
                "recall@5": recall_at_k(candidate_pages, relevant_pages, 5),
                "mrr": reciprocal_rank(candidate_pages, relevant_pages),
                "context_precision": context_precision(candidate_pages, relevant_pages),
            }
        )
        hits, elapsed = rerank_once(item.question, chunks)
        latencies.append(elapsed)
        reranked_pages = [hit.page_start for hit in hits]
        rerank_on_records.append(
            {
                "id": item.id,
                "type": item.type,
                "recall@5": recall_at_k(reranked_pages, relevant_pages, 5),
                "mrr": reciprocal_rank(reranked_pages, relevant_pages),
                "context_precision": context_precision(reranked_pages, relevant_pages),
                "top5_before": [
                    {"chunk_id": c.chunk_id, "page": c.page_start}
                    for c in chunks[:5]
                ],
                "top5_after": [
                    {"chunk_id": h.chunk_id, "score": round(h.score, 4)}
                    for h in hits
                ],
            }
        )

    def avg(key: str, records: list[dict]) -> float:
        return round(sum(r[key] for r in records) / len(records), 4) if records else 0.0

    payload = {
        "status": "completed",
        "model": MODEL_NAME,
        "sample_size": len(items),
        "runs": 1,
        "top_k": 10,
        "top_n": 5,
        "rerank_off": {
            "recall@5": avg("recall@5", off_records),
            "mrr": avg("mrr", off_records),
            "context_precision": avg("context_precision", off_records),
        },
        "rerank_on": {
            "recall@5": avg("recall@5", rerank_on_records),
            "mrr": avg("mrr", rerank_on_records),
            "context_precision": avg("context_precision", rerank_on_records),
        },
        "avg_rerank_latency_ms": round(sum(latencies) / len(latencies) * 1000, 2),
        "p95_rerank_latency_ms": round(sorted(latencies)[int(0.95 * len(latencies))] * 1000, 2),
        "records": rerank_on_records[:20],
    }
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    (RUNS_DIR / "ablation_rerank.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in payload.items() if k != "records"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
