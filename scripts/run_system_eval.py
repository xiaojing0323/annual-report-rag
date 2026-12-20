"""系统级真实评测：走 /api/ask 编排（事实直答 + RAG + 拒答闸门）。

检索诊断仍由 scripts/run_eval_v2.py 产出，本脚本不覆盖任何检索报告。

用法（backend/ 下）：
    python ../scripts/run_system_eval.py            # 全量 200 题（v3 冻结集）
    python ../scripts/run_system_eval.py --limit 20 # 冒烟

输出：data/evaluation/runs/system_eval_v3.json
"""

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.evaluation.ask_generator import AskGenerator  # noqa: E402
from app.evaluation.report_runner import run_evaluation  # noqa: E402
from app.generation.client import OpenAICompatibleClient  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402

GOLDEN = DATA_DIR / "evaluation" / "golden_set_v3.jsonl"
RUNS = DATA_DIR / "evaluation" / "runs"
OUT = RUNS / "system_eval_v3.json"


def _amount_tokens(text: str) -> set[str]:
    amounts = re.findall(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text)
    pcts = [
        f"{float(value.rstrip('%')):.2f}%"
        for value in re.findall(r"-?\d+(?:\.\d+)?%", text)
    ]
    return set(amounts) | set(pcts)


def main() -> None:
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])

    retriever = HybridRetriever(QdrantStore(), get_embedder())
    retriever.build_bm25()
    llm = OpenAICompatibleClient()
    generator = AskGenerator(retriever=retriever, llm=llm)

    result = run_evaluation(
        config_name="system-v3",
        retriever=retriever,
        generator=generator,
        golden_path=GOLDEN,
        top_k=5,
        strategy="parent_child",
        dataset_version="v3",
        use_query_rewrite=True,
        use_page_hint=True,
        diagnose_ranking=False,  # 排序诊断由检索报告负责
        limit=limit,
        save=False,
    )
    result["answer_source_counts"] = dict(
        Counter(q["answer_source"] for q in result["questions"])
    )
    golden = {
        json.loads(line)["id"]: json.loads(line)
        for line in GOLDEN.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    correct: dict[str, list[bool]] = defaultdict(list)
    overall: list[bool] = []
    for question in result["questions"]:
        item = golden[question["question_id"]]
        if question["expected_refusal"]:
            hit = question["answer_status"] == "refused"
        else:
            hit = _amount_tokens(item["answer"]).issubset(
                _amount_tokens(question.get("answer", ""))
            )
        overall.append(hit)
        correct[question["answer_source"] or question["type"]].append(hit)
    result["system_scores"] = {
        "answer_correctness": round(sum(overall) / len(overall), 4) if overall else 0.0,
        "correctness_by_source": {
            key: round(sum(values) / len(values), 4)
            for key, values in sorted(correct.items())
        },
        "correctness_rule": (
            "拒答题要求实际拒答；正题要求 gold 中金额/百分比 token 全部出现在答案中"
        ),
    }
    result["nominal_llm_model"] = llm.model
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        "run_id": result["run_id"],
        "sample_size": result["sample_size"],
        "dataset_sha256": result["dataset_sha256"],
        "scores": result["scores"],
        "system_scores": result["system_scores"],
        "by_type": result["by_type"],
        "answer_source_counts": result["answer_source_counts"],
        "output": str(OUT),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
