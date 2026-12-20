"""用 golden_set_v3（双公司+公告，v2 的冻结快照）跑分层评测。

用法（backend/ 下，需真实 Qdrant + BGE-M3）：
    python ../scripts/run_eval_v2.py                 # v3 主口径
    python ../scripts/run_eval_v2.py --dataset v2    # 历史对照口径

产出：data/evaluation/runs/report_eval_v3*.json（v2 对照沿用 report_eval_v2*.json）
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.evaluation.report_runner import run_evaluation  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402

V3_PATH = DATA_DIR / "evaluation" / "golden_set_v3.jsonl"
V2_PATH = DATA_DIR / "evaluation" / "golden_set_v2.jsonl"
RUNS_DIR = DATA_DIR / "evaluation" / "runs"


def company_of(question: str) -> str:
    if "比亚迪" in question:
        return "比亚迪"
    if "宁德时代" in question:
        return "宁德时代"
    return "其他/公告"


def doc_type_of(question: str) -> str:
    if any(k in question for k in ("产销快报", "公告", "股东会", "员工持股")):
        return "公告"
    return "年报"


def main() -> None:
    import sys

    dataset_version = (
        sys.argv[sys.argv.index("--dataset") + 1]
        if "--dataset" in sys.argv else "v3"
    )
    if dataset_version not in {"v2", "v3"}:
        raise ValueError("--dataset 仅支持 v2 / v3")
    golden_path = V2_PATH if dataset_version == "v2" else V3_PATH
    diagnose = "--diagnose" in sys.argv
    rewrite = "--rewrite" in sys.argv
    page_hint = "--no-page-hint" not in sys.argv
    focus_w = 2.0
    if "--focus-w" in sys.argv:
        focus_w = float(sys.argv[sys.argv.index("--focus-w") + 1])
    # 默认跟随生产配置（dense_top_n / HybridRetriever 默认 table_boost），不写死
    from app.core.config import get_settings

    recall_k = int(get_settings().dense_top_n)
    table_boost = 3.0  # 与 HybridRetriever 默认 table_boost 一致
    page_boost = 3.0  # 与 HybridRetriever 默认 page_boost 一致
    if "--page-boost" in sys.argv:
        page_boost = float(sys.argv[sys.argv.index("--page-boost") + 1])
    if "--recall-k" in sys.argv:
        recall_k = int(sys.argv[sys.argv.index("--recall-k") + 1])
    if "--table-boost" in sys.argv:
        table_boost = float(sys.argv[sys.argv.index("--table-boost") + 1])
    retriever = HybridRetriever(
        QdrantStore(), get_embedder(),
        top_k=recall_k, focus_weight=focus_w, table_boost=table_boost,
        page_boost=page_boost,
    )
    retriever.build_bm25()

    result = run_evaluation(
        config_name=f"report_eval_{dataset_version}",
        retriever=retriever,
        golden_path=golden_path,
        dataset_version=dataset_version,
        top_k=5,
        strategy="parent_child",
        save=False,
        diagnose_ranking=diagnose,
        use_query_rewrite=rewrite,
        use_page_hint=page_hint,
    )

    # 从 questions 关联题干做分组统计（QuestionEval 只存 question_id）
    items = {
        json.loads(line)["id"]: json.loads(line)
        for line in golden_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    by_company: dict[str, dict] = {}
    by_doc_type: dict[str, dict] = {}
    for q in result["questions"]:
        item = items.get(q["question_id"], {})
        question = item.get("question", "")
        rec = q.get("recall_at", {}).get("5", 0.0)
        rec_relaxed = q.get("recall_at_relaxed", {}).get("5", rec)
        mrr = q.get("reciprocal_rank", 0.0)
        mrr_relaxed = q.get("reciprocal_rank_relaxed", mrr)
        for bucket, key in (
            (by_company, company_of(question)),
            (by_doc_type, doc_type_of(question)),
        ):
            agg = bucket.setdefault(
                key,
                {
                    "n": 0,
                    "recall@5": 0.0, "recall@5_relaxed": 0.0,
                    "mrr": 0.0, "mrr_relaxed": 0.0,
                },
            )
            agg["n"] += 1
            agg["recall@5"] += rec
            agg["recall@5_relaxed"] += rec_relaxed
            agg["mrr"] += mrr
            agg["mrr_relaxed"] += mrr_relaxed
    for agg in list(by_company.values()) + list(by_doc_type.values()):
        n = agg["n"] or 1
        for metric in ("recall@5", "recall@5_relaxed", "mrr", "mrr_relaxed"):
            agg[metric] = round(agg[metric] / n, 4)

    result["by_company"] = by_company
    result["by_doc_type"] = by_doc_type

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = f"_focusw{focus_w:g}"
    if page_boost != 3.0:
        suffix += f"_pb{page_boost:g}"
    if not page_hint:
        suffix += "_nopagehint"
    if recall_k != int(get_settings().dense_top_n):
        suffix += f"_recallk{recall_k}"
    if table_boost != 3.0:
        suffix += f"_tb{table_boost:g}"
    if rewrite and diagnose:
        out_name = f"report_eval_{dataset_version}_rewrite_diagnosed{suffix}.json"
    elif rewrite:
        out_name = f"report_eval_{dataset_version}_rewrite{suffix}.json"
    elif diagnose:
        out_name = f"report_eval_{dataset_version}_diagnosed{suffix}.json"
    else:
        out_name = f"report_eval_{dataset_version}{suffix}.json"
    out = RUNS_DIR / out_name
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": out_name,
        "use_query_rewrite": result["use_query_rewrite"],
        "use_page_hint": result.get("use_page_hint", False),
        "page_boost": page_boost,
        "diagnosis_enabled": result["diagnosis_enabled"],
        "diagnosis_summary": result["diagnosis_summary"],
        "dataset_version": result["dataset_version"],
        "sample_size": result["sample_size"],
        "scores": result["scores"],
        "by_company": by_company,
        "by_doc_type": by_doc_type,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
