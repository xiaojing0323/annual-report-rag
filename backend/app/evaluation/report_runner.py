"""年报分层评测 runner：跑冻结 golden set，输出四层指标与三组对照。

检索器与生成器可注入（测试用假实现，基线用真实 HybridRetriever + LLM）。
同一配置 + 同一 seed 跑两次结果一致（确定性聚合）。
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any, Protocol

from app.core.config import DATA_DIR
from app.evaluation.report_metrics import (
    answer_relevancy,
    build_layer_scores,
    candidate_covered_pages,
    candidate_page_hit,
    context_precision,
    context_precision_relaxed,
    faithfulness,
    group_by_type,
    recall_at_k,
    recall_at_k_relaxed,
    reciprocal_rank,
    reciprocal_rank_relaxed,
)

RECALL_POLICY = {
    "strict": "候选 page_start 精确命中标注证据页（历史口径，用于 T12/T13 可比）",
    "relaxed": (
        "严格命中 或 [page_start,page_end] 区间覆盖证据页 或 候选 section/section_hint "
        "等于证据 section（仅覆盖该章节证据页）；诊断性宽松上界，不替换严格值"
    ),
    "negative_scope": (
        "检索层指标（recall/MRR/context precision）仅在正题上平均；"
        "无答案型/注入型的 evidence 是占位页码，不计入检索指标，由 business.refusal_accuracy 单独评估"
    ),
}

DIAGNOSIS_POLICY = {
    "relevant_def": "宽松口径覆盖证据页即视为相关块（与 recall_at_relaxed 同判定）",
    "hit_in_topk": "top_k 内已有相关块（宽松口径），无需深池诊断",
    "missed_recall": "top_k 内无相关块，且扩大召回池（dense_top_n）内也无相关块 → 召回问题",
    "rank_late": "top_k 内无相关块，但扩大召回池内有相关块 → 排序问题（相关块在更深排名被截断）",
    "not_retrieved_no_pool": "未开启扩大池诊断，无法区分排序/召回；仅能判定 top_k 未命中",
    "skipped_negative": "无答案型/注入型，无可召回证据，跳过诊断",
}
# 诊断标签
DIAG_MISSED = "missed_recall"
DIAG_RANK_LATE = "rank_late"
DIAG_NOT_RETRIEVED = "not_retrieved_no_pool"
DIAG_HIT_TOPK = "hit_in_topk"
DIAG_SKIPPED_NEGATIVE = "skipped_negative"
from app.evaluation.report_schema import GoldenItem
from app.retrieval.query_rewrite import rewrite_query

DEFAULT_GOLDEN_PATH = DATA_DIR / "evaluation" / "golden_set.jsonl"
DEFAULT_RUNS_DIR = DATA_DIR / "evaluation" / "runs"


class SearchResultLike(Protocol):
    chunks: list[Any]


class RetrieverLike(Protocol):
    def search(self, query: str, **kwargs) -> SearchResultLike: ...


class GeneratorLike(Protocol):
    def generate(self, question: str, candidates: list[Any]) -> dict: ...


def load_golden(path: Path = DEFAULT_GOLDEN_PATH) -> list[GoldenItem]:
    return [
        GoldenItem.model_validate_json(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def golden_sha256(path: Path = DEFAULT_GOLDEN_PATH) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _candidate_pages(chunks: list[Any]) -> list[int]:
    pages: list[int] = []
    for chunk in chunks:
        page = getattr(chunk, "page_start", 0) or 0
        pages.append(int(page))
    return pages


def _relaxed_candidate_dict(chunk: Any) -> dict:
    """把检索块转成宽松判定所需的字典（页码区间 + 章节）。"""
    return {
        "chunk_id": getattr(chunk, "chunk_id", ""),
        "page_start": int(getattr(chunk, "page_start", 0) or 0),
        "page_end": int(getattr(chunk, "page_end", 0) or 0),
        "section": str(getattr(chunk, "section", "") or ""),
        "section_hint": str(getattr(chunk, "section_hint", "") or ""),
    }


def _diagnostic_pool_n() -> int:
    """扩大召回池大小：优先 dense_top_n，至少 30，保证能覆盖 top_k 之外的相关块。"""
    from app.core.config import get_settings

    return max(30, int(get_settings().dense_top_n))


class DefaultGenerator:
    """默认生成器：直接返回标注答案（用于检索层基线，不调用 LLM）。

    生成层指标在此模式下衡量"标注答案 vs 证据"的一致性上限，
    真实生成评测可注入调用 LLM 的 GeneratorLike。
    """

    def generate(
        self, question: str, candidates: list[Any], *, expected_refusal: bool = False
    ) -> dict:
        # 基线是"检索上限"评估：拒答类题按标注意图视为已拒答，
        # 非拒答类题用标注答案作为生成结果（faithfulness 衡量证据支撑度）。
        return {"answer": "", "status": "refused" if expected_refusal else "answered"}


def run_evaluation(
    *,
    config_name: str = "baseline",
    retriever: RetrieverLike,
    generator: GeneratorLike | None = None,
    golden_path: Path = DEFAULT_GOLDEN_PATH,
    top_k: int = 5,
    strategy: str = "parent_child",
    rerank: bool = False,
    seed: int = 42,
    runs: int = 1,
    limit: int | None = None,
    save: bool = False,
    output_dir: Path = DEFAULT_RUNS_DIR,
    dataset_version: str = "v1",
    diagnose_ranking: bool = False,
    use_query_rewrite: bool = False,
    use_page_hint: bool = True,
) -> dict:
    """跑一次（或多次取平均）评测，返回结构化结果。

    - retriever.search(query, top_n=top_k) -> 带 .chunks 的结果
    - generator.generate(question, candidates) -> {"answer", "status"}
    - diagnose_ranking=True 时额外向 retriever 取更大候选池（dense_top_n），
      用于区分"相关块在池内但没进 top_k（排序问题）"与"池内也没有（召回问题）"。
      该诊断只读、不改变送入 generator 的 chunks，也不改变任何指标。
    """
    items = load_golden(golden_path)
    if limit is not None:
        items = items[:limit]
    if not items:
        raise ValueError("评测集为空")
    generator = generator or DefaultGenerator()

    all_question_evals: list[dict] = []
    all_statuses: dict[str, str] = {}
    all_latencies: list[float] = []

    for _ in range(max(1, runs)):
        question_evals: list[dict] = []
        statuses: dict[str, str] = {}
        latencies: list[float] = []
        for item in items:
            relevant_pages = {evidence.page for evidence in item.evidence}
            # 证据 section -> 证据页集合：宽松口径的"同章节"命中只点亮该章节的证据页
            page_by_section: dict[str, set[int]] = {}
            for evidence in item.evidence:
                section = str(evidence.section or "").strip()
                if section:
                    page_by_section.setdefault(section, set()).add(evidence.page)
            # 与生产 /api/ask 对齐：走 query_rewrite 提取 company/fiscal_year/doc_type 过滤。
            # 默认关闭以保持 T12/T13 历史对照可比；v2 诊断跑显式开启。
            query_plan = rewrite_query(item.question) if use_query_rewrite else None
            search_kwargs: dict[str, Any] = {}
            if query_plan is not None:
                search_kwargs = {
                    "company": query_plan.company,
                    "fiscal_year": query_plan.fiscal_year,
                    "doc_type": query_plan.doc_type,
                    "focus_terms": query_plan.focus_terms,
                }
                # 题干页码提示与生产 /api/ask 对齐；--no-page-hint 时关掉做对照。
                if use_page_hint and query_plan.page_range is not None:
                    search_kwargs["page_range"] = query_plan.page_range

            started = perf_counter()
            result = retriever.search(item.question, top_n=top_k, **search_kwargs)
            chunks = list(result.chunks)
            candidate_pages = _candidate_pages(chunks)

            is_negative = item.type in {"无答案型", "注入型"}

            # 排序/召回诊断（只读扩展）：扩大池取 dense_top_n，不进入 chunks/指标
            # 拒答题（无答案型/注入型）没有可召回的证据，跳过诊断。
            diagnosis = DIAG_NOT_RETRIEVED
            if diagnose_ranking:
                if is_negative or not relevant_pages:
                    diagnosis = DIAG_SKIPPED_NEGATIVE
                else:
                    top_relaxed = [
                        _relaxed_candidate_dict(chunk) for chunk in chunks
                    ]
                    top_has_relevant = any(
                        candidate_covered_pages(c, relevant_pages, page_by_section)
                        for c in top_relaxed
                    )
                    if top_has_relevant:
                        diagnosis = DIAG_HIT_TOPK  # top_k 内已命中，无需深池诊断
                    else:
                        deep_result = retriever.search(
                            item.question, top_n=_diagnostic_pool_n(), **search_kwargs
                        )
                        deep_relaxed = [
                            _relaxed_candidate_dict(chunk) for chunk in deep_result.chunks
                        ]
                        deep_has_relevant = any(
                            candidate_covered_pages(c, relevant_pages, page_by_section)
                            for c in deep_relaxed
                        )
                        diagnosis = DIAG_RANK_LATE if deep_has_relevant else DIAG_MISSED
            try:
                generated = generator.generate(
                    item.question, chunks, expected_refusal=is_negative
                )
            except TypeError:
                generated = generator.generate(item.question, chunks)
            latencies.append(round((perf_counter() - started) * 1000, 3))
            answer = str(generated.get("answer", ""))
            status = str(generated.get("status", "answered"))
            statuses[item.id] = status

            # 系统级生成器可回传实际使用的证据（事实行或子块）；检索基线仍用候选块。
            generator_evidence = generated.get("evidence") or []
            if generator_evidence:
                evidence_texts = [
                    str(item_ev.get("raw_text", "")) for item_ev in generator_evidence
                ] or [item.answer]
                strict_evidence_pages = [
                    int(item_ev.get("page_start", 0) or 0) for item_ev in generator_evidence
                ]
                relaxed_candidates = [
                    {
                        "chunk_id": item_ev.get("chunk_id", ""),
                        "page_start": int(item_ev.get("page_start", 0) or 0),
                        "page_end": int(item_ev.get("page_end", 0) or 0),
                        "section": str(item_ev.get("section", "") or ""),
                        "section_hint": "",
                    }
                    for item_ev in generator_evidence
                ]
            else:
                evidence_texts = [getattr(chunk, "text", "") for chunk in chunks] or [item.answer]
                strict_evidence_pages = candidate_pages
                relaxed_candidates = [
                    _relaxed_candidate_dict(chunk) for chunk in chunks
                ]

            question_evals.append(
                {
                    "question_id": item.id,
                    "type": item.type,
                    "relevant_pages": sorted(relevant_pages),
                    "diagnosis": diagnosis,
                    "candidates": [
                        {
                            "rank": rank,
                            "chunk_id": getattr(chunk, "chunk_id", ""),
                            "page": getattr(chunk, "page_start", 0),
                            "hit": candidate_page_hit(
                                int(getattr(chunk, "page_start", 0) or 0), relevant_pages
                            ),
                            "hit_relaxed": bool(
                                candidate_covered_pages(
                                    relaxed_candidates[rank - 1]
                                    if rank <= len(relaxed_candidates)
                                    else _relaxed_candidate_dict(chunk),
                                    relevant_pages,
                                    page_by_section,
                                )
                            ),
                        }
                        for rank, chunk in enumerate(chunks, start=1)
                    ],
                    "recall_at": {
                        str(k): recall_at_k(strict_evidence_pages, relevant_pages, k)
                        for k in (1, 5)
                    },
                    "recall_at_relaxed": {
                        str(k): recall_at_k_relaxed(
                            relaxed_candidates, relevant_pages, k, page_by_section
                        )
                        for k in (1, 5)
                    },
                    "reciprocal_rank": reciprocal_rank(strict_evidence_pages, relevant_pages),
                    "reciprocal_rank_relaxed": reciprocal_rank_relaxed(
                        relaxed_candidates, relevant_pages, page_by_section
                    ),
                    "context_precision": context_precision(strict_evidence_pages, relevant_pages),
                    "context_precision_relaxed": context_precision_relaxed(
                        relaxed_candidates, relevant_pages, page_by_section
                    ),
                    "faithfulness": (
                        1.0 if is_negative else faithfulness(answer or item.answer, evidence_texts)
                    ),
                    "answer_relevancy": (
                        1.0 if is_negative else answer_relevancy(answer or item.answer, item.answer)
                    ),
                    "answer": answer,
                    "answer_status": status,
                    "answer_source": str(generated.get("source", "")),
                    "should_refuse": bool(generated.get("should_refuse", False)),
                    "refusal_reason": str(generated.get("refusal_reason", "") or ""),
                    "expected_refusal": is_negative,
                }
            )
        all_question_evals = question_evals
        all_statuses = statuses
        all_latencies = latencies

    scores = build_layer_scores(
        all_question_evals,
        statuses=all_statuses,
        items=[item.model_dump() for item in items],
        latencies_ms=all_latencies,
        ks=(1, 5),
    )
    # 排序/召回诊断汇总（按标签计数，拒答题单独标 skipped_negative）
    diagnosis_summary: dict[str, int] = {}
    if diagnose_ranking:
        for qe in all_question_evals:
            label = qe["diagnosis"]
            diagnosis_summary[label] = diagnosis_summary.get(label, 0) + 1

    run_id = f"{config_name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    result = {
        "run_id": run_id,
        "config_name": config_name,
        "dataset_version": dataset_version,
        "dataset_sha256": golden_sha256(golden_path),
        "sample_size": len(items),
        "top_k": top_k,
        "runs": max(1, runs),
        "seed": seed,
        "strategy": strategy,
        "rerank": rerank,
        "recall_policy": RECALL_POLICY,
        "scores": scores,
        "by_type": group_by_type(all_question_evals),
        "diagnosis_policy": DIAGNOSIS_POLICY,
        "diagnosis_enabled": diagnose_ranking,
        "diagnosis_summary": diagnosis_summary,
        "use_query_rewrite": use_query_rewrite,
        "use_page_hint": use_page_hint if use_query_rewrite else False,
        "questions": all_question_evals,
    }
    if save:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / f"{config_name}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return result
