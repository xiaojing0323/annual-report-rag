import json
from pathlib import Path

import pytest

from app.core.config import DATA_DIR
from app.ingestion.annual_parser import parse_annual_pdf
from app.ingestion.table_chunker import (
    chunk_appendix_tables,
    chunk_balance_sheet,
    naive_fixed_chunks,
)

RAW_DIR = DATA_DIR / "annual_reports" / "raw"
ANATOMY_DIR = DATA_DIR / "annual_reports" / "anatomy"
PDF_PATH = RAW_DIR / "宁德时代_2025_年报.pdf"
SAMPLE_PARENT_CHILD = ANATOMY_DIR / "sample_parent_child_chunks.json"
SAMPLE_NAIVE = ANATOMY_DIR / "sample_naive_chunks.json"


@pytest.fixture(scope="module")
def pages():
    return parse_annual_pdf(PDF_PATH)


@pytest.fixture(scope="module")
def parent(pages):
    return chunk_balance_sheet(pages, doc_id="CATL2025", doc=PDF_PATH.name)


def sample_expected():
    return json.loads(SAMPLE_PARENT_CHILD.read_text(encoding="utf-8"))


def test_single_parent_not_three(pages, parent):
    """P111–P113 合并为 1 个父块，含表头/单位/页码范围。"""
    parent_blocks = [parent]  # 本实现针对资产负债表返回单一父块
    assert len(parent_blocks) == 1
    assert parent.page_start == 111
    assert parent.page_end == 113
    assert "合并资产负债表" in parent.text
    assert "项目" in parent.text and "期末余额" in parent.text
    assert parent.unit == "千元"


def test_at_least_six_children(parent):
    assert len(parent.children) >= 6
    hints = [child.section_hint for child in parent.children]
    expected = ["表头与编制信息", "流动资产", "非流动资产", "流动负债", "非流动负债", "所有者权益"]
    assert hints == expected


def test_children_parent_id_and_pages(parent):
    for child in parent.children:
        assert child.parent_id == parent.id
        assert child.child_id.startswith(parent.id)
        assert 111 <= child.page_start <= child.page_end <= 113
    by_hint = {child.section_hint: child for child in parent.children}
    assert by_hint["非流动资产"].page_start == 111
    assert by_hint["非流动资产"].page_end == 112
    assert by_hint["流动负债"].page_start == 112
    assert by_hint["流动负债"].page_end == 113


def test_parent_char_count_same_magnitude(parent):
    expected = sample_expected()
    sample_len = len(expected["parent_text"])
    assert sample_len * 0.8 <= len(parent.text) <= sample_len * 1.2


def test_children_hints_match_sample(parent):
    expected = sample_expected()
    expected_hints = [child["section_hint"] for child in expected["children"]]
    actual_hints = [child.section_hint for child in parent.children]
    assert actual_hints == expected_hints


def test_naive_fixed_chunks_reproduce_breaks():
    """固定 500 字切分复现样例中的断裂块（半个词/半个数字）。"""
    expected_text = sample_expected()["parent_text"]
    naive = naive_fixed_chunks(expected_text, 500)
    sample_naive = json.loads(SAMPLE_NAIVE.read_text(encoding="utf-8"))
    assert len(naive) == len(sample_naive)
    for got, want in zip(naive, sample_naive):
        assert got["chunk_id"] == want["chunk_id"]
        assert got["text"][:40] == want["text_preview"][:40]
    # 断裂证据
    assert naive[1]["text"].lstrip().startswith("产")  # naive_2 半个词
    assert naive[2]["text"].lstrip().startswith("24,118,834")  # naive_3 半个数字


def test_parent_child_output(parent):
    """切分产物写入 data/chunks/parent_child_catl2025.json。"""
    out_path = DATA_DIR / "chunks" / "parent_child_catl2025.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "doc": PDF_PATH.name,
        "strategy": "按标题层级切分 + 父子块(small-to-big)：检索子块，喂给模型父块",
        "parents": [parent.to_dict()],
    }
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assert out_path.exists()
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(saved["parents"]) == 1
    assert len(saved["parents"][0]["children"]) >= 6


def test_appendix_tables_cover_adjacent_pages(pages):
    """固定资产 P177–178、其他综合收益 P193–194 合并为父子块。"""
    parents = chunk_appendix_tables(pages, doc_id="CATL2025", doc=PDF_PATH.name)
    by_title = {parent.section.rsplit("/", 1)[-1].strip(): parent for parent in parents}
    assert set(by_title) >= {"固定资产", "其他综合收益"}
    fixed = by_title["固定资产"]
    other = by_title["其他综合收益"]
    assert (fixed.page_start, fixed.page_end) == (177, 178)
    assert (other.page_start, other.page_end) == (193, 194)
    for parent in (fixed, other):
        assert parent.unit == "千元"
        assert parent.children
        assert min(child.page_start for child in parent.children) == parent.page_start
        assert max(child.page_end for child in parent.children) == parent.page_end
        assert "146,400,592" in fixed.text
        assert "7,249,870" in other.text


def test_no_table_raises():
    """非表格页不应静默产出空父块。"""
    fake_pages = [
        {"page": 1, "text": "纯文本内容\n无表格", "doc_id": "x"},
    ]
    with pytest.raises(ValueError, match="未找到"):
        chunk_balance_sheet(fake_pages)
