import math

import pytest
from qdrant_client import QdrantClient

from app.core.config import DATA_DIR
from app.embedding.service import Embedder
from app.indexing.qdrant_store import QdrantStore
from app.indexing.service import index_report_table
from app.ingestion.annual_parser import parse_annual_pdf
from app.ingestion.metadata import build_metadata
from app.ingestion.table_chunker import chunk_balance_sheet
from app.retrieval.bm25 import BM25Index, tokenize
from app.retrieval.hybrid import HybridRetriever, boost_by_page_range, rrf_fuse

PDF_PATH = DATA_DIR / "annual_reports" / "raw" / "宁德时代_2025_年报.pdf"
DIM = 1024
QUERY = "宁德时代 2025 合并资产负债表 固定资产"


class FakeEmbedder(Embedder):
    """确定性 1024 维向量；让"固定资产"查询偏向含该词的文本。"""

    model_name = "BAAI/bge-m3"

    @property
    def dimension(self) -> int:
        return DIM

    def encode(self, texts):
        out = []
        for text in texts:
            # 用关键词命中数制造可分性，其余用确定性 sin 向量
            boost = 2.0 if "固定资产" in text else 0.0
            v = [math.sin(sum(map(ord, text)) + j) + (boost if j < 3 else 0.0) for j in range(DIM)]
            norm = math.sqrt(sum(x * x for x in v))
            out.append([x / norm for x in v])
        return out


@pytest.fixture(scope="module")
def retriever():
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
    index_report_table(parent, metadata, store, FakeEmbedder())

    r = HybridRetriever(store, FakeEmbedder(), top_k=10, top_n=5)
    r.build_bm25(company="宁德时代", fiscal_year=2025)
    return r


def test_bm25_and_dense_return_top_k(retriever):
    r = retriever
    bm25 = r._bm25.search(QUERY, top_k=10)
    dense = r._dense_search(QUERY, company="宁德时代", fiscal_year=2025)
    assert 0 < len(bm25) <= 10
    assert 0 < len(dense) <= 10
    # 分数与 chunk_id 可打印
    assert isinstance(bm25[0][0], str) and isinstance(bm25[0][1], float)
    assert isinstance(dense[0][0], str) and isinstance(dense[0][1], float)


def test_rrf_deterministic(retriever):
    a = [(f"p{i}", 1.0 / (i + 1)) for i in range(8)]
    b = [(f"p{i}", 1.0 / (8 - i)) for i in range(8)]
    assert rrf_fuse(a, b) == rrf_fuse(a, b)


def test_hybrid_result_deterministic(retriever):
    first = retriever.search(QUERY, company="宁德时代", fiscal_year=2025)
    second = retriever.search(QUERY, company="宁德时代", fiscal_year=2025)
    assert [c.point_id for c in first.chunks] == [c.point_id for c in second.chunks]
    assert [c.score for c in first.chunks] == [c.score for c in second.chunks]


def test_hits_p111_p113_with_parent_header_and_unit(retriever):
    result = retriever.search(QUERY, company="宁德时代", fiscal_year=2025)
    assert result.chunks
    # 命中资产负债表子块（页码在 P111–P113）
    assert any(111 <= c.page_start <= 113 for c in result.chunks)
    for chunk in result.chunks:
        parent_text = chunk.parent.get("raw_text", "")
        assert "项目" in parent_text  # 表头
        assert chunk.parent.get("unit") == "千元"  # 单位
        assert chunk.parent_id


def test_top_n_limit(retriever):
    result = retriever.search(QUERY, company="宁德时代", fiscal_year=2025)
    assert len(result.chunks) <= 5
    assert result.top_k == 10
    assert result.top_n == 5


def test_page_range_soft_boost_reorders_candidates():
    fused = [("p_near", 0.020), ("p_far", 0.025)]
    payloads = {
        "p_near": {"page_start": 177, "page_end": 178},
        "p_far": {"page_start": 200, "page_end": 201},
    }
    result = boost_by_page_range(fused, payloads, (177, 178), weight=1.5)
    assert result[0][0] == "p_near"
    assert boost_by_page_range(fused, payloads, None) == fused


def test_tokenize_keeps_numbers():
    tokens = tokenize("固定资产 333,512,927 宁德时代")
    assert "333,512,927" in tokens
    assert "固定资产" in tokens


def test_bm25_index_empty_query():
    idx = BM25Index()
    idx.build([{"point_id": "p1", "chunk_id": "c1", "text": "货币资金"}])
    assert idx.search("") == []


def test_hybrid_empty_query_raises(retriever):
    with pytest.raises(Exception, match="查询不能为空"):
        retriever.search("  ")


def test_bm25_results_filtered_by_company_and_year(retriever):
    """BM25 全量语料下，融合前按 company/fiscal_year 过滤，避免混入其他公司。"""
    r = retriever
    # 用 method 直接判定 payload 匹配，不修改共享 fixture
    catl_points = [
        pid for pid, p in r._payload_by_point.items()
        if p.get("company") == "宁德时代" and p.get("fiscal_year") == 2025
    ]
    assert catl_points, "fixture 应含宁德 2025 的点"
    pid = catl_points[0]
    assert r._payload_matches_filter(pid, "宁德时代", 2025)
    assert r._payload_matches_filter(pid, None, None)
    assert not r._payload_matches_filter(pid, "比亚迪", 2025)
    assert not r._payload_matches_filter(pid, "宁德时代", 2023)
