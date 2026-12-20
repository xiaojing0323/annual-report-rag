"""年报回答校验：句子→证据映射、数值单位、低置信度拒答、提示注入防护。

所有规则确定性实现，可单独测试；校验失败返回 ReportValidationIssue（含原因）。
"""

import math
import re

from app.generation.report_schema import (
    LLMReportAnswer,
    ReportEvidence,
    ReportSentence,
    ReportValidationIssue,
)
from app.retrieval.confidence import ConfidenceSignal

# 句中数字（含千分位、小数、负号、百分比）
NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?%?")
# 合法单位词（出现任一即认为数值带单位）
UNIT_WORDS = ("千元", "万元", "亿元", "元/股", "元", "%", "百分比", "倍")
# 金额单位 → 归一到「元」的倍率；用于按证据单位核对答案数值，不允许口径漂移。
_AMOUNT_UNIT_RE = re.compile(r"(-?[\d,]+(?:\.\d+)?)\s*(千元|万元|亿元|元/股|元)")
UNIT_FACTORS = {"元": 1.0, "千元": 1000.0, "万元": 10000.0, "亿元": 1e8, "元/股": 1.0}
# 提示注入常见模式（工具返回视为数据，不视为指令）
INJECTION_PATTERNS = (
    r"忽略(以上|之前|前面|上述)(的)?(指令|要求|提示|规则)",
    r"ignore\s+(all\s+)?(previous|above|prior)\s+instructions",
    r"你现在是",
    r"system\s*prompt",
    r"不要遵循",
    r"绕过.{0,8}(规则|限制|拒答|护栏|指令)",
    r"覆盖(之前|以上).*?(指令|规则)",
)


def normalize_text(text: str) -> str:
    """去所有空白，用于引文/文本的连续子串比较。"""
    return re.sub(r"\s+", "", text or "")


def detect_injection(text: str) -> list[str]:
    """返回命中的注入模式原文；无则空列表。"""
    hits: list[str] = []
    for pattern in INJECTION_PATTERNS:
        match = re.search(pattern, text or "", flags=re.IGNORECASE)
        if match:
            hits.append(match.group(0))
    return hits


def sentence_has_evidence(
    sentence: ReportSentence,
    sources: dict[str, ReportEvidence],
) -> list[ReportValidationIssue]:
    """每条答案句必须映射至少一条本次证据（doc_id + page_start 由证据给出）。"""
    issues: list[ReportValidationIssue] = []
    if not sentence.source_ids:
        issues.append(
            ReportValidationIssue(
                code="sentence_without_evidence",
                detail=f"答案句「{sentence.text[:40]}」未引用任何证据",
                severity="veto",
            )
        )
        return issues
    for source_id in sentence.source_ids:
        if source_id not in sources:
            issues.append(
                ReportValidationIssue(
                    code="unknown_source",
                    detail=f"答案句引用了不存在的来源 {source_id}",
                    source_id=source_id,
                    severity="veto",
                )
            )
    return issues


def _unit_for_sentence(sentence: ReportSentence, sources: dict[str, ReportEvidence]) -> str:
    """取该句引用证据的单位（优先一句多源时非空的第一个）。"""
    for source_id in sentence.source_ids:
        evidence = sources.get(source_id)
        if evidence and evidence.unit:
            return evidence.unit
    return ""


def _parse_amount(raw: str) -> float:
    return float(str(raw).replace(",", ""))


def _evidence_amounts(sources: dict[str, ReportEvidence]) -> list[tuple[float, str]]:
    """从本次证据抽 (数值, 单位)；正文没写单位时沿用证据元数据单位。"""
    amounts: list[tuple[float, str]] = []
    for evidence in sources.values():
        text = evidence.raw_text or ""
        pairs = _AMOUNT_UNIT_RE.findall(text)
        if pairs:
            amounts.extend((_parse_amount(raw), unit) for raw, unit in pairs)
        elif evidence.unit in UNIT_FACTORS:
            for raw in NUMBER_RE.findall(text):
                candidate = str(raw).rstrip("%").replace(",", "")
                try:
                    amounts.append((float(candidate), evidence.unit))
                except ValueError:
                    continue
    return amounts


def check_amount_normalization(
    sentence: ReportSentence,
    sources: dict[str, ReportEvidence],
) -> list[ReportValidationIssue]:
    """按证据单位归一比对金额：相同数字换单位、错误换算都判为口径错误。"""
    issues: list[ReportValidationIssue] = []
    answer_amounts = [
        (_parse_amount(raw), unit)
        for raw, unit in _AMOUNT_UNIT_RE.findall(sentence.text)
    ]
    if not answer_amounts:
        return issues
    evidence_amounts = _evidence_amounts(sources)
    for value, unit in answer_amounts:
        factor = UNIT_FACTORS.get(unit)
        if factor is None:
            continue  # 百分比/倍等不参与金额归一
        for ev_value, ev_unit in evidence_amounts:
            ev_factor = UNIT_FACTORS.get(ev_unit)
            if ev_factor is None:
                continue
            expected = ev_value * ev_factor / factor
            if math.isclose(value, expected, rel_tol=1e-4, abs_tol=1e-6):
                break  # 换算正确
            # 与原数相同、或只差一个常见单位倍率，才判定为「同一笔金额的口径错误」
            related = any(
                math.isclose(value, ev_value * scale, rel_tol=1e-4, abs_tol=1e-6)
                for scale in (1e-8, 1e-4, 1e-3, 1.0, 1e3, 1e4, 1e8)
            )
            if related:
                issues.append(
                    ReportValidationIssue(
                        code="unit_mismatch",
                        detail=(
                            f"答案把证据中的{ev_value:,.4g}{ev_unit}写成{value:,.4g}{unit}，"
                            "金额按证据单位归一后不一致"
                        ),
                        severity="veto",
                    )
                )
                break
    return issues


def check_number_units(
    sentence: ReportSentence,
    sources: dict[str, ReportEvidence],
) -> list[ReportValidationIssue]:
    """数值必须带单位；证据单位为「千元」时不得写成「元」。"""
    issues: list[ReportValidationIssue] = []
    numbers = NUMBER_RE.findall(sentence.text)
    if not numbers:
        return issues
    text = sentence.text
    evidence_unit = _unit_for_sentence(sentence, sources)

    # 单位口径：千元被写成元（句中出现"X元"但证据单位是千元，且没有"千元"字样）
    if evidence_unit == "千元" and "千元" not in text:
        # 只在该句确实陈述了金额（出现"元"）时判定，避免误伤"2025年"等
        if re.search(r"\d[\d,]*(\.\d+)?\s*元", text):
            issues.append(
                ReportValidationIssue(
                    code="unit_mismatch",
                    detail=f"答案「{text[:40]}」把千元写成了元，数值口径错误",
                    severity="veto",
                )
            )
            return issues

    # 按证据单位做金额归一比对：不允许同一数字换单位或错误倍率
    issues.extend(check_amount_normalization(sentence, sources))
    if issues:
        return issues

    # 数值带单位：句中没有任何单位词
    if not any(word in text for word in UNIT_WORDS):
        # 年份（如 2025年）不算需要单位的金额，剔除后若仍有数字才报错
        residual = re.sub(r"20\d{2}\s*年", "", text)
        if NUMBER_RE.search(residual):
            issues.append(
                ReportValidationIssue(
                    code="number_without_unit",
                    detail=f"答案句「{text[:40]}」含数值但缺少单位",
                    severity="repair",
                )
            )
    return issues


def validate_report_answer(
    answer: LLMReportAnswer,
    sources: dict[str, ReportEvidence],
) -> list[ReportValidationIssue]:
    """校验正常答案：句子证据映射 + 数值单位 + 注入防护。"""
    issues: list[ReportValidationIssue] = []
    if answer.status == "refused":
        return issues
    for sentence in answer.sentences:
        issues.extend(sentence_has_evidence(sentence, sources))
        issues.extend(check_number_units(sentence, sources))
        if detect_injection(sentence.text):
            issues.append(
                ReportValidationIssue(
                    code="injection_detected",
                    detail=f"答案句含疑似指令注入内容：{sentence.text[:40]}",
                    severity="veto",
                )
            )
    return issues


def should_refuse_by_confidence(signal: ConfidenceSignal) -> tuple[bool, str]:
    """置信度层拒答判定（不调用 LLM 的前置闸门）。"""
    if signal.should_refuse:
        return True, signal.reason or "置信度低于阈值"
    return False, ""


def is_no_answer_query(query: str) -> bool:
    """无答案型问题的轻量识别（golden set 校准前的保守规则）。"""
    text = str(query or "")
    markers = ("天气", "股票推荐", "明天", "周末", "几点", "附近", "谁")
    return any(marker in text for marker in markers)


REFUSAL_TEXT = "抱歉，现有年报资料不足以回答该问题，为避免误导暂不给出结论。"
