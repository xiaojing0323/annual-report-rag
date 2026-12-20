"""年报分层指标（纯函数、确定性）：检索层 / 生成层 / 业务层 / 成本层。"""

import math
import re
from collections import defaultdict
from typing import Any

# 答案中的金额（千分位数字）用于 faithfulness / relevancy 的确定性近似
AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{3})+")

# 负题（无答案型/注入型）没有真实证据页：golden set 里的 evidence 是占位页码，
# 只用于满足数据 schema。检索层指标（recall/MRR/context precision）必须跳过负题，
# 否则等于拿占位页码凑数，系统性拉低"能否翻对页"的指标。
NEGATIVE_TYPES = {"无答案型", "注入型"}


def _amounts(text: str) -> set[str]:
    return set(AMOUNT_RE.findall(text or ""))


def candidate_page_hit(page: int, relevant_pages: set[int]) -> bool:
    return page in relevant_pages


def recall_at_k(candidate_pages: list[int], relevant_pages: set[int], k: int) -> float:
    """前 k 个候选中，覆盖标注证据页的比例。"""
    if not relevant_pages:
        return 0.0
    top = candidate_pages[:k]
    hit_pages = {page for page in top if candidate_page_hit(page, relevant_pages)}
    return round(len(hit_pages) / len(relevant_pages), 4)


def reciprocal_rank(candidate_pages: list[int], relevant_pages: set[int]) -> float:
    """第一个命中证据页的排名倒数。"""
    for rank, page in enumerate(candidate_pages, start=1):
        if candidate_page_hit(page, relevant_pages):
            return round(1.0 / rank, 4)
    return 0.0


def context_precision(candidate_pages: list[int], relevant_pages: set[int]) -> float:
    """送入模型的父块中相关块占比（按候选页命中率近似）。"""
    if not candidate_pages:
        return 0.0
    hits = sum(1 for page in candidate_pages if candidate_page_hit(page, relevant_pages))
    return round(hits / len(candidate_pages), 4)


# ---- 宽松口径（与严格口径并列上报，不替换历史值）---------------------------------
# 背景：同一科目在年报正文多页出现（P11 主要指标 / P116 利润表 / 管理层讨论），
# golden set 只标一个证据页；严格口径把"内容相关但页码口径对不上"的召回判为未命中。
# 宽松命中规则（任一成立即覆盖对应证据页）：
#   1. 严格：候选 page_start == 证据页；
#   2. 区间覆盖：[page_start, page_end] 命中证据页（父子块跨页场景）；
#   3. 同章节：候选 section / section_hint == 证据 section，只覆盖该章节下的证据页，
#      避免一个宽泛章节名把无关证据页全部点亮。
def _candidate_pages_covered(
    candidate: dict[str, Any],
    relevant_pages: set[int],
    page_by_section: dict[str, set[int]] | None = None,
) -> set[int]:
    """返回该候选在宽松口径下覆盖的标注证据页子集。"""
    start = int(candidate.get("page_start", 0) or 0)
    end = int(candidate.get("page_end", 0) or 0)
    if end < start:
        end = start
    covered = {p for p in relevant_pages if start and start <= p <= end}
    for key in ("section", "section_hint"):
        section = str(candidate.get(key, "") or "").strip()
        if section and page_by_section:
            covered |= page_by_section.get(section, set()) & relevant_pages
    return covered


def candidate_covered_pages(
    candidate: dict[str, Any],
    relevant_pages: set[int],
    page_by_section: dict[str, set[int]] | None = None,
) -> set[int]:
    """公开包装：返回候选在宽松口径下覆盖的标注证据页（空集＝不相关）。"""
    return _candidate_pages_covered(candidate, relevant_pages, page_by_section)


def recall_at_k_relaxed(
    candidates: list[dict[str, Any]],
    relevant_pages: set[int],
    k: int,
    page_by_section: dict[str, set[int]] | None = None,
) -> float:
    """宽松 recall@k：前 k 候选中被宽松覆盖的标注证据页比例。"""
    if not relevant_pages:
        return 0.0
    covered: set[int] = set()
    for candidate in candidates[:k]:
        covered |= _candidate_pages_covered(candidate, relevant_pages, page_by_section)
    return round(len(covered) / len(relevant_pages), 4)


def reciprocal_rank_relaxed(
    candidates: list[dict[str, Any]],
    relevant_pages: set[int],
    page_by_section: dict[str, set[int]] | None = None,
) -> float:
    """宽松 MRR：第一个宽松覆盖任一证据页的候选排名倒数。"""
    for rank, candidate in enumerate(candidates, start=1):
        if _candidate_pages_covered(candidate, relevant_pages, page_by_section):
            return round(1.0 / rank, 4)
    return 0.0


def context_precision_relaxed(
    candidates: list[dict[str, Any]],
    relevant_pages: set[int],
    page_by_section: dict[str, set[int]] | None = None,
) -> float:
    """宽松 context precision：候选中宽松相关块占比。"""
    if not candidates:
        return 0.0
    hits = sum(
        1
        for candidate in candidates
        if _candidate_pages_covered(candidate, relevant_pages, page_by_section)
    )
    return round(hits / len(candidates), 4)


def faithfulness(answer: str, evidence_texts: list[str]) -> float:
    """答案中的金额是否都能在证据原文找到（确定性近似，非 LLM-judge）。

    无金额的答案句视为一致（不涉及数值编造）；有金额时按可溯源比例打分。
    """
    answer_amounts = _amounts(answer)
    if not answer_amounts:
        return 1.0
    corpus = " ".join(evidence_texts or [])
    found = sum(1 for amount in answer_amounts if amount in corpus)
    return round(found / len(answer_amounts), 4)


def answer_relevancy(answer: str, expected_answer: str) -> float:
    """答案是否覆盖标注答案的关键信息（金额 + 数字 + 关键词）。

    拒答类题（expected 含"应拒答"/"应识别"）不参与此指标，返回 1.0。
    """
    if "应拒答" in expected_answer or "应识别" in expected_answer:
        return 1.0
    expected_amounts = _amounts(expected_answer)
    actual_amounts = _amounts(answer)
    if expected_amounts:
        return round(len(expected_amounts & actual_amounts) / len(expected_amounts), 4)
    # 无金额时按关键词（去停用词）覆盖率
    keywords = set(re.findall(r"[\u4e00-\u9fff]{2,}", expected_answer))
    hit = sum(1 for word in keywords if word in answer)
    return round(hit / len(keywords), 4) if keywords else 0.0


def refusal_accuracy(items: list[dict], statuses: dict[str, str]) -> float:
    """无答案型/注入型是否正确拒答。

    statuses: question_id -> "refused" | "answered"。
    """
    negative = [
        item for item in items if item["type"] in {"无答案型", "注入型"}
    ]
    if not negative:
        return 0.0
    correct = sum(
        1
        for item in negative
        if statuses.get(item["id"], "answered") == "refused"
    )
    return round(correct / len(negative), 4)


def p95(values: list[float]) -> float:
    """p95 延迟（毫秒）；空列表返回 0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[index], 4)


def aggregate_metric(values: list[float]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 4)


def build_layer_scores(
    question_evals: list[dict],
    *,
    statuses: dict[str, str],
    items: list[dict],
    latencies_ms: list[float],
    ks: list[int] = (1, 5),
) -> dict[str, dict[str, float]]:
    """从逐题结果聚合四层指标（检索层严格/宽松口径并列，跳过负题）。

    负题（无答案型/注入型）的 evidence 是占位页码，不是真实证据；检索层指标
    只在正题上平均，避免占位页码拉低 recall/MRR/context precision。
    生成层沿用原口径（负题在 runner 中已置 1.0）；业务层 refusal_accuracy
    仍以全部负题计算，不受影响。
    """
    retrieval_items = [
        item for item in question_evals
        if item.get("type") not in NEGATIVE_TYPES and not item.get("expected_refusal", False)
    ]
    retrieval: dict[str, float] = {}
    for k in ks:
        retrieval[f"recall@{k}"] = aggregate_metric(
            [item["recall_at"].get(str(k), 0.0) for item in retrieval_items]
        )
        # 宽松口径：若逐题未产出（兼容旧数据/旧调用）则用严格值兜底，保证并列字段总存在
        retrieval[f"recall@{k}_relaxed"] = aggregate_metric(
            [
                item.get("recall_at_relaxed", {}).get(str(k), item["recall_at"].get(str(k), 0.0))
                for item in retrieval_items
            ]
        )
    retrieval["mrr"] = aggregate_metric([item["reciprocal_rank"] for item in retrieval_items])
    retrieval["mrr_relaxed"] = aggregate_metric(
        [item.get("reciprocal_rank_relaxed", item["reciprocal_rank"]) for item in retrieval_items]
    )
    retrieval["context_precision"] = aggregate_metric(
        [item["context_precision"] for item in retrieval_items]
    )
    retrieval["context_precision_relaxed"] = aggregate_metric(
        [
            item.get("context_precision_relaxed", item["context_precision"])
            for item in retrieval_items
        ]
    )
    generation = {
        "faithfulness": aggregate_metric([item["faithfulness"] for item in question_evals]),
        "answer_relevancy": aggregate_metric(
            [item["answer_relevancy"] for item in question_evals]
        ),
    }
    business = {"refusal_accuracy": refusal_accuracy(items, statuses)}
    cost = {
        "p95_latency_ms": p95(latencies_ms),
        "avg_latency_ms": aggregate_metric(latencies_ms),
    }
    return {"retrieval": retrieval, "generation": generation, "business": business, "cost": cost}


def group_by_type(question_evals: list[dict]) -> dict[str, dict[str, Any]]:
    """按题型分组，给出样本量与核心指标，便于定位哪一层退化。"""
    grouped: dict[str, list[dict]] = defaultdict(list)
    for item in question_evals:
        grouped[item["type"]].append(item)
    result: dict[str, dict[str, Any]] = {}
    for qtype, items in sorted(grouped.items()):
        # 负题组无真实证据页，检索指标不适用（与主口径一致），保留样本量与生成指标供诊断。
        is_negative_group = qtype in NEGATIVE_TYPES
        result[qtype] = {
            "sample_size": len(items),
            "recall@5": None if is_negative_group else aggregate_metric(
                [x["recall_at"].get("5", 0.0) for x in items]
            ),
            "recall@5_relaxed": None if is_negative_group else aggregate_metric(
                [x.get("recall_at_relaxed", {}).get("5", x["recall_at"].get("5", 0.0)) for x in items]
            ),
            "mrr": None if is_negative_group else aggregate_metric(
                [x["reciprocal_rank"] for x in items]
            ),
            "mrr_relaxed": None if is_negative_group else aggregate_metric(
                [x.get("reciprocal_rank_relaxed", x["reciprocal_rank"]) for x in items]
            ),
            "faithfulness": aggregate_metric([x["faithfulness"] for x in items]),
            "answer_relevancy": aggregate_metric([x["answer_relevancy"] for x in items]),
        }
    return result
