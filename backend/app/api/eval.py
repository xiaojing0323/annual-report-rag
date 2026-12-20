"""/api/eval/run：跑冻结 golden set，返回分层指标表（T12）。"""

from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import require_api_key
from app.embedding.service import get_embedder
from app.evaluation.report_runner import run_evaluation
from app.indexing.qdrant_store import QdrantStore
from app.retrieval.hybrid import HybridRetriever

router = APIRouter(prefix="/api/eval", tags=["evaluation"], dependencies=[Depends(require_api_key)])


class EvalRunRequest(BaseModel):
    config_name: str = "baseline"
    top_k: int = Field(default=5, ge=1, le=20)
    strategy: str = "parent_child"
    rerank: bool = False
    runs: int = Field(default=1, ge=1, le=5)
    limit: int | None = Field(default=None, ge=1, le=200)
    save: bool = False


@lru_cache(maxsize=1)
def _get_retriever() -> HybridRetriever:
    store = QdrantStore()
    retriever = HybridRetriever(store, get_embedder())
    retriever.build_bm25()
    return retriever


@router.post("/run")
def eval_run(request: EvalRunRequest) -> dict[str, Any]:
    try:
        result = run_evaluation(
            config_name=request.config_name,
            retriever=_get_retriever(),
            top_k=request.top_k,
            strategy=request.strategy,
            rerank=request.rerank,
            runs=request.runs,
            limit=request.limit,
            save=request.save,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 逐题明细较大，端点只返回汇总；完整结果落盘由 save 控制
    return {key: value for key, value in result.items() if key != "questions"}
