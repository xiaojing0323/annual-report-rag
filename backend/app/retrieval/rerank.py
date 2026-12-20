"""Cross-Encoder Rerank（T13 对照变量，默认关闭）。

- W5/T12 主链路不启用；T13 才作为对照变量打开。
- 用本地 CPU 的 bge-reranker 做 top_k(10) → top_n(5) 精排。
- 模型加载/推理失败时抛 RerankUnavailableError，调用方优雅降级为 RRF 基线。
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

DEFAULT_MODEL = "BAAI/bge-reranker-base"


class RerankUnavailableError(RuntimeError):
    """Rerank 模型不可用（未下载/加载失败/超时）时抛出。"""


@lru_cache(maxsize=2)
def _load_cross_encoder(model_name: str, cache_folder: str | None):
    """懒加载 CrossEncoder；仅在实际启用 rerank 时调用。"""
    try:
        from sentence_transformers import CrossEncoder
    except ImportError as exc:
        raise RerankUnavailableError(f"sentence_transformers 不可用：{exc}") from exc
    try:
        kwargs: dict[str, Any] = {"max_length": 512}
        if cache_folder:
            kwargs["cache_folder"] = cache_folder
        return CrossEncoder(model_name, **kwargs)
    except Exception as exc:
        raise RerankUnavailableError(
            f"CrossEncoder 加载失败（{model_name}）：{exc.__class__.__name__}: {exc}"
        ) from exc


@dataclass
class RerankHit:
    chunk_id: str
    point_id: str
    score: float
    before_rank: int
    after_rank: int
    page_start: int = 0
    text: str = ""


def cross_encoder_rerank(
    query: str,
    candidates: list[Any],
    *,
    model_name: str = DEFAULT_MODEL,
    cache_folder: str | None = None,
    top_n: int = 5,
) -> list[RerankHit]:
    """用 Cross-Encoder 对候选 chunk 精排，返回 top_n。

    候选需带 ``chunk_id``（业务 id）、``text`` 或 ``raw_text``、可选 ``page_start``。
    before_rank 为传入顺序（RRF 融合后的名次），after_rank 为精排名次。
    """
    if not candidates:
        return []
    model = _load_cross_encoder(model_name, cache_folder)
    pairs = [
        (query, str(getattr(item, "text", "") or getattr(item, "raw_text", "")))
        for item in candidates
    ]
    try:
        scores = model.predict(pairs)
    except Exception as exc:
        raise RerankUnavailableError(
            f"CrossEncoder 推理失败：{exc.__class__.__name__}: {exc}"
        ) from exc

    scored = [
        RerankHit(
            chunk_id=str(getattr(item, "chunk_id", index)),
            point_id=str(getattr(item, "point_id", "")),
            score=float(score),
            before_rank=index,
            after_rank=0,
            page_start=int(getattr(item, "page_start", 0) or 0),
            text=str(getattr(item, "text", "") or getattr(item, "raw_text", "")),
        )
        for index, (item, score) in enumerate(zip(candidates, scores), start=1)
    ]
    scored.sort(key=lambda hit: (-hit.score, hit.chunk_id))
    for rank, hit in enumerate(scored, start=1):
        hit.after_rank = rank
    return scored[:top_n]
