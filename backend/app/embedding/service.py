from functools import lru_cache
import threading
from typing import Protocol, Sequence

import numpy as np

from app.core.config import get_settings


class EmbeddingError(RuntimeError):
    """模型加载或向量化失败。"""


class Embedder(Protocol):
    """可替换的向量化接口，便于测试注入。"""

    model_name: str

    @property
    def dimension(self) -> int: ...

    def encode(self, texts: Sequence[str]) -> list[list[float]]: ...


def normalize_vector(vector: Sequence[float]) -> list[float]:
    """L2 归一化，并拒绝零向量。"""
    array = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(array))
    if not np.isfinite(norm) or norm <= 1e-12:
        raise EmbeddingError("向量归一化失败：存在零向量或非法数值")
    return (array / norm).tolist()


class SentenceTransformerEmbedder:
    """BGE-M3 封装：懒加载、批量编码、输出 L2 归一化向量。"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        dimension: int = 1024,
        batch_size: int = 8,
        device: str = "cpu",
        max_length: int = 1024,
        cache_dir: str | None = None,
    ) -> None:
        self.model_name = model_name
        self._dimension = dimension
        self.batch_size = batch_size
        self.device = device
        self.max_length = max_length
        self.cache_dir = cache_dir
        self._model = None
        self._load_lock = threading.Lock()
        # 热查询（同一问题/年报段落）复用向量，避免并发下重复 CPU 编码。
        self._vector_cache: dict[str, tuple[float, ...]] = {}
        self._cache_lock = threading.Lock()

    @property
    def dimension(self) -> int:
        return self._dimension

    def _load(self):
        if self._model is not None:
            return self._model
        # 双重检查锁：并发首次请求下也只加载一次模型权重。
        with self._load_lock:
            if self._model is not None:
                return self._model
            try:
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(
                    self.model_name,
                    cache_folder=self.cache_dir,
                    device=self.device,
                )
            except Exception as exc:
                raise EmbeddingError(
                    f"Embedding 模型加载失败（{self.model_name}）："
                    f"{exc.__class__.__name__}: {exc}"
                ) from exc

            get_dimension = getattr(
                model, "get_embedding_dimension", None
            ) or getattr(model, "get_sentence_embedding_dimension")
            actual_dimension = get_dimension()
            if actual_dimension != self._dimension:
                raise EmbeddingError(
                    f"Embedding 维度不一致：模型输出 {actual_dimension}，"
                    f"配置为 {self._dimension}"
                )
            model.max_seq_length = self.max_length
            self._model = model
        return self._model

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        items = list(texts)
        with self._cache_lock:
            missing = [text for text in items if text not in self._vector_cache]
            if missing:
                vectors = self._encode_batch(missing)
                for text, vector in zip(missing, vectors):
                    if len(self._vector_cache) >= 1024:
                        self._vector_cache.pop(next(iter(self._vector_cache)))
                    self._vector_cache[text] = tuple(vector)
            return [list(self._vector_cache[text]) for text in items]

    def _encode_batch(self, texts: list[str]) -> list[list[float]]:
        model = self._load()
        try:
            matrix = model.encode(
                texts,
                batch_size=self.batch_size,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
        except Exception as exc:
            raise EmbeddingError(
                f"文本向量化失败：{exc.__class__.__name__}: {exc}"
            ) from exc

        array = np.asarray(matrix, dtype=np.float32)
        expected_shape = (len(texts), self._dimension)
        if array.shape != expected_shape:
            raise EmbeddingError(
                f"向量维度异常：期望 {expected_shape}，实际 {array.shape}"
            )
        norms = np.linalg.norm(array, axis=1)
        if not np.allclose(norms, 1.0, atol=1e-3):
            raise EmbeddingError("向量归一化校验失败：输出向量不是单位向量")
        return array.tolist()


@lru_cache(maxsize=1)
def get_embedder() -> SentenceTransformerEmbedder:
    """进程内只创建一个 Embedder，模型权重在首次 encode 时加载。"""
    settings = get_settings()
    return SentenceTransformerEmbedder(
        model_name=settings.embedding_model_name,
        dimension=settings.embedding_dimension,
        batch_size=settings.embedding_batch_size,
        device=settings.embedding_device,
        max_length=settings.embedding_max_length,
        cache_dir=settings.model_cache_dir,
    )
