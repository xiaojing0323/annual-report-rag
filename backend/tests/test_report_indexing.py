import math

import pytest
from qdrant_client import QdrantClient, models as qm

from app.core.config import DATA_DIR, get_settings
from app.embedding.service import Embedder, EmbeddingError
from app.indexing.qdrant_store import QdrantStore
from app.indexing.service import filter_by_report, index_report_table, report_point_id
from app.ingestion.annual_parser import parse_annual_pdf
from app.ingestion.metadata import build_metadata
from app.ingestion.table_chunker import chunk_balance_sheet

PDF_PATH = DATA_DIR / "annual_reports" / "raw" / "宁德时代_2025_年报.pdf"
DIM = 1024


class FakeEmbedder(Embedder):
    """确定性 1024 维归一化向量，避免测试加载 BGE-M3 权重。"""

    model_name = "BAAI/bge-m3"

    @property
    def dimension(self) -> int:
        return DIM

    def encode(self, texts):
        vectors = []
        for idx, text in enumerate(texts):
            base = [0.0] * DIM
            seed = sum(ord(ch) for ch in text) + idx
            for i in range(DIM):
                base[i] = math.sin(seed + i) * (1 if i % 2 else -1)
            norm = math.sqrt(sum(v * v for v in base))
            vectors.append([v / norm for v in base])
        return vectors


@pytest.fixture(scope="module")
def indexed():
    pages = parse_annual_pdf(PDF_PATH)
    metadata = build_metadata(PDF_PATH, pages=pages)
    parent = chunk_balance_sheet(pages, doc_id=metadata.doc_id, doc=PDF_PATH.name)

    client = QdrantClient(location=":memory:")
    store = QdrantStore(
        client=client,
        collection="report_chunks_bge_m3_test",
        dimension=DIM,
    )
    store.ensure_collection()
    result = index_report_table(parent, metadata, store, FakeEmbedder())
    return store, metadata, parent, result


def test_collection_created_with_dim_1024(indexed):
    store, _, _, _ = indexed
    info = store.client.get_collection(store.collection)
    vectors = info.config.params.vectors
    size = getattr(vectors, "size", None)
    assert size == DIM


def test_all_children_and_parent_written(indexed):
    store, metadata, parent, result = indexed
    # 6 子块 + 1 父块
    assert result.total == len(parent.children) + 1 == 7
    assert store.count() == 7
    assert result.vector_dim == DIM

    # 子块全部可 retrieve（point id 为 uuid5，业务 id 在 payload.chunk_id）
    point_ids = [report_point_id(child.child_id) for child in parent.children]
    points = store.retrieve_points(point_ids, with_vectors=False)
    assert set(points) == set(point_ids)
    assert {p.payload["chunk_id"] for p in points.values()} == {
        child.child_id for child in parent.children
    }


def test_parent_retrievable_by_parent_id(indexed):
    store, _, parent, _ = indexed
    # 父块 point id 由业务 id 映射，payload.parent_id 指向自身业务 id，is_parent=True
    point = store.get_point(report_point_id(parent.id), with_vectors=False)
    assert point is not None
    assert point.payload["is_parent"] is True
    assert point.payload["parent_id"] == parent.id
    assert point.payload["chunk_id"] == parent.id

    # 子块的 parent_id 指向父块业务 id
    child = parent.children[0]
    child_point = store.get_point(report_point_id(child.child_id), with_vectors=False)
    assert child_point.payload["is_parent"] is False
    assert child_point.payload["parent_id"] == parent.id


def test_payload_indexes_registered():
    """用 MagicMock 验证 ensure_collection 为年报字段注册了 payload 索引。"""
    from unittest.mock import MagicMock

    from qdrant_client.http import models as qm

    client = MagicMock()
    client.collection_exists.return_value = False
    info = MagicMock()
    info.config.params.vectors = qm.VectorParams(size=DIM, distance=qm.Distance.COSINE)
    info.payload_schema = {}
    client.get_collection.return_value = info

    store = QdrantStore(
        client=client,
        collection="report_chunks_bge_m3",
        dimension=DIM,
    )
    store.ensure_collection()

    created_fields = {
        call.kwargs["field_name"]
        for call in client.create_payload_index.call_args_list
    }
    assert {
        "company",
        "fiscal_year",
        "doc_type",
        "parent_id",
        "page_start",
        "is_parent",
    }.issubset(created_fields)


def test_filter_company_and_fiscal_year(indexed):
    store, _, _, _ = indexed
    matched = store.search(
        query_vector=[0.0] * DIM,
        limit=10,
        query_filter=filter_by_report(company="宁德时代", fiscal_year=2025),
    )
    assert len(matched) == 7

    other = store.search(
        query_vector=[0.0] * DIM,
        limit=10,
        query_filter=filter_by_report(company="比亚迪", fiscal_year=2025),
    )
    assert other == []


def test_index_is_idempotent(indexed):
    store, metadata, parent, _ = indexed
    # 重复索引：内容未变，全部 skipped，总数不变
    result = index_report_table(parent, metadata, store, FakeEmbedder())
    assert result.embedded == 0
    assert result.skipped == result.total
    assert store.count() == 7


def test_model_mismatch_raises(indexed):
    store, metadata, parent, _ = indexed

    class OtherEmbedder(FakeEmbedder):
        model_name = "other/model"

    with pytest.raises(EmbeddingError, match="模型与 collection 不一致"):
        index_report_table(parent, metadata, store, OtherEmbedder())


def test_health_report_index_uses_real_count(indexed):
    """health 读取实测 chunk 数（通过 monkeypatch 注入本地 store）。"""
    from types import SimpleNamespace

    from app.api import health as health_api
    from app.indexing import qdrant_store

    store, _, _, _ = indexed
    monkeypatch = pytest.MonkeyPatch()
    test_collection = store.collection

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        @property
        def client(self):
            return store.client

        def count(self):
            return store.count()

    fake_settings = SimpleNamespace(
        report_collection=test_collection,
        embedding_dimension=DIM,
    )
    # health.check_report_index 内部延迟 import qdrant_store.QdrantStore
    monkeypatch.setattr(qdrant_store, "QdrantStore", FakeStore)
    monkeypatch.setattr(health_api, "get_settings", lambda: fake_settings)
    try:
        info = health_api.check_report_index()
        assert info.collection == test_collection
        assert info.chunk_count == 7
        assert info.status == "ok"
    finally:
        monkeypatch.undo()
