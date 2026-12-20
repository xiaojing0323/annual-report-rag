"""/api/search 初版：仅检索，返回子块 + 父块 + 页码 + 分数（T07）。

不调用生成层；问答生成在 T09/T10 接入 /api/ask。
"""

from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.auth import require_api_key
from app.core.config import get_settings
from app.embedding.service import get_embedder
from app.indexing.qdrant_store import QdrantStore
from app.retrieval.hybrid import HybridRetriever

router = APIRouter(prefix="/api", tags=["search"], dependencies=[Depends(require_api_key)])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    company: str | None = None
    fiscal_year: int | None = None
    doc_type: str | None = None
    top_n: int | None = Field(default=None, ge=1, le=20)


class SearchChunk(BaseModel):
    chunk_id: str
    text: str
    score: float
    bm25_rank: int | None = None
    dense_rank: int | None = None
    page_start: int
    page_end: int
    section: str
    section_hint: str
    unit: str
    parent_id: str
    parent: dict[str, Any]


class SearchResponse(BaseModel):
    query: str
    collection: str
    embedding_model: str
    chunks: list[SearchChunk]


@lru_cache(maxsize=1)
def _get_retriever() -> HybridRetriever:
    """进程内复用一个检索器；首次请求时加载模型并构建 BM25 语料。"""
    settings = get_settings()
    store = QdrantStore()
    retriever = HybridRetriever(store, get_embedder())
    retriever.build_bm25()
    return retriever


@router.post("/search", response_model=SearchResponse)
def search(request: SearchRequest) -> SearchResponse:
    retriever = _get_retriever()
    result = retriever.search(
        request.query,
        company=request.company,
        fiscal_year=request.fiscal_year,
        doc_type=request.doc_type,
        top_n=request.top_n,
    )
    return SearchResponse(
        query=result.query,
        collection=result.collection,
        embedding_model=result.embedding_model,
        chunks=[
            SearchChunk(
                chunk_id=chunk.chunk_id,
                text=chunk.text,
                score=chunk.score,
                bm25_rank=chunk.bm25_rank,
                dense_rank=chunk.dense_rank,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                section=chunk.section,
                section_hint=chunk.section_hint,
                unit=chunk.unit,
                parent_id=chunk.parent_id,
                parent=chunk.parent,
            )
            for chunk in result.chunks
        ],
    )
