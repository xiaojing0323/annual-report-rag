"""/api/ask 年报问答：串起查询改写 → 混合检索 → 置信度 → 生成/拒答。"""

import math
import re
from functools import lru_cache
from time import perf_counter
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import require_api_key
from app.core.config import get_settings
from app.core.trace import get_trace_id
from app.db.session import get_db, get_session_factory
from app.embedding.service import get_embedder
from app.facts.sql import get_fact, yoy
from app.generation.client import OpenAICompatibleClient
from app.generation.report_schema import (
    ReportEvidence,
    ReportGenerationResult,
    ReportSentence,
)
from app.generation.report_service import REPORT_PROMPT_VERSION, generate_report_answer
from app.indexing.qdrant_store import QdrantStore
from app.retrieval.confidence import evaluate_confidence
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.query_rewrite import (
    detect_base_year,
    detect_metric,
    is_yoy_query,
    rewrite_query,
)
from app.observability.report_trace import build_trace, report_trace_store

FACT_PROMPT_VERSION = "fact-direct-v1"

router = APIRouter(prefix="/api", tags=["ask"], dependencies=[Depends(require_api_key)])


class AskRequest(BaseModel):
    question: str = Field(min_length=1)
    company: str | None = None
    fiscal_year: int | None = None
    top_n: int | None = Field(default=None, ge=1, le=20)


class AskEvidence(BaseModel):
    source_id: str
    chunk_id: str
    doc_id: str
    company: str
    section: str
    page_start: int
    page_end: int
    unit: str
    quote: str
    score: float = 0.0


class AskRetrievalDetail(BaseModel):
    """给前端展开查看的本次召回原文（子块 + 父块）。"""

    source_id: str
    chunk_id: str
    text: str
    parent_text: str
    score: float
    top1_score: float = 0.0
    bm25_rank: int | None = None
    dense_rank: int | None = None
    company: str
    doc_id: str
    section: str
    section_hint: str
    page_start: int
    page_end: int
    unit: str
    parent_id: str


class AskResponse(BaseModel):
    answer: str
    status: str
    evidence: list[AskEvidence] = Field(default_factory=list)
    retrieval_details: list[AskRetrievalDetail] = Field(default_factory=list)
    confidence: float
    should_refuse: bool
    refusal_reason: str = ""
    trace_id: str
    prompt_version: str = ""
    llm_model: str = ""


@lru_cache(maxsize=1)
def _get_retriever() -> HybridRetriever:
    store = QdrantStore()
    retriever = HybridRetriever(store, get_embedder())
    retriever.build_bm25()
    return retriever


@lru_cache(maxsize=1)
def _get_llm() -> OpenAICompatibleClient:
    return OpenAICompatibleClient()


# 自适应父块截断：子块含千分位金额或命中焦点词时信息充分，用子块；否则回退父块
# （实验：docs/实验-父块截断对照.md，prompt token -31%、严格金额正确率不降反升）
_AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{3})+")


def _estimate_tokens(text: str) -> int:
    """无 tokenizer 时的保守估算：中文按 1 token/字，其它按 4 字符/token。"""
    chinese = sum("\u4e00" <= char <= "\u9fff" for char in text)
    other = len(text) - chinese
    return int(math.ceil(chinese + other / 4))


OCI_BS_MARKER = "资产负债表中归属于母公司的其他综合收益"
OCI_PL_MARKER = "利润表中归属于母公司的其他综合收益"


def _oci_table_kind(chunk: Any) -> str:
    """判断子块行属于资产负债表口径还是利润表口径（OCI 附注两张表同页）。"""
    parent_text = str((chunk.parent or {}).get("raw_text") or "")
    if OCI_BS_MARKER not in parent_text or OCI_PL_MARKER not in parent_text:
        return ""
    sub_text = str(getattr(chunk, "text", "") or "")
    anchor = next(
        (
            line.strip()
            for line in sub_text.splitlines()
            if "权益法" in line or "公允价值变动" in line
        ),
        sub_text.strip(),
    )
    if not anchor or anchor not in parent_text:
        return ""
    return "利润表" if parent_text.find(anchor) > parent_text.find(OCI_PL_MARKER) else "资产负债表"


def _oci_reference_text(chunks: list[Any]) -> str:
    """从候选块的父块里找 OCI 附注全文（同时含两张表 marker）。

    APP 行子块的父块是完整 OCI 附注（含两张表），SEC 节块的父块却是自身、
    不含 marker。提前把全文取出来，供 SEC 节块按金额位置判定口径。
    """
    for chunk in chunks:
        parent_text = str((chunk.parent or {}).get("raw_text") or "")
        if OCI_BS_MARKER in parent_text and OCI_PL_MARKER in parent_text:
            return parent_text
    return ""


def _oci_table_kind_with_reference(chunk: Any, reference: str = "") -> str:
    """在 _oci_table_kind 基础上，覆盖父块=自身的 OCI 节块。

    节块文本按其小节标题下的第一组金额判断：该金额在 OCI 全文里出现的位置
    若在「利润表中归属于母公司的其他综合收益」之后，即利润表口径，否则资产负债表口径。
    """
    kind = _oci_table_kind(chunk)
    if kind or not reference:
        return kind
    sub_text = str(getattr(chunk, "text", "") or "")
    if "其他综合收益" not in sub_text:
        return ""
    match = _AMOUNT_RE.search(sub_text)
    if not match:
        return ""
    pos = reference.find(match.group(0))
    if pos < 0:
        return ""
    return "利润表" if pos > reference.find(OCI_PL_MARKER) else "资产负债表"


def _evidence_signal(
    chunk: Any,
    focus_terms: list[str] | None,
    primary_focus_terms: list[str] | None = None,
    oci_reference: str = "",
) -> int:
    """证据打包优先级：原始焦点词 > 扩展焦点词 > 金额 > 单位。"""
    text = str(getattr(chunk, "text", "") or "")
    parent = chunk.parent or {}
    signal = 0
    if primary_focus_terms and any(term and term in text for term in primary_focus_terms):
        signal += 3
    elif focus_terms and any(term and term in text for term in focus_terms):
        signal += 1
    kind = _oci_table_kind_with_reference(chunk, oci_reference)
    if kind and primary_focus_terms:
        wanted = "资产负债表" if any("资产负债表口径" in term for term in primary_focus_terms) else ""
        wanted = wanted or ("利润表" if any("利润表口径" in term for term in primary_focus_terms) else "")
        if wanted == kind:
            signal += 3
    if _AMOUNT_RE.search(text):
        signal += 2
    if (parent.get("unit") or getattr(chunk, "unit", "")):
        signal += 1
    return signal


def _raw_text_for(
    chunk: Any, focus_terms: list[str] | None, oci_reference: str = ""
) -> str:
    """元数据取自父块，正文按自适应策略选子块或父块。"""
    parent = chunk.parent or {}
    parent_text = str(parent.get("raw_text") or "")
    sub_text = str(getattr(chunk, "text", "") or "")
    if focus_terms is None:
        return parent_text or sub_text
    informative = bool(_AMOUNT_RE.search(sub_text)) or any(
        term and term in sub_text for term in focus_terms
    )
    if not informative or not sub_text:
        return parent_text or sub_text
    # 表格子块常只含行内数字，表头/列名在父块里；只送子块会让模型无法判断列口径。
    if parent_text and parent_text != sub_text:
        text = parent_text if sub_text in parent_text else f"{parent_text}\n【命中子块】{sub_text}"
    else:
        text = sub_text
    kind = _oci_table_kind_with_reference(chunk, oci_reference)
    if kind:
        first_column = "期初金额" if kind == "资产负债表" else "本期所得税前发生额"
        text = f"【表口径：{kind}；按表头顺序第一列为{first_column}】\n{text}"
    return text


def _make_evidence(chunk: Any, source_id: str) -> ReportEvidence:
    parent = chunk.parent or {}
    return ReportEvidence(
        source_id=source_id,
        chunk_id=chunk.chunk_id,
        doc_id=str(parent.get("doc_id") or chunk.parent_id),
        company=parent.get("company") or chunk.company,
        section=parent.get("section") or chunk.section,
        section_hint=chunk.section_hint,
        unit=parent.get("unit") or chunk.unit,
        page_start=parent.get("page_start") or chunk.page_start,
        page_end=parent.get("page_end") or chunk.page_end,
        raw_text=_raw_text_for(chunk, None),
    )


def _prepare_evidence(
    chunks: list[Any],
    focus_terms: list[str] | None = None,
    max_tokens: int | None = None,
    primary_focus_terms: list[str] | None = None,
) -> tuple[list[ReportEvidence], list[Any]]:
    """去重 + 优先级排序 + token 预算截断；返回证据与对应块（顺序一致）。

    同一 doc_id + page_start 只保留信息量最高的一条；引用编号在截断后重新连续编号。
    """
    budget = max_tokens if max_tokens is not None else get_settings().max_context_tokens
    oci_reference = _oci_reference_text(chunks)
    best: dict[tuple[str, int], tuple[int, float, int, Any]] = {}
    for order, chunk in enumerate(chunks):
        parent = chunk.parent or {}
        key = (str(parent.get("doc_id") or chunk.parent_id), int(parent.get("page_start") or chunk.page_start))
        candidate = (
            _evidence_signal(chunk, focus_terms, primary_focus_terms, oci_reference),
            float(getattr(chunk, "score", 0.0)),
            order,
        )
        if key not in best or candidate[:2] > best[key][:2]:
            best[key] = (candidate[0], candidate[1], order, chunk)
    # 先按信号/分数排序，再按预算截断；同一块只保留一次，编号连续。
    ranked = sorted(best.values(), key=lambda item: (-item[0], -item[1], item[2]))
    selected: list[Any] = []
    used = 0
    for _, _, _, chunk in ranked:
        item = _make_evidence(chunk, f"S{len(selected) + 1}")
        item.raw_text = _raw_text_for(chunk, focus_terms, oci_reference)
        cost = _estimate_tokens(item.raw_text) + 40  # 每条证据的页码/单位/编号开销
        if selected and used + cost > budget:
            continue  # 至少保留一条，避免预算过低时无证据可引用
        selected.append((item, chunk))
        used += cost
    return [item for item, _ in selected], [chunk for _, chunk in selected]


def _build_evidence(
    chunks: list[Any],
    focus_terms: list[str] | None = None,
    max_tokens: int | None = None,
) -> list[ReportEvidence]:
    """构造送模型证据（保留原接口）；focus_terms=None 时退化为旧父块行为。"""
    evidence, _ = _prepare_evidence(chunks, focus_terms, max_tokens)
    return evidence


def _restrict_to_named_report(chunks: list[Any], question: str) -> list[Any]:
    """题干点名报表时过滤同名科目串味（合并 / 母公司 / 关联方）。"""
    rule = next(
        (
            term for term in ("母公司资产负债表", "合并资产负债表", "关联方")
            if term in question
        ),
        "",
    )
    if not rule:
        return chunks
    kept: list[Any] = []
    for chunk in chunks:
        parent = chunk.parent or {}
        haystack = " ".join(
            str(part) for part in (
                getattr(chunk, "section", ""),
                parent.get("section", ""),
                getattr(chunk, "section_hint", ""),
                getattr(chunk, "text", ""),
            )
        )
        if rule in haystack:
            kept.append(chunk)
    return kept or chunks  # 过滤后为空时保留原候选，避免误拒答


def _format_number(value: Any) -> str:
    """事实表数值展示：整数去小数，小数保留有效位，始终带千分位。"""
    number = float(value)
    if number.is_integer() and abs(number) < 1e15:
        return f"{int(number):,}"
    return f"{number:,.4f}".rstrip("0").rstrip(".")


def _fact_evidence(fact: dict[str, Any]) -> ReportEvidence | None:
    """事实行 → 证据对象；无 source_page 时拒绝直答（无法给出可核验页码）。"""
    page_start = int(fact.get("source_page") or fact.get("page_start") or 0)
    if page_start <= 0:
        return None
    value = _format_number(fact["value"])
    unit = str(fact.get("unit") or "")
    quote = str(fact.get("source_quote") or "").strip()
    raw_text = f"{fact['metric']} {value}{unit}（原文：{quote}）"
    return ReportEvidence(
        source_id="S1",
        chunk_id=f"fact-{fact['company']}-{fact['fiscal_year']}-{fact['metric']}",
        doc_id=f"facts://{fact['company']}/{fact['fiscal_year']}",
        company=str(fact.get("company") or ""),
        section="结构化财务事实",
        section_hint="financial_facts",
        unit=unit,
        page_start=page_start,
        page_end=int(fact.get("page_end") or page_start),
        raw_text=raw_text,
    )


def _fact_response(
    question: str,
    plan: Any,
    *,
    fact: dict[str, Any] | None,
    company: str,
    fiscal_year: int,
    yoy_mode: bool,
    reason: str = "",
    timing: dict[str, float] | None = None,
) -> AskResponse:
    """构造结构化直答/拒答响应，并写入与向量路径同格式的 trace。"""
    trace_id = get_trace_id()
    if fact is None or _fact_evidence(fact) is None:
        answer = "抱歉，事实表中缺少该指标的可核验记录，无法给出结论。"
        status = "refused"
        confidence = 0.0
        should_refuse = True
        evidence: list[ReportEvidence] = []
        citations: list[dict[str, Any]] = []
        refusal_reason = reason or "事实表无可用记录"
    else:
        item = _fact_evidence(fact)
        assert item is not None
        evidence = [item]
        metric = str(fact["metric"])
        value = _format_number(fact["value"])
        unit = str(fact.get("unit") or "")
        quote = str(fact.get("source_quote") or "").strip()
        prefix = f"{company}{fiscal_year}年{metric}为{value}{unit}（来源P{item.page_start}"
        prefix += f"，原文：{quote}）" if quote else "）"
        if yoy_mode:
            base_year = int(fact.get("base_year") or fiscal_year - 1)
            pct = _format_number(fact["yoy_pct"])
            answer = (
                f"{prefix}；相比{base_year}年同比{('增长' if float(fact['yoy_pct']) >= 0 else '下降')}"
                f"{pct}%（computed_by=sql，金额按元归一后计算）。"
            )
        else:
            answer = f"{prefix}。"
        status = "answered"
        confidence = 1.0
        should_refuse = False
        refusal_reason = ""
        citations = [
            {
                "source_id": item.source_id,
                "company": item.company,
                "doc_id": item.doc_id,
                "page_start": item.page_start,
                "page_end": item.page_end,
                "section": item.section,
                "unit": item.unit,
                "quote": quote,
            }
        ]

    generation = ReportGenerationResult(
        status=status,
        conclusion=answer,
        sentences=[
            ReportSentence(text=answer, source_ids=["S1"])
        ] if evidence else [],
        citations=citations,
        confidence=confidence,
        should_refuse=should_refuse,
        refusal_reason=refusal_reason,
        prompt_version=FACT_PROMPT_VERSION,
        llm_model="sql-facts",
    )
    report_trace_store.put(
        build_trace(
            trace_id=trace_id,
            query=question,
            rewritten_queries=list(plan.queries),
            company=company,
            fiscal_year=fiscal_year,
            search_result=SimpleNamespace(chunks=[]),
            plan=plan,
            generation=generation,
            llm=SimpleNamespace(last_usage=None, model="sql-facts"),
            timing=timing or {
                "total_ms": 0.0,
                "rewrite_ms": 0.0,
                "retrieval_ms": 0.0,
                "generation_ms": 0.0,
            },
        )
    )
    ask_evidence = [
        AskEvidence(
            source_id=item.source_id,
            chunk_id=item.chunk_id,
            doc_id=item.doc_id,
            company=item.company,
            section=item.section,
            page_start=item.page_start,
            page_end=item.page_end,
            unit=item.unit,
            quote=str(fact.get("source_quote") or "") if fact else "",
            score=1.0,
        )
        for item in evidence
    ]
    return AskResponse(
        answer=answer,
        status=status,
        evidence=ask_evidence,
        retrieval_details=[],
        confidence=confidence,
        should_refuse=should_refuse,
        refusal_reason=refusal_reason,
        trace_id=trace_id,
        prompt_version=FACT_PROMPT_VERSION,
        llm_model="sql-facts",
    )


def _try_fact_answer(
    question: str,
    plan: Any,
    *,
    company: str | None,
    fiscal_year: int | None,
    session: Session | None,
    rewrite_ms: float,
    started: float,
) -> AskResponse | None:
    """结构化事实命中时直接作答；未命中返回 None 交回 RAG。"""
    if not plan.metric or not company or not fiscal_year:
        return None
    # 用户用「」点名的是表内子项（如「期初余额」「应收款项融资」）时，
    # 不能因为句子里出现「固定资产」就用固定资产总额抢答；焦点必须指向同一 metric。
    # 只能用原始「」焦点词做闸门：同义扩展词（如「净利润」）会映射到更短 metric，
    # 把「扣除非经常性损益的净利润」误判成口径不一致，导致事实直答被错误屏蔽。
    raw_focus_terms = getattr(plan, "primary_focus_terms", None)
    if raw_focus_terms:
        focus_metrics = {detect_metric(term) for term in raw_focus_terms}
        if plan.metric not in focus_metrics:
            return None
    owns_session = session is None
    if owns_session:
        session = get_session_factory()()
    timing = {
        "total_ms": round((perf_counter() - started) * 1000, 2),
        "rewrite_ms": round(rewrite_ms, 2),
        "retrieval_ms": 0.0,
        "generation_ms": 0.0,
    }
    try:
        if is_yoy_query(question):
            base_year = detect_base_year(question, fiscal_year)
            fact = yoy(session, company, plan.metric, fiscal_year, base_year)
            if fact is None:
                return None  # 基期事实不存在：没有 SQL 结果可引用，回退 RAG
            if fact.get("yoy_pct") is None:
                return _fact_response(
                    question, plan, fact=None, company=company, fiscal_year=fiscal_year,
                    yoy_mode=True, reason="缺少可比基期事实，无法按 SQL 计算同比",
                    timing=timing,
                )
            return _fact_response(
                question, plan, fact=fact, company=company, fiscal_year=fiscal_year,
                yoy_mode=True, timing=timing,
            )
        fact = get_fact(session, company, fiscal_year, plan.metric)
        if fact is None:
            return None
        return _fact_response(
            question, plan, fact=fact, company=company, fiscal_year=fiscal_year,
            yoy_mode=False, timing=timing,
        )
    finally:
        if owns_session and session is not None:
            session.close()


def answer_question(
    question: str,
    *,
    retriever: HybridRetriever,
    llm: Any,
    company: str | None = None,
    fiscal_year: int | None = None,
    top_n: int | None = None,
    session: Session | None = None,
) -> AskResponse:
    """可测试的问答编排（路由与测试共用）。"""
    started = perf_counter()
    plan = rewrite_query(question)
    rewrite_ms = (perf_counter() - started) * 1000
    resolved_company = company or plan.company
    resolved_year = fiscal_year or plan.fiscal_year

    # 结构化事实优先：数值型问题不必再靠向量召回猜数字，同比一律由 SQL 计算
    fact_answer = _try_fact_answer(
        question, plan, company=resolved_company, fiscal_year=resolved_year,
        session=session, rewrite_ms=rewrite_ms, started=started,
    )
    if fact_answer is not None:
        return fact_answer

    retrieval_started = perf_counter()
    search_result = retriever.search(
        plan.normalized_query,
        company=resolved_company,
        fiscal_year=resolved_year,
        top_n=top_n,
        focus_terms=plan.focus_terms,
        page_range=plan.page_range,
    )
    retrieval_ms = (perf_counter() - retrieval_started) * 1000
    filtered_chunks = _restrict_to_named_report(search_result.chunks, question)
    if filtered_chunks is not search_result.chunks:
        if hasattr(search_result, "model_copy"):
            search_result = search_result.model_copy(update={"chunks": filtered_chunks})
        else:
            search_result.chunks = filtered_chunks
    candidate_texts = [chunk.text for chunk in search_result.chunks]
    top1_score = search_result.chunks[0].top1_score if search_result.chunks else 0.0
    signal = evaluate_confidence(question, top1_score=top1_score, candidate_texts=candidate_texts)

    evidence, selected_chunks = _prepare_evidence(
        search_result.chunks,
        plan.focus_terms,
        primary_focus_terms=plan.primary_focus_terms,
    )
    generation_started = perf_counter()
    generation = generate_report_answer(
        question, evidence=evidence, signal=signal, llm=llm
    )
    generation_ms = (perf_counter() - generation_started) * 1000

    # 记录完整链路 trace（供反馈打标与延迟/成本实测关联）
    trace_id = get_trace_id()
    trace = build_trace(
        trace_id=trace_id,
        query=question,
        rewritten_queries=plan.queries,
        company=resolved_company,
        fiscal_year=resolved_year,
        search_result=search_result,
        plan=plan,
        generation=generation,
        llm=llm,
        timing={
            "total_ms": round((perf_counter() - started) * 1000, 2),
            "rewrite_ms": round(rewrite_ms, 2),
            "retrieval_ms": round(retrieval_ms, 2),
            "generation_ms": round(generation_ms, 2),
        },
    )
    report_trace_store.put(trace)

    citations = {citation["source_id"]: citation for citation in generation.citations}
    ask_evidence: list[AskEvidence] = []
    retrieval_details: list[AskRetrievalDetail] = []
    for item, chunk in zip(evidence, selected_chunks):
        citation = citations.get(item.source_id, {})
        ask_evidence.append(
            AskEvidence(
                source_id=item.source_id,
                chunk_id=item.chunk_id,
                doc_id=item.doc_id,
                company=item.company,
                section=item.section,
                page_start=item.page_start,
                page_end=item.page_end,
                unit=item.unit,
                quote=str(citation.get("quote", "")),
                score=0.0,
            )
        )
        parent = chunk.parent or {}
        retrieval_details.append(
            AskRetrievalDetail(
                source_id=item.source_id,
                chunk_id=chunk.chunk_id,
                text=chunk.text,
                parent_text=str(parent.get("raw_text") or ""),
                score=chunk.score,
                top1_score=chunk.top1_score,
                bm25_rank=chunk.bm25_rank,
                dense_rank=chunk.dense_rank,
                company=item.company,
                doc_id=item.doc_id,
                section=item.section,
                section_hint=chunk.section_hint,
                page_start=item.page_start,
                page_end=item.page_end,
                unit=item.unit,
                parent_id=chunk.parent_id,
            )
        )

    return AskResponse(
        answer=generation.conclusion,
        status=generation.status,
        evidence=ask_evidence,
        retrieval_details=retrieval_details,
        confidence=round(generation.confidence, 4),
        should_refuse=generation.should_refuse,
        refusal_reason=generation.refusal_reason,
        trace_id=get_trace_id(),
        prompt_version=REPORT_PROMPT_VERSION,
        llm_model=generation.llm_model,
    )


@router.post("/ask", response_model=AskResponse)
def ask(request: AskRequest, session: Session = Depends(get_db)) -> AskResponse:
    return answer_question(
        request.question,
        retriever=_get_retriever(),
        llm=_get_llm(),
        company=request.company,
        fiscal_year=request.fiscal_year,
        top_n=request.top_n,
        session=session,
    )
