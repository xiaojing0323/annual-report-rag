"""从 v3 系统级评测报告导出 badcase_set.jsonl。

先运行 scripts/run_system_eval.py 产出 system_eval_v3.json。
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "data" / "evaluation" / "runs" / "system_eval_v3.json"
GOLDEN = ROOT / "data" / "evaluation" / "golden_set_v3.jsonl"
OUT = ROOT / "badcase_set.jsonl"


def tokens(text: str) -> set[str]:
    amounts = re.findall(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text)
    pcts = [
        f"{float(value.rstrip('%')):.2f}%"
        for value in re.findall(r"-?\d+(?:\.\d+)?%", text)
    ]
    return set(amounts) | set(pcts)


def main() -> None:
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    golden = {
        json.loads(line)["id"]: json.loads(line)
        for line in GOLDEN.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    rows: list[dict] = []
    for question in report["questions"]:
        item = golden[question["question_id"]]
        if question["expected_refusal"]:
            if question["answer_status"] == "refused":
                continue
            reasons = ["EXPECTED_REFUSAL_FAILED"]
        else:
            if tokens(item["answer"]).issubset(tokens(question.get("answer", ""))):
                continue
            reasons = []
            if question["answer_status"] == "refused":
                reasons.append("POSITIVE_REFUSED")
            else:
                reasons.append("GOLD_TOKENS_MISMATCH")
        rows.append({
            "id": item["id"],
            "question": item["question"],
            "type": item["type"],
            "expected_answer": item["answer"],
            "actual_answer": question.get("answer", ""),
            "answer_status": question["answer_status"],
            "answer_source": question["answer_source"],
            "refusal_reason": question.get("refusal_reason", ""),
            "expected_refusal": question["expected_refusal"],
            "failure_reasons": reasons,
            "answer_relevancy": question["answer_relevancy"],
            "faithfulness": question["faithfulness"],
            "recall_at_5_relaxed": question["recall_at_relaxed"]["5"],
            "source_run_id": report["run_id"],
            "dataset_sha256": report["dataset_sha256"],
            "criteria": (
                "系统级口径：拒答题必须实际拒答；正题 gold 金额/百分比 token 必须全部出现在答案中"
            ),
        })
    OUT.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    print(f"badcases={len(rows)} output={OUT}")
    for row in rows:
        print(row["id"], row["type"], row["failure_reasons"], row["question"][:52])


if __name__ == "__main__":
    main()
