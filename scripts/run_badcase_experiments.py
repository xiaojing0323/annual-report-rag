"""残留 badcase 的检索侧验证方案（不触碰事实直答逻辑）。

用法（backend/ 下）：
    python ../scripts/run_badcase_experiments.py

对比：APP 附注块加权、页码软加权强度、焦点路权重、页码窗口扩展。
结果：data/evaluation/runs/badcase_experiments.json
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.evaluation.report_metrics import (  # noqa: E402
    faithfulness,
    recall_at_k,
    recall_at_k_relaxed,
)
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402
from app.retrieval.query_rewrite import rewrite_query  # noqa: E402

BADCASE = ROOT / "badcase_set.jsonl"
OUT = DATA_DIR / "evaluation" / "runs" / "badcase_experiments.json"

VARIANTS = [
    {"name": "base", "app_boost": 1.0, "page_boost": 1.5, "focus_weight": 2.0, "page_delta": 0},
    {"name": "app2", "app_boost": 2.0, "page_boost": 1.5, "focus_weight": 2.0, "page_delta": 0},
    {"name": "app3", "app_boost": 3.0, "page_boost": 1.5, "focus_weight": 2.0, "page_delta": 0},
    {"name": "page3", "app_boost": 1.0, "page_boost": 3.0, "focus_weight": 2.0, "page_delta": 0},
    {"name": "app3_page3", "app_boost": 3.0, "page_boost": 3.0, "focus_weight": 2.0, "page_delta": 0},
    {"name": "app3_page3_fw3", "app_boost": 3.0, "page_boost": 3.0, "focus_weight": 3.0, "page_delta": 0},
    {"name": "app3_page3_window", "app_boost": 3.0, "page_boost": 3.0, "focus_weight": 2.0, "page_delta": 1},
]


def load_rows() -> list[dict]:
    return [
        json.loads(line)
        for line in BADCASE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def evaluate_variant(variant: dict, rows: list[dict], embedder) -> dict:
    retriever = HybridRetriever(
        QdrantStore(), embedder,
        app_boost=variant["app_boost"],
        page_boost=variant["page_boost"],
        focus_weight=variant["focus_weight"],
    )
    retriever.build_bm25()
    details: list[dict] = []
    for row in rows:
        plan = rewrite_query(row["question"])
        page_range = plan.page_range
        if page_range is not None and variant["page_delta"]:
            delta = variant["page_delta"]
            page_range = (max(1, page_range[0] - delta), page_range[1] + delta)
        chunks = retriever.search(
            row["question"],
            company=plan.company,
            fiscal_year=plan.fiscal_year,
            doc_type=plan.doc_type,
            focus_terms=plan.focus_terms,
            page_range=page_range,
            top_n=5,
        ).chunks
        relevant_pages = set(row["relevant_pages"])
        page_by_section: dict[str, set[int]] = {}
        for evidence in row["evidence"]:
            section = str(evidence.get("section") or "").strip()
            if section:
                page_by_section.setdefault(section, set()).add(int(evidence["page"]))
        candidates = [
            {
                "chunk_id": chunk.chunk_id,
                "page_start": chunk.page_start,
                "page_end": chunk.page_end,
                "section": chunk.section,
                "section_hint": chunk.section_hint,
            }
            for chunk in chunks
        ]
        strict = recall_at_k([c["page_start"] for c in candidates], relevant_pages, 5)
        relaxed = recall_at_k_relaxed(candidates, relevant_pages, 5, page_by_section)
        faithful = faithfulness(row["expected_answer"], [chunk.text for chunk in chunks])
        details.append({
            "id": row["id"],
            "strict": strict,
            "relaxed": relaxed,
            "faithfulness": faithful,
            "pass": relaxed >= 1.0 and faithful >= 1.0,
            "app_in_top5": sum("-APP-" in c["chunk_id"] for c in candidates),
            "top_chunk_ids": [c["chunk_id"] for c in candidates],
        })
    n = len(details) or 1
    return {
        "variant": variant["name"],
        "config": variant,
        "pass_count": sum(item["pass"] for item in details),
        "avg_strict": round(sum(item["strict"] for item in details) / n, 4),
        "avg_relaxed": round(sum(item["relaxed"] for item in details) / n, 4),
        "avg_faithfulness": round(sum(item["faithfulness"] for item in details) / n, 4),
        "app_hits": sum(item["app_in_top5"] for item in details),
        "details": details,
    }


def main() -> None:
    rows = load_rows()
    embedder = get_embedder()
    results = [evaluate_variant(variant, rows, embedder) for variant in VARIANTS]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps({"sample_size": len(rows), "results": results}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"sample_size={len(rows)} output={OUT}")
    for result in results:
        print(
            f"{result['variant']:<18} pass={result['pass_count']:>2} "
            f"strict={result['avg_strict']:.4f} relaxed={result['avg_relaxed']:.4f} "
            f"faith={result['avg_faithfulness']:.4f} app_hits={result['app_hits']}"
        )


if __name__ == "__main__":
    main()
