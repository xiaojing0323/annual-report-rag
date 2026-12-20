"""Rerank 开/关对照（新配置，v2 主口径，2026-12-18）。

与旧脚本 run_rerank_ablation.py 的区别（旧脚本保留作历史对照）：
  - 检索走生产路径：query_rewrite 结构化过滤 + focus_terms 焦点词召回
  - 用新生产默认：dense_top_n=100、table_boost=3.0、focus_weight=2.0
  - 数据集用 v2（200 题），严格/宽松双口径上报，与 report_eval_v2 主口径可比
  - 输出到 ablation_rerank_newconfig.json，不覆盖旧 ablation_rerank.json

用法（backend/ 下，需真实 Qdrant + reranker 模型缓存）：
    HF_HUB_OFFLINE=1 python ../scripts/run_rerank_ablation_v2.py
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR, get_settings  # noqa: E402
from app.evaluation.report_metrics import (  # noqa: E402
    context_precision,
    context_precision_relaxed,
    recall_at_k,
    recall_at_k_relaxed,
    reciprocal_rank,
    reciprocal_rank_relaxed,
)
from app.embedding.service import get_embedder  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402
from app.retrieval.query_rewrite import rewrite_query  # noqa: E402
from app.retrieval.rerank import (  # noqa: E402
    RerankUnavailableError,
    cross_encoder_rerank,
)

RUNS_DIR = DATA_DIR / "evaluation" / "runs"
GOLDEN_PATH = DATA_DIR / "evaluation" / "golden_set_v2.jsonl"
MODEL_CACHE = str(DATA_DIR / "model_cache")
MODEL_NAME = "BAAI/bge-reranker-base"
TOP_N = 10  # 送入精排的候选数（与旧实验一致）


def load_golden_v2() -> list:
    items = []
    for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))
    return items


def relaxed_dict(chunk) -> dict:
    return {
        "chunk_id": getattr(chunk, "chunk_id", ""),
        "page_start": int(getattr(chunk, "page_start", 0) or 0),
        "page_end": int(getattr(chunk, "page_end", 0) or 0),
        "section": str(getattr(chunk, "section", "") or ""),
        "section_hint": str(getattr(chunk, "section_hint", "") or ""),
    }


def main() -> None:
    retriever = HybridRetriever(QdrantStore(), get_embedder())
    retriever.build_bm25()
    items = load_golden_v2()
    off_records: list[dict] = []
    on_records: list[dict] = []
    latencies: list[float] = []

    # 可用性探测
    probe = retriever.search(items[0]["question"], top_n=TOP_N)
    cross_encoder_rerank(items[0]["question"], probe.chunks, model_name=MODEL_NAME,
                         cache_folder=MODEL_CACHE, top_n=5)
    print("rerank probe ok", flush=True)

    for item in items:
        question = item["question"]
        plan = rewrite_query(question)
        result = retriever.search(
            question,
            top_n=TOP_N,
            company=plan.company,
            fiscal_year=plan.fiscal_year,
            doc_type=plan.doc_type,
            focus_terms=plan.focus_terms,
        )
        chunks = list(result.chunks)
        evidence_list = item["evidence"]
        relevant_pages = {int(e["page"]) for e in evidence_list}
        page_by_section: dict[str, set[int]] = {}
        for evidence in evidence_list:
            sec = str(evidence.get("section", "") or "").strip()
            if sec:
                page_by_section.setdefault(sec, set()).add(int(evidence["page"]))

        off_pages = [int(getattr(c, "page_start", 0) or 0) for c in chunks]
        off_relaxed = [relaxed_dict(c) for c in chunks]
        off_records.append({
            "id": item["id"],
            "recall@5": recall_at_k(off_pages, relevant_pages, 5),
            "recall@5_relaxed": recall_at_k_relaxed(off_relaxed, relevant_pages, 5, page_by_section),
            "mrr": reciprocal_rank(off_pages, relevant_pages),
            "mrr_relaxed": reciprocal_rank_relaxed(off_relaxed, relevant_pages, page_by_section),
            "context_precision": context_precision(off_pages, relevant_pages),
            "context_precision_relaxed": context_precision_relaxed(
                off_relaxed, relevant_pages, page_by_section
            ),
        })

        started = time.perf_counter()
        hits = cross_encoder_rerank(
            question, chunks, model_name=MODEL_NAME,
            cache_folder=MODEL_CACHE, top_n=5,
        )
        latencies.append(time.perf_counter() - started)
        on_pages = [h.page_start for h in hits]
        # rerank 命中保留原 chunk 的 section 用于宽松口径
        on_chunks = [next((c for c in chunks if getattr(c, "chunk_id", "") == h.chunk_id), None)
                     for h in hits]
        on_relaxed = [relaxed_dict(c) for c in on_chunks if c is not None]
        on_records.append({
            "id": item["id"],
            "recall@5": recall_at_k(on_pages, relevant_pages, 5),
            "recall@5_relaxed": recall_at_k_relaxed(on_relaxed, relevant_pages, 5, page_by_section),
            "mrr": reciprocal_rank(on_pages, relevant_pages),
            "mrr_relaxed": reciprocal_rank_relaxed(on_relaxed, relevant_pages, page_by_section),
            "context_precision": context_precision(on_pages, relevant_pages),
            "context_precision_relaxed": context_precision_relaxed(
                on_relaxed, relevant_pages, page_by_section
            ),
            "top5_before": [{"chunk_id": c.chunk_id, "page": c.page_start} for c in chunks[:5]],
            "top5_after": [{"chunk_id": h.chunk_id, "page": h.page_start,
                            "score": round(h.score, 4)} for h in hits],
        })

    def avg(key: str, records: list[dict]) -> float:
        return round(sum(r[key] for r in records) / len(records), 4) if records else 0.0

    metrics = [
        "recall@5", "recall@5_relaxed", "mrr", "mrr_relaxed",
        "context_precision", "context_precision_relaxed",
    ]
    payload = {
        "status": "completed",
        "model": MODEL_NAME,
        "dataset_version": "v2",
        "config": {
            "use_query_rewrite": True,
            "dense_top_n": int(get_settings().dense_top_n),
            "table_boost": retriever.table_boost,
            "focus_weight": retriever.focus_weight,
            "rerank_top_n_in": TOP_N,
            "rerank_top_n_out": 5,
        },
        "sample_size": len(items),
        "rerank_off": {m: avg(m, off_records) for m in metrics},
        "rerank_on": {m: avg(m, on_records) for m in metrics},
        "avg_rerank_latency_ms": round(sum(latencies) / len(latencies) * 1000, 2),
        "p95_rerank_latency_ms": round(sorted(latencies)[int(0.95 * len(latencies))] * 1000, 2),
        "records": on_records[:20],
    }
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    out = RUNS_DIR / "ablation_rerank_newconfig.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in payload.items() if k != "records"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
