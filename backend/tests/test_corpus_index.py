"""T19：公告/非表格章节索引的单元测试。"""

import math
from datetime import date

from qdrant_client import QdrantClient

from app.embedding.service import Embedder
from app.indexing.qdrant_store import QdrantStore
from app.indexing.service import index_sections
from app.ingestion.section_chunker import SectionChunk


class FakeEmbedder(Embedder):
    model_name = "BAAI/bge-m3"

    @property
    def dimension(self):
        return 4

    def encode(self, texts):
        out = []
        for i, text in enumerate(texts):
            v = [math.sin(i + j) for j in range(4)]
            norm = math.sqrt(sum(x * x for x in v))
            out.append([x / norm for x in v])
        return out


class FakeMeta:
    doc_id = "doc-test"
    source_file = "比亚迪_2026-10-08_公告_2026年9月产销快报_1225595402.pdf"
    company = "比亚迪"
    doc_type = "公告"
    fiscal_year = 2026
    publish_date = date(2026, 10, 8)
    unit = ""

    def model_copy(self, **kwargs):
        return self


def test_index_sections_writes_queryable_chunks():
    client = QdrantClient(location=":memory:")
    store = QdrantStore(
        client=client, collection="report_chunks_bge_m3_test", dimension=4
    )
    store.ensure_collection()
    embedder = FakeEmbedder()

    sections = [
        SectionChunk(section="正文", text="比亚迪2026年9月产销快报销量数据", page_start=1, page_end=1),
        SectionChunk(section="一、销量", text="本月销售新能源汽车", page_start=1, page_end=2),
    ]
    result = index_sections(sections, FakeMeta(), store, embedder)

    assert result.total == 2
    assert result.embedded == 2
    assert store.count() == 2

    points, _ = client.scroll(collection_name=store.collection, with_payload=True)
    for p in points:
        payload = p.payload
        assert payload["company"] == "比亚迪"
        assert payload["doc_type"] == "公告"
        assert payload["fiscal_year"] == 2026
        assert payload["source_file"] == FakeMeta.source_file
        assert payload["is_parent"] is False
        assert payload["parent_id"] == payload["chunk_id"]  # 指向自身


def test_index_sections_is_idempotent():
    client = QdrantClient(location=":memory:")
    store = QdrantStore(
        client=client, collection="report_chunks_bge_m3_test", dimension=4
    )
    store.ensure_collection()
    embedder = FakeEmbedder()
    sections = [SectionChunk(section="正文", text="回购进展公告", page_start=1, page_end=1)]

    first = index_sections(sections, FakeMeta(), store, embedder)
    second = index_sections(sections, FakeMeta(), store, embedder)

    assert first.embedded == 1
    assert second.embedded == 0
    assert second.skipped == 1
    assert store.count() == 1
