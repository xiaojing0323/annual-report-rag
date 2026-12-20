"""检索置信度：基于 top1 相似度与证据覆盖度，低于阈值触发拒答。

所有中间值（top1 分数、归一化分量、覆盖度、命中词）均写进结果，
便于打印与后续用 golden set 校准阈值。
"""

from dataclasses import dataclass, field

from app.retrieval.bm25 import tokenize

# 保守阈值；W7 用评测集校准。低于该值触发拒答。
DEFAULT_REFUSE_THRESHOLD = 0.35
# 虚词/通用词不纳入覆盖度统计（否则"的""多少"会虚高覆盖率）
STOPWORDS = frozenset(
    {"的", "了", "是", "在", "和", "与", "有", "多少", "怎么", "什么", "请问", "一下", "?","？"}
)
# top1 cosine 分数低于该值视为"几乎无关"
MIN_RELEVANT_SCORE = 0.15


@dataclass
class ConfidenceSignal:
    """一次检索的可解释置信度信号。"""

    top1_score: float
    score_component: float
    coverage: float
    matched_terms: list[str] = field(default_factory=list)
    query_terms: list[str] = field(default_factory=list)
    confidence: float = 0.0
    threshold: float = DEFAULT_REFUSE_THRESHOLD
    should_refuse: bool = True
    reason: str = ""

    def explain(self) -> str:
        return (
            f"confidence={self.confidence:.3f} "
            f"(top1_score={self.top1_score:.3f}, score_component={self.score_component:.3f}, "
            f"coverage={self.coverage:.3f}, matched={self.matched_terms}/{self.query_terms}, "
            f"threshold={self.threshold:.3f}, refuse={self.should_refuse}, reason={self.reason})"
        )

    def as_dict(self) -> dict:
        return {
            "confidence": round(self.confidence, 4),
            "top1_score": round(self.top1_score, 4),
            "score_component": round(self.score_component, 4),
            "coverage": round(self.coverage, 4),
            "matched_terms": self.matched_terms,
            "query_terms": self.query_terms,
            "threshold": self.threshold,
            "should_refuse": self.should_refuse,
            "reason": self.reason,
        }


def query_terms(query: str) -> list[str]:
    """抽取用于覆盖度统计的实词（去停用词、去重、保序）。"""
    seen: set[str] = set()
    terms: list[str] = []
    for token in tokenize(query):
        if token in STOPWORDS or len(token) < 2:
            continue
        if token not in seen:
            seen.add(token)
            terms.append(token)
    return terms


def evidence_coverage(query: str, candidate_texts: list[str]) -> tuple[float, list[str], list[str]]:
    """查询实词在候选文本中的覆盖率。

    返回 (coverage, matched_terms, all_terms)。coverage ∈ [0, 1]；
    无实词时返回 0（无法证明有依据）。
    """
    terms = query_terms(query)
    if not terms:
        return 0.0, [], []
    corpus = "\n".join(candidate_texts or [])
    matched = [term for term in terms if term in corpus]
    return len(matched) / len(terms), matched, terms


def score_component(top1_score: float) -> float:
    """把 top1 cosine 分数映射到 [0, 1]，低于 MIN_RELEVANT_SCORE 直接为 0。"""
    if top1_score <= MIN_RELEVANT_SCORE:
        return 0.0
    return min(1.0, (top1_score - MIN_RELEVANT_SCORE) / (1.0 - MIN_RELEVANT_SCORE))


def evaluate_confidence(
    query: str,
    *,
    top1_score: float,
    candidate_texts: list[str],
    threshold: float = DEFAULT_REFUSE_THRESHOLD,
) -> ConfidenceSignal:
    """计算置信度：0.6 * 分数分量 + 0.4 * 证据覆盖度。

    top1 分数低（几乎无关）或覆盖度为 0（查询词在证据里找不到）都会拉低置信度。
    """
    coverage, matched, terms = evidence_coverage(query, candidate_texts)
    s_component = score_component(float(top1_score))
    confidence = 0.6 * s_component + 0.4 * coverage

    # 硬性否决：任一路触发"几乎无关"即拒答，不允许另一路把它拉高。
    # （无证据 / top1 分数过低 / 证据覆盖度为 0 都属于"没有可靠依据"）
    hard_refuse = (
        not candidate_texts
        or top1_score <= MIN_RELEVANT_SCORE
        or coverage == 0.0
    )
    should_refuse = hard_refuse or confidence < threshold

    if not candidate_texts:
        reason = "无检索证据"
    elif top1_score <= MIN_RELEVANT_SCORE:
        reason = "top1 分数过低"
    elif coverage == 0.0:
        reason = "证据覆盖度为 0"
    elif should_refuse:
        reason = "综合置信度低于阈值"
    else:
        reason = "证据充分"

    return ConfidenceSignal(
        top1_score=float(top1_score),
        score_component=s_component,
        coverage=coverage,
        matched_terms=matched,
        query_terms=terms,
        confidence=confidence,
        threshold=threshold,
        should_refuse=should_refuse,
        reason=reason,
    )
