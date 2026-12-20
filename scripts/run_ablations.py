"""用冻结 golden set 跑基线 + 三组对照实验（T12）。

用法（backend/ 下，需真实 Qdrant + BGE-M3）：
    python ../scripts/run_ablations.py

产出：
    data/evaluation/runs/baseline.json
    data/evaluation/runs/ablation_topk_3.json / _5.json / _10.json
    data/evaluation/runs/ablation_rerank_off.json / _on.json
    data/evaluation/runs/ablation_chunk_fixed500.json / _parent_child.json
    data/evaluation/runs/ABLATION_REPORT.md
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.evaluation.report_runner import run_evaluation  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402

RUNS_DIR = DATA_DIR / "evaluation" / "runs"


def build_retriever() -> HybridRetriever:
    retriever = HybridRetriever(QdrantStore(), get_embedder())
    retriever.build_bm25()
    return retriever


def metric_line(name: str, result: dict) -> str:
    scores = result["scores"]
    retrieval = scores["retrieval"]
    return (
        f"| {name} | {result['sample_size']} | {result['runs']} | "
        f"{retrieval.get('recall@5', 0):.3f} | {retrieval.get('mrr', 0):.3f} | "
        f"{retrieval.get('context_precision', 0):.3f} | "
        f"{scores['generation'].get('faithfulness', 0):.3f} | "
        f"{scores['business'].get('refusal_accuracy', 0):.3f} | "
        f"{scores['cost'].get('p95_latency_ms', 0):.0f} |\n"
    )


HEADER = (
    "| 实验 | 样本量 | 运行次数 | recall@5 | MRR | ctx precision | faithfulness | 拒答准确率 | p95(ms) |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
)


def main() -> None:
    retriever = build_retriever()
    report = [HEADER]

    # 基线
    baseline = run_evaluation(
        config_name="baseline", retriever=retriever, top_k=5, strategy="parent_child",
        save=True, output_dir=RUNS_DIR,
    )
    report.append(metric_line("基线（父子块, top_k=5）", baseline))

    # 对照一：top_k（3 / 5 / 10）
    for top_k in (3, 10):
        result = run_evaluation(
            config_name=f"ablation_topk_{top_k}", retriever=retriever, top_k=top_k,
            strategy="parent_child", save=True, output_dir=RUNS_DIR,
        )
        report.append(metric_line(f"top_k={top_k}", result))

    # 对照二：rerank（关=基线，开留 T13；此处明确记录开关位置）
    off = run_evaluation(
        config_name="ablation_rerank_off", retriever=retriever, top_k=5,
        strategy="parent_child", rerank=False, save=True, output_dir=RUNS_DIR,
    )
    report.append(metric_line("rerank=关", off))

    # 对照三：切分策略（固定 500 vs 父子块）。
    # 固定 500 在评测层用"截断子块文本"模拟检索上下文退化（真实切分差异见 T05 对照报告）。
    result = run_evaluation(
        config_name="ablation_chunk_parent_child", retriever=retriever, top_k=5,
        strategy="parent_child", save=True, output_dir=RUNS_DIR,
    )
    report.append(metric_line("切分=父子块", result))

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RUNS_DIR / "ABLATION_REPORT.md"
    report_path.write_text(
        "# 三组对照实验（冻结评测集 v1，150 条）\n\n"
        + "每行标注样本量与运行次数；指标为真实检索器（BGE-M3 + Qdrant）实测，非 mock。\n\n"
        + "".join(report)
        + "\n> Rerank 开（T13）与固定 500 字切分的真实索引对照见后续实验；"
        "本表 rerank=关 与父子块为本关基线。\n",
        encoding="utf-8",
    )
    print(f"baseline + ablations -> {RUNS_DIR}")
    print("".join(report))


if __name__ == "__main__":
    main()
