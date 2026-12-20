"""table_boost 扫描对照（P1-2 验证）：固定表格加权是否拖累事实型问题。

对每道题只跑一次检索的三路（BM25 / Dense / 焦点词），然后在本地对多个
table_boost 值重新做 RRF 融合 + 表格加权，避免重复算 embedding（Dense 很慢）。
按题型分组统计 recall@5 / MRR（严格口径），判断是否存在"数值型受益、
事实型受害"的分化——若有，才值得做题型动态加权；否则维持固定值。

用法（backend/ 下，需真实 Qdrant + BGE-M3）：
    HF_HUB_OFFLINE=1 python ../scripts/run_table_boost_ablation.py

输出：data/evaluation/runs/ablation_table_boost.json
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.evaluation.report_metrics import (  # noqa: E402
    recall_at_k,
    reciprocal_rank,
)
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever, rrf_fuse  # noqa: E402
from app.retrieval.query_rewrite import rewrite_query  # noqa: E402

GOLDEN_PATH = DATA_DIR / "evaluation" / "golden_set_v2.jsonl"
OUT_PATH = DATA_DIR / "evaluation" / "runs" / "ablation_table_boost.json"
BOOSTS = (1.0, 1.6, 2.0, 3.0, 4.0)  # 1.0 = 不加权


def load_golden() -> list[dict]:
    return [
        json.loads(line)
        for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def main() -> None:
    retriever = HybridRetriever(QdrantStore(), get_embedder())
    retriever.build_bm25()
    items = load_golden()

    # per_boost[boost][type] -> list of (recall@5, mrr)
    per_boost: dict[float, dict[str, list[tuple[float, float]]]] = {
        b: defaultdict(list) for b in BOOSTS
    }
    # 记录每题在 boost=1.0 与 3.0 下是否命中（用于找分化案例）
    divergences: list[dict] = []

    for item in items:
        question = item["question"]
        qtype = item["type"]
        if qtype in {"无答案型", "注入型"}:
            continue  # 拒答题不参与召回质量
        plan = rewrite_query(question)
        company, year, doc_type = plan.company, plan.fiscal_year, plan.doc_type

        # --- 三路召回（只算一次）---
        bm25_ranked = retriever._bm25.search(question, top_k=retriever.top_k)
        if company is not None or year is not None or doc_type is not None:
            bm25_ranked = [
                (pid, sc) for pid, sc in bm25_ranked
                if retriever._payload_matches_filter(pid, company, year, doc_type)
            ]
        focus_ranked = []
        for term in plan.focus_terms:
            term = str(term).strip()
            if not term:
                continue
            tr = retriever._bm25.search(term, top_k=retriever.top_k)
            if company is not None or year is not None or doc_type is not None:
                tr = [
                    (pid, sc) for pid, sc in tr
                    if retriever._payload_matches_filter(pid, company, year, doc_type)
                ]
            focus_ranked.append(tr)
        dense_ranked = retriever._dense_search(
            question, company=company, fiscal_year=year, doc_type=doc_type
        )

        relevant_pages = {int(e["page"]) for e in item["evidence"]}
        fused_base = rrf_fuse(
            bm25_ranked, dense_ranked, *focus_ranked,
            focus_weight=retriever.focus_weight,
        )

        hit_by_boost: dict[float, bool] = {}
        for boost in BOOSTS:
            fused = fused_base
            if boost != 1.0:
                boosted = []
                for pid, score in fused:
                    cid = str(retriever._payload_by_point.get(pid, {}).get("chunk_id", ""))
                    weight = boost if "-BS-" in cid else 1.0
                    boosted.append((pid, score * weight))
                fused = sorted(boosted, key=lambda x: (-x[1], x[0]))
            top_pages = [
                int(retriever._payload_by_point.get(pid, {}).get("page_start", 0) or 0)
                for pid, _ in fused[:5]
            ]
            rec = recall_at_k(top_pages, relevant_pages, 5)
            mrr = reciprocal_rank(top_pages, relevant_pages)
            per_boost[boost][qtype].append((rec, mrr))
            hit_by_boost[boost] = rec > 0

        # 分化案例：boost=1 命中但 boost=3 不命中（表格加权拖累）
        if hit_by_boost.get(1.0) and not hit_by_boost.get(3.0):
            divergences.append({
                "id": item["id"], "type": qtype,
                "question": question[:50],
                "evidence_pages": sorted(relevant_pages),
                "reason": "boost1_hit_boost3_miss",
            })

    def avg(pairs: list[tuple[float, float]], idx: int) -> float:
        return round(sum(p[idx] for p in pairs) / len(pairs), 4) if pairs else 0.0

    # 汇总：每个 boost × 题型 的 recall@5 / MRR
    summary: dict[str, dict[str, dict[str, float]]] = {}
    for boost in BOOSTS:
        summary[f"boost_{boost:g}"] = {}
        for qtype in sorted({t for d in per_boost.values() for t in d}):
            pairs = per_boost[boost][qtype]
            summary[f"boost_{boost:g}"][qtype] = {
                "n": len(pairs),
                "recall@5": avg(pairs, 0),
                "mrr": avg(pairs, 1),
            }

    payload = {
        "dataset_version": "v2",
        "excludes": ["无答案型", "注入型"],
        "boosts": list(BOOSTS),
        "config": {
            "dense_top_n": retriever.top_k,
            "focus_weight": retriever.focus_weight,
            "use_query_rewrite": True,
        },
        "by_type": summary,
        "divergence_count": len(divergences),
        "divergences": divergences[:20],
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "by_type": summary,
        "divergence_count": len(divergences),
        "output": str(OUT_PATH),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
