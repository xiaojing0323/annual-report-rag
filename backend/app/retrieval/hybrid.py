"""年报混合检索：BM25 + Dense 两路召回，RRF 融合，命中子块回填父块。

检索在子块（is_parent=false）上做；融合后用子块 payload 的 parent_id 取回
父块（is_parent=true），实现 small-to-big。
"""

from dataclasses import dataclass, field
from typing import Any, Sequence

from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.embedding.service import Embedder, EmbeddingError
from app.indexing.qdrant_store import QdrantStore, VectorStoreError
from app.indexing.service import filter_by_report, report_point_id
from app.retrieval.bm25 import BM25Index

RRF_K = 60

# 会计科目整词表：BM25 分词时按整词切出，避免「应收票据」被 jieba 拆成「应收/票据」
# 后在正文高频片段里被稀释。同时作为 query 焦点词的整词词典。
ACCOUNTING_TERMS: tuple[str, ...] = (
    "货币资金", "交易性金融资产", "应收票据", "应收账款", "应收款项融资",
    "预付款项", "其他应收款", "存货", "合同资产", "固定资产", "在建工程",
    "无形资产", "商誉", "短期借款", "应付票据", "应付账款", "合同负债",
    "应付职工薪酬", "应交税费", "长期借款", "营业收入", "营业成本",
    "净利润", "归属于母公司股东的净利润", "经营活动产生的现金流量净额",
    "流动资产", "非流动资产", "流动负债", "非流动负债", "所有者权益",
)


class HybridRetrievalError(RuntimeError):
    """混合检索依赖缺失或参数非法。"""


class RetrievedChunk(BaseModel):
    """一条送模型的检索结果：子块 + 父块 + 分数 + 页码。"""

    chunk_id: str
    point_id: str
    text: str
    score: float
    top1_score: float = 0.0  # Dense 原始相似度（供置信度计算，非 RRF 分）
    bm25_rank: int | None = None
    dense_rank: int | None = None
    company: str = ""
    fiscal_year: int = 0
    doc_type: str = ""
    section: str = ""
    section_hint: str = ""
    unit: str = ""
    page_start: int = 0
    page_end: int = 0
    parent_id: str = ""
    # 父块（small-to-big）：含完整表头与单位
    parent: dict[str, Any] = Field(default_factory=dict)


class HybridSearchResult(BaseModel):
    query: str
    collection: str
    embedding_model: str
    top_k: int
    top_n: int
    chunks: list[RetrievedChunk] = Field(default_factory=list)


@dataclass
class _RRFState:
    scores: dict[str, float] = field(default_factory=dict)
    ranks: dict[str, dict[str, int]] = field(default_factory=dict)

    def add(self, point_id: str, rank: int, source: str) -> None:
        self.scores[point_id] = self.scores.get(point_id, 0.0) + 1.0 / (RRF_K + rank)
        self.ranks.setdefault(point_id, {})[source] = rank


def page_range_overlaps(
    payload: dict[str, Any], page_range: tuple[int, int] | None
) -> bool:
    """候选块页码区间是否与题干提示区间重叠。"""
    if not page_range:
        return False
    start = int(payload.get("page_start", 0) or 0)
    end = int(payload.get("page_end", 0) or 0)
    if start <= 0 or end <= 0:
        return False
    return start <= page_range[1] and end >= page_range[0]


def boost_by_page_range(
    fused: list[tuple[str, float]],
    payload_by_point: dict[str, dict[str, Any]],
    page_range: tuple[int, int] | None,
    weight: float = 1.5,
) -> list[tuple[str, float]]:
    """RRF 之后按页码提示做软加权，不改写内容、不改变无提示题的排序。"""
    if not page_range or weight == 1.0:
        return fused
    boosted = [
        (pid, score * (weight if page_range_overlaps(payload_by_point.get(pid, {}), page_range) else 1.0))
        for pid, score in fused
    ]
    return sorted(boosted, key=lambda item: (-item[1], item[0]))


def rrf_fuse(
    bm25_ranked: list[tuple[str, float]],
    dense_ranked: list[tuple[str, float]],
    *extra_ranked: list[tuple[str, float]],
    k: int = RRF_K,
    focus_weight: float = 1.0,
) -> list[tuple[str, float]]:
    """RRF 融合：score = Σ 1/(k+rank)。同分时按 point_id 升序，保证确定性。

    兼容原有两路调用；extra_ranked 允许追加更多召回路（如焦点科目词 BM25 路）。
    focus_weight 对 extra_ranked（焦点路）整体加权，默认 1.0 不改变历史行为。
    """
    scores: dict[str, float] = {}
    for idx, ranked in enumerate((bm25_ranked, dense_ranked, *extra_ranked)):
        weight = focus_weight if idx >= 2 else 1.0
        for rank, (point_id, _) in enumerate(ranked, start=1):
            scores[point_id] = scores.get(point_id, 0.0) + weight * (1.0 / (k + rank))
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class HybridRetriever:
    def __init__(
        self,
        store: QdrantStore,
        embedder: Embedder,
        *,
        top_k: int | None = None,
        top_n: int | None = None,
        table_boost: float = 3.0,
        focus_weight: float = 2.0,
        page_boost: float = 3.0,
        app_boost: float = 1.0,
    ) -> None:
        settings = get_settings()
        self.store = store
        self.embedder = embedder
        self.top_k = top_k or settings.dense_top_n
        self.top_n = top_n or settings.context_top_k
        if self.top_n > self.top_k:
            raise HybridRetrievalError("top_n 不能大于 top_k")
        if store.embedding_model != embedder.model_name:
            raise HybridRetrievalError(
                f"Embedding 模型与 collection 不一致：{store.embedding_model} vs {embedder.model_name}"
            )
        self.table_boost = table_boost
        self.focus_weight = focus_weight
        self.page_boost = page_boost
        self.app_boost = app_boost
        self._bm25 = BM25Index(keep_terms=ACCOUNTING_TERMS)
        self._point_by_chunk: dict[str, str] = {}
        self._payload_by_point: dict[str, dict[str, Any]] = {}

    def build_bm25(self, *, company: str | None = None, fiscal_year: int | None = None) -> int:
        """从 Qdrant 滚动读取子块，构建 BM25 语料；返回子块数量。"""
        flt = filter_by_report(company=company, fiscal_year=fiscal_year)
        docs: list[dict] = []
        offset = None
        try:
            while True:
                points, offset = self.store.client.scroll(
                    collection_name=self.store.collection,
                    limit=256,
                    offset=offset,
                    scroll_filter=flt,
                    with_payload=True,
                    with_vectors=False,
                )
                for point in points:
                    payload = point.payload or {}
                    if payload.get("is_parent"):
                        continue  # 只在子块上检索
                    point_id = str(point.id)
                    chunk_id = str(payload.get("chunk_id", point_id))
                    docs.append(
                        {
                            "point_id": point_id,
                            "chunk_id": chunk_id,
                            "text": payload.get("raw_text", ""),
                        }
                    )
                    self._point_by_chunk[chunk_id] = point_id
                    self._payload_by_point[point_id] = payload
                if offset is None:
                    break
        except Exception as exc:
            raise HybridRetrievalError(
                f"BM25 语料构建失败：{exc.__class__.__name__}: {exc}"
            ) from exc
        self._bm25.build(docs)
        return len(self._bm25.documents)

    def _payload_matches_filter(
        self,
        point_id: str,
        company: str | None,
        fiscal_year: int | None,
        doc_type: str | None = None,
    ) -> bool:
        """判断某点 payload 是否符合 company/fiscal_year/doc_type 结构化过滤。"""
        payload = self._payload_by_point.get(point_id, {})
        if company is not None and payload.get("company") != company:
            return False
        if fiscal_year is not None and int(payload.get("fiscal_year", 0) or 0) != fiscal_year:
            return False
        if doc_type is not None and payload.get("doc_type") != doc_type:
            return False
        return True

    def _dense_search(
        self,
        query: str,
        *,
        company: str | None = None,
        fiscal_year: int | None = None,
        doc_type: str | None = None,
    ) -> list[tuple[str, float]]:
        try:
            vector = self.embedder.encode([query])[0]
        except EmbeddingError as exc:
            raise HybridRetrievalError(f"查询向量生成失败：{exc}") from exc
        conditions = [qm_field("is_parent", False)]
        if company is not None:
            conditions.append(qm_field("company", company))
        if fiscal_year is not None:
            conditions.append(qm_field("fiscal_year", fiscal_year))
        if doc_type is not None:
            conditions.append(qm_field("doc_type", doc_type))
        query_filter = qm_filter(conditions)
        try:
            hits = self.store.search(
                [float(v) for v in vector],
                limit=self.top_k,
                query_filter=query_filter,
            )
        except VectorStoreError as exc:
            raise HybridRetrievalError(f"Dense 检索失败：{exc}") from exc
        return [(str(hit.id), float(hit.score)) for hit in hits]

    def _fetch_parent(self, business_parent_id: str) -> dict[str, Any]:
        point_id = report_point_id(business_parent_id)
        point = self.store.get_point(point_id, with_vectors=False)
        if point is None:
            return {}
        return dict(point.payload or {})

    def search(
        self,
        query: str,
        *,
        company: str | None = None,
        fiscal_year: int | None = None,
        doc_type: str | None = None,
        top_n: int | None = None,
        focus_terms: Sequence[str] = (),
        page_range: tuple[int, int] | None = None,
        page_strict: bool = False,
    ) -> HybridSearchResult:
        query = str(query or "").strip()
        if not query:
            raise HybridRetrievalError("查询不能为空")
        if not self._bm25.documents:
            self.build_bm25(company=company, fiscal_year=fiscal_year)
        n = top_n or self.top_n

        bm25_ranked = self._bm25.search(query, top_k=self.top_k)
        # BM25 语料是全量构建的，检索时不带结构化过滤；在融合前按 payload
        # 过滤掉不符合 company/fiscal_year/doc_type 的点，与 Dense 路口径一致。
        if company is not None or fiscal_year is not None or doc_type is not None:
            bm25_ranked = [
                (pid, score)
                for pid, score in bm25_ranked
                if self._payload_matches_filter(pid, company, fiscal_year, doc_type)
            ]

        # 焦点科目词路：「」内科目（如应收票据）用纯科目词查询，避免句式模板词
        # （年报/期末余额/多少）稀释；与主 BM25/Dense 一起做 RRF 融合。
        focus_ranked: list[tuple[str, float]] = []
        for term in focus_terms:
            term = str(term).strip()
            if not term:
                continue
            term_ranked = self._bm25.search(term, top_k=self.top_k)
            if company is not None or fiscal_year is not None or doc_type is not None:
                term_ranked = [
                    (pid, score)
                    for pid, score in term_ranked
                    if self._payload_matches_filter(pid, company, fiscal_year, doc_type)
                ]
            focus_ranked.append(term_ranked)

        dense_ranked = self._dense_search(
            query, company=company, fiscal_year=fiscal_year, doc_type=doc_type
        )
        fused = rrf_fuse(
            bm25_ranked, dense_ranked, *focus_ranked, focus_weight=self.focus_weight
        )

        # 表格子块（-BS-）在全文节块共存时会被正文节块淹没（T19 后观测到）。
        # 加权让结构化财务数据在融合排序中不被长文本节块挤出 top_n；
        # 默认 3.0（实测 recall_k=100 下 MRR 最优），设 1.0 可关闭。
        if self.table_boost != 1.0 or self.app_boost != 1.0:
            boosted = []
            for pid, score in fused:
                chunk_id = str(self._payload_by_point.get(pid, {}).get("chunk_id", ""))
                if "-BS-" in chunk_id:
                    weight = self.table_boost
                elif "-APP-" in chunk_id:
                    weight = self.app_boost
                else:
                    weight = 1.0
                boosted.append((pid, score * weight))
            fused = sorted(boosted, key=lambda item: (-item[1], item[0]))

        # 题干页码提示只在公司+年份都已确认时才允许硬过滤；默认仅软加权。
        if page_strict and page_range and company and fiscal_year:
            fused = [
                (pid, score) for pid, score in fused
                if page_range_overlaps(self._payload_by_point.get(pid, {}), page_range)
            ]
        fused = boost_by_page_range(
            fused, self._payload_by_point, page_range, weight=self.page_boost
        )

        bm25_ranks = {pid: rank for rank, (pid, _) in enumerate(bm25_ranked, 1)}
        dense_ranks = {pid: rank for rank, (pid, _) in enumerate(dense_ranked, 1)}
        dense_scores = {pid: score for pid, score in dense_ranked}
        top1_score = dense_ranked[0][1] if dense_ranked else 0.0

        chunks: list[RetrievedChunk] = []
        for point_id, score in fused[:n]:
            payload = self._payload_by_point.get(point_id, {})
            parent_business_id = str(payload.get("parent_id", ""))
            parent_payload = (
                self._fetch_parent(parent_business_id) if parent_business_id else {}
            )
            chunks.append(
                RetrievedChunk(
                    chunk_id=str(payload.get("chunk_id", point_id)),
                    point_id=point_id,
                    text=payload.get("raw_text", ""),
                    score=round(score, 6),
                    top1_score=round(dense_scores.get(point_id, top1_score), 6),
                    bm25_rank=bm25_ranks.get(point_id),
                    dense_rank=dense_ranks.get(point_id),
                    company=payload.get("company", ""),
                    fiscal_year=int(payload.get("fiscal_year", 0) or 0),
                    doc_type=payload.get("doc_type", ""),
                    section=payload.get("section", ""),
                    section_hint=payload.get("section_hint", ""),
                    unit=payload.get("unit", ""),
                    page_start=int(payload.get("page_start", 0) or 0),
                    page_end=int(payload.get("page_end", 0) or 0),
                    parent_id=parent_business_id,
                    parent=parent_payload,
                )
            )
        return HybridSearchResult(
            query=query,
            collection=self.store.collection,
            embedding_model=self.embedder.model_name,
            top_k=self.top_k,
            top_n=n,
            chunks=chunks,
        )


def qm_field(key: str, value: Any):
    from qdrant_client.http import models as qm

    return qm.FieldCondition(key=key, match=qm.MatchValue(value=value))


def qm_filter(conditions: list):
    from qdrant_client.http import models as qm

    return qm.Filter(must=conditions) if conditions else None
