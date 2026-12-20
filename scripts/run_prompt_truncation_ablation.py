"""父块截断对照实验：完整父块 vs 子块 vs 表头+子块（扩展验证版）。

走生产检索 + 真实 LLM，对比三种上下文策略的：
  - prompt token（成本/延迟代理）
  - 答案正确性（标注答案数字/单位是否出现）
  - faithfulness（复用评测框架的确定性判定：答案金额能否在送入证据里找到）

用法（backend/ 下，需真实 Qdrant + LLM）：
    python ../scripts/run_prompt_truncation_ablation.py [--limit N] [--full]

  --full：跑全部正题（事实型/数值型/跨页型，约 150 题）
  默认：取 12 道有数字答案的题（快速验证）
输出：data/reports/prompt_truncation_ablation.json（--full 写 ..._full.json）
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.api.ask import _build_evidence  # noqa: E402
from app.core.config import DATA_DIR  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.evaluation.report_metrics import faithfulness  # noqa: E402
from app.generation.client import OpenAICompatibleClient  # noqa: E402
from app.generation.report_schema import ReportEvidence  # noqa: E402
from app.generation.report_service import build_report_messages  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.retrieval.hybrid import HybridRetriever  # noqa: E402
from app.retrieval.query_rewrite import rewrite_query  # noqa: E402

GOLDEN_PATH = DATA_DIR / "evaluation" / "golden_set_v2.jsonl"
OUT_DIR = DATA_DIR / "reports"
NUM_RE = re.compile(r"\d{1,3}(?:,\d{3})+|\d+\.\d+|\d+")
STRATEGIES = ("full_parent", "sub_only", "header_plus_sub", "adaptive")
POSITIVE_TYPES = ("事实型", "数值型", "跨页型")
# 自适应：子块含千分位金额或与焦点词相关时用子块，否则回退父块（防表头块丢信息）
AMOUNT_PATTERN = re.compile(r"\d{1,3}(?:,\d{3})+")


def load_items(full: bool, limit: int) -> list[dict]:
    items = [
        json.loads(line)
        for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    picked = [it for it in items if it["type"] in POSITIVE_TYPES]
    if full:
        return picked
    # 默认：有数字答案的题，宁德/比亚迪交替，取 limit
    num = [it for it in picked if NUM_RE.search(it.get("answer", ""))]
    catl = [it for it in num if "宁德" in it["question"]]
    byd = [it for it in num if "宁德" not in it["question"]]
    out = []
    for pair in zip(catl, byd):
        out.extend(pair)
    return out[:limit]


def header_of(parent_text: str) -> str:
    return parent_text[:80].strip()


def make_evidence(chunks, strategy: str, focus_terms: list[str] | None = None) -> list[ReportEvidence]:
    base = _build_evidence(chunks)
    if strategy == "full_parent":
        return base
    for ev, chunk in zip(base, chunks):
        parent_text = str((getattr(chunk, "parent", {}) or {}).get("raw_text", "") or "")
        sub = str(getattr(chunk, "text", "") or "")
        if strategy == "sub_only":
            ev.raw_text = sub if sub else parent_text[:200]
        elif strategy == "header_plus_sub":
            header = header_of(parent_text)
            ev.raw_text = f"{header}\n{sub}" if sub else parent_text[:200]
        elif strategy == "adaptive":
            # 子块含金额 或 命中焦点词 → 用子块（信息足）；否则回退父块（防表头块丢信息）
            informative = bool(AMOUNT_PATTERN.search(sub)) or any(
                t and t in sub for t in (focus_terms or [])
            )
            ev.raw_text = sub if informative else (parent_text or sub)
    return base


def answer_correct(llm_answer: str, gold_answer: str) -> bool:
    norm = lambda s: {n.replace(",", "") for n in NUM_RE.findall(s)}
    gold_nums = norm(gold_answer)
    if not gold_nums:
        return False
    return bool(norm(llm_answer) & gold_nums)


def unit_ok(llm_answer: str, gold_answer: str) -> bool:
    if "千元" in gold_answer:
        return "千元" in llm_answer
    if "元" in gold_answer:
        return not ("千元" in llm_answer)
    return True


def extract_answer_text(llm_json: str) -> str:
    """从 LLM 的 JSON 回答里提取句子文本（用于 faithfulness）。"""
    try:
        data = json.loads(llm_json)
        return " ".join(
            str(s.get("text", "")) for s in data.get("sentences", [])
        )
    except (ValueError, AttributeError, TypeError):
        return llm_json  # 解析失败时退化为原文（faithfulness 仍安全：只匹配千分位金额）


def main() -> None:
    full = "--full" in sys.argv
    limit = 12
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    items = load_items(full, limit)
    retriever = HybridRetriever(QdrantStore(), get_embedder())
    retriever.build_bm25()
    llm = OpenAICompatibleClient()

    results: list[dict] = []
    for item in items:
        q = item["question"]
        plan = rewrite_query(q)
        res = retriever.search(
            q, top_n=5, company=plan.company, fiscal_year=plan.fiscal_year,
            doc_type=plan.doc_type, focus_terms=plan.focus_terms,
        )
        chunks = list(res.chunks)
        has_gold_number = bool(NUM_RE.search(item.get("answer", "")))
        row = {
            "id": item["id"], "type": item["type"], "question": q[:50],
            "gold": item["answer"], "has_gold_number": has_gold_number,
            "strategies": {},
        }
        for strategy in STRATEGIES:
            evidence = make_evidence(chunks, strategy, plan.focus_terms)
            messages = build_report_messages(q, evidence)
            prompt = messages[0]["content"] + messages[1]["content"]
            try:
                answer = llm.complete(messages)
            except Exception as exc:
                answer = f"[LLM_ERROR] {type(exc).__name__}"
            ans_text = extract_answer_text(answer)
            corpus = [str(ev.raw_text) for ev in evidence]
            row["strategies"][strategy] = {
                "prompt_tokens": getattr(llm.last_usage, "prompt_tokens", 0),
                "prompt_chars": len(prompt),
                "answer": answer[:300],
                "faithfulness": faithfulness(ans_text, corpus),
                "correct": answer_correct(answer, item["answer"]) if has_gold_number else None,
                "unit_ok": unit_ok(answer, item["answer"]) if has_gold_number else None,
            }
        results.append(row)
        print(f"done {item['id']} ({len(results)}/{len(items)})", flush=True)

    summary = {}
    for strategy in STRATEGIES:
        toks = [r["strategies"][strategy]["prompt_tokens"] for r in results]
        fids = [r["strategies"][strategy]["faithfulness"] for r in results]
        num_rows = [r for r in results if r["has_gold_number"]]
        corr = sum(1 for r in num_rows if r["strategies"][strategy]["correct"])
        uok = sum(1 for r in num_rows if r["strategies"][strategy]["unit_ok"])
        summary[strategy] = {
            "n": len(results),
            "avg_prompt_tokens": round(sum(toks) / len(toks), 1) if toks else 0,
            "avg_faithfulness": round(sum(fids) / len(fids), 4) if fids else 0,
            "numeric_n": len(num_rows),
            "correct": corr,
            "accuracy": round(corr / len(num_rows), 4) if num_rows else 0,
            "unit_ok": uok,
            "unit_accuracy": round(uok / len(num_rows), 4) if num_rows else 0,
        }

    out_path = OUT_DIR / ("prompt_truncation_ablation_full.json" if full else "prompt_truncation_ablation.json")
    payload = {
        "source": "真实 Qdrant + 真实 LLM（OpenAICompatibleClient）",
        "model": getattr(llm, "model", "unknown"),
        "mode": "full" if full else "numeric_sample",
        "sample_size": len(results),
        "strategies": STRATEGIES,
        "summary": summary,
        "records": results,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"summary": summary, "output": str(out_path)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
