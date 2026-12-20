import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from app.embedding.service import (
    EmbeddingError,
    SentenceTransformerEmbedder,
    get_embedder,
    normalize_vector,
)


def test_normalize_vector_returns_unit_vector_and_rejects_zero():
    result = normalize_vector([3.0, 4.0])

    assert np.isclose(np.linalg.norm(result), 1.0)
    with pytest.raises(EmbeddingError, match="零向量"):
        normalize_vector([0.0, 0.0])


def test_get_embedder_returns_single_shared_instance():
    assert get_embedder() is get_embedder()


def test_model_load_failure_is_wrapped_with_clear_error(monkeypatch):
    def raise_error(*args, **kwargs):
        raise OSError("model not found")

    monkeypatch.setattr("sentence_transformers.SentenceTransformer", raise_error)
    embedder = SentenceTransformerEmbedder(model_name="invalid/model", dimension=4)

    with pytest.raises(EmbeddingError, match="模型加载失败"):
        embedder.encode(["测试文本"])


def test_encode_validates_dimension_and_normalization(monkeypatch):
    class FakeModel:
        max_seq_length = 8192

        def __init__(self, matrix):
            self.matrix = matrix

        def get_embedding_dimension(self):
            return self.matrix.shape[1]

        def encode(self, texts, **kwargs):
            return self.matrix

    normalized = np.tile(np.array([1.0, 0.0, 0.0, 0.0]), (2, 1))
    monkeypatch.setattr(
        "sentence_transformers.SentenceTransformer",
        lambda *args, **kwargs: FakeModel(normalized),
    )
    embedder = SentenceTransformerEmbedder(model_name="fake", dimension=4)

    vectors = embedder.encode(["第一条", "第二条"])

    assert len(vectors) == 2
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)

    unnormalized = np.full((1, 4), 2.0, dtype=np.float32)
    monkeypatch.setattr(
        "sentence_transformers.SentenceTransformer",
        lambda *args, **kwargs: FakeModel(unnormalized),
    )
    with pytest.raises(EmbeddingError, match="归一化校验失败"):
        SentenceTransformerEmbedder(model_name="fake", dimension=4).encode(["文本"])


def test_repeated_text_uses_vector_cache(monkeypatch):
    encode_calls = []

    class FakeModel:
        max_seq_length = 8192

        def get_embedding_dimension(self):
            return 4

        def encode(self, texts, **kwargs):
            encode_calls.append(list(texts))
            return np.tile(
                np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), (len(texts), 1)
            )

    monkeypatch.setattr(
        "sentence_transformers.SentenceTransformer", lambda *args, **kwargs: FakeModel()
    )
    embedder = SentenceTransformerEmbedder(model_name="fake", dimension=4)

    first = embedder.encode(["热点查询"])
    second = embedder.encode(["热点查询"])

    assert first == second
    assert len(encode_calls) == 1
    assert encode_calls[0] == ["热点查询"]


def test_concurrent_first_encode_loads_model_only_once(monkeypatch):
    load_count = 0
    counter_lock = threading.Lock()

    class FakeModel:
        max_seq_length = 8192

        def get_embedding_dimension(self):
            return 4

        def encode(self, texts, **kwargs):
            return np.tile(
                np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
                (len(texts), 1),
            )

    def factory(*args, **kwargs):
        nonlocal load_count
        with counter_lock:
            load_count += 1
        # 放大并发窗口，验证锁生效。
        time.sleep(0.05)
        return FakeModel()

    monkeypatch.setattr("sentence_transformers.SentenceTransformer", factory)
    embedder = SentenceTransformerEmbedder(model_name="fake", dimension=4)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: embedder.encode(["文本"]), range(8)))

    assert load_count == 1
    assert all(len(vectors) == 1 for vectors in results)

