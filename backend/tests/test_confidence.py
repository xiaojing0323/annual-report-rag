from app.retrieval.confidence import (
    DEFAULT_REFUSE_THRESHOLD,
    evaluate_confidence,
    evidence_coverage,
)


def test_relevant_query_high_confidence():
    query = "宁德时代 2025 固定资产"
    signal = evaluate_confidence(
        query,
        top1_score=0.82,
        candidate_texts=["固定资产 146,400,592 千元 合并资产负债表"],
    )
    assert signal.confidence >= DEFAULT_REFUSE_THRESHOLD
    assert not signal.should_refuse
    assert signal.reason == "证据充分"
    assert "固定资产" in signal.matched_terms


def test_irrelevant_query_refused():
    signal = evaluate_confidence(
        "今天天气怎么样",
        top1_score=0.42,
        candidate_texts=["合并资产负债表 货币资金 千元"],
    )
    assert signal.should_refuse
    assert signal.confidence < DEFAULT_REFUSE_THRESHOLD
    assert signal.coverage == 0.0
    assert signal.reason == "证据覆盖度为 0"


def test_low_top1_refused():
    signal = evaluate_confidence(
        "固定资产",
        top1_score=0.1,
        candidate_texts=["固定资产 千元"],
    )
    assert signal.score_component == 0.0
    assert signal.should_refuse
    assert signal.reason == "top1 分数过低"


def test_no_evidence_refused():
    signal = evaluate_confidence("营收", top1_score=0.9, candidate_texts=[])
    assert signal.should_refuse
    assert signal.reason == "无检索证据"


def test_intermediate_values_printable():
    signal = evaluate_confidence(
        "比亚迪2024年营收",
        top1_score=0.75,
        candidate_texts=["比亚迪 2024 营业收入 千元"],
    )
    explanation = signal.explain()
    assert "top1_score=" in explanation
    assert "coverage=" in explanation
    assert "score_component=" in explanation
    assert set(signal.as_dict()) >= {
        "confidence", "top1_score", "score_component", "coverage",
        "matched_terms", "should_refuse", "reason",
    }


def test_coverage_math():
    coverage, matched, terms = evidence_coverage(
        "宁德时代 营业收入", ["宁德时代 营业收入 千元"]
    )
    assert coverage == 1.0
    assert set(matched) == set(terms)
