"""诊断 missed_recall 题：区分"索引缺页" / "section 标注对不上" / "有证据但没召回"。

用法（backend/ 下，需真实 Qdrant）：
    python ../scripts/analyze_missed_recall.py [--run <结果文件名>]

默认输入：data/evaluation/runs/report_eval_v2_rewrite_diagnosed_focusw2.json（主口径）
输出：data/reports/missed_recall_analysis.json

判定口径（对每条 missed 题的每条 evidence）：
  - index_missing_page：按 source_file + evidence.page 查 Qdrant，该页没有任何 chunk
  - section_mismatch：该页有 chunk，但其 section/section_hint 都不等于标注 section
  - page_and_section_ok：该页有 chunk 且 section 命中 → 索引/标注没问题，是检索没召回
"""

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.query_rewrite import rewrite_query  # noqa: E402

RUN_PATH = DATA_DIR / "evaluation" / "runs" / "report_eval_v2_rewrite_diagnosed_focusw2.json"
GOLDEN_PATH = DATA_DIR / "evaluation" / "golden_set_v2.jsonl"
OUT_PATH = DATA_DIR / "reports" / "missed_recall_analysis.json"


def load_page_index(store: QdrantStore) -> dict[tuple[str, int], list[dict]]:
    """滚动读取全部点，建 (source_file, page) -> [payload] 索引。"""
    index: dict[tuple[str, int], list[dict]] = {}
    offset = None
    while True:
        points, offset = store.client.scroll(
            collection_name=store.collection,
            limit=256,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        for point in points:
            payload = point.payload or {}
            source = str(payload.get("source_file", ""))
            start = int(payload.get("page_start", 0) or 0)
            end = int(payload.get("page_end", 0) or 0)
            if end < start:
                end = start
            for page in range(start, end + 1):
                index.setdefault((source, page), []).append(payload)
        if offset is None:
            break
    return index


def main(run_path: Path = RUN_PATH) -> None:
    run = json.loads(run_path.read_text(encoding="utf-8"))
    goldens = {
        json.loads(line)["id"]: json.loads(line)
        for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    missed_ids = [
        q["question_id"] for q in run["questions"]
        if q.get("diagnosis") == "missed_recall"
    ]

    store = QdrantStore()
    page_index = load_page_index(store)
    print(f"indexed (source_file, page) keys: {len(page_index)}")

    verdict_counts: Counter[str] = Counter()
    results: list[dict] = []

    for qid in missed_ids:
        item = goldens[qid]
        plan = rewrite_query(item["question"])
        per_evidence: list[dict] = []
        for ev in item["evidence"]:
            doc = str(ev["doc"])
            page = int(ev["page"])
            sec = str(ev.get("section", "") or "").strip()
            chunks = page_index.get((doc, page), [])
            sections = {
                str(c.get("section", "") or "").strip() for c in chunks
            } | {str(c.get("section_hint", "") or "").strip() for c in chunks}
            sections.discard("")
            if not chunks:
                verdict = "index_missing_page"
            elif sec and sec not in sections:
                verdict = "section_mismatch"
            else:
                verdict = "page_and_section_ok"
            per_evidence.append(
                {
                    "doc": doc,
                    "page": page,
                    "section": sec,
                    "index_hits": len(chunks),
                    "index_sections": sorted(sections)[:3],
                    "verdict": verdict,
                }
            )

        verdicts = [e["verdict"] for e in per_evidence]
        if all(v == "index_missing_page" for v in verdicts):
            overall = "index_missing"
        elif all(v == "section_mismatch" for v in verdicts):
            overall = "section_mismatch"
        elif all(v == "page_and_section_ok" for v in verdicts):
            overall = "page_and_section_ok"
        else:
            overall = "mixed"
        verdict_counts[overall] += 1
        results.append(
            {
                "question_id": qid,
                "question": item["question"],
                "type": item["type"],
                "parsed_company": plan.company,
                "parsed_year": plan.fiscal_year,
                "parsed_doc_type": plan.doc_type,
                "focus_terms": plan.focus_terms,
                "queries": plan.queries,
                "overall": overall,
                "evidence": per_evidence,
            }
        )

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {
                "source_run": str(run_path.name),
                "missed_count": len(missed_ids),
                "verdict_counts": dict(verdict_counts),
                "items": results,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(
        {
            "missed_count": len(missed_ids),
            "verdict_counts": dict(verdict_counts),
            "output": str(OUT_PATH),
        },
        ensure_ascii=False,
        indent=2,
    ))


if __name__ == "__main__":
    if "--run" in sys.argv:
        name = sys.argv[sys.argv.index("--run") + 1]
        main(DATA_DIR / "evaluation" / "runs" / name)
    else:
        main()
