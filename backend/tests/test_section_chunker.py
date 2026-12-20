import json
from datetime import date
from pathlib import Path

import pytest

from app.core.config import DATA_DIR
from app.ingestion.annual_parser import parse_annual_pdf
from app.ingestion.metadata import build_metadata, extract_unit, load_manifest
from app.ingestion.section_chunker import chunk_sections

RAW_DIR = DATA_DIR / "annual_reports" / "raw"
PDF_PATH = RAW_DIR / "宁德时代_2025_年报.pdf"


@pytest.fixture(scope="module")
def pages():
    return parse_annual_pdf(PDF_PATH)


@pytest.fixture(scope="module")
def metadata(pages):
    return build_metadata(PDF_PATH, pages=pages)


@pytest.fixture(scope="module")
def chunks(pages):
    return chunk_sections(pages)


def test_p111_section_exact(chunks):
    """存在覆盖 P111 的块，section 精确为「二、财务报表 / 1、合并资产负债表」。"""
    matched = [
        chunk
        for chunk in chunks
        if chunk.page_start <= 111 <= chunk.page_end
        and chunk.section == "二、财务报表 / 1、合并资产负债表"
    ]
    assert matched, "未找到 P111 的资产负债表节"


def test_metadata_from_manifest_and_title(metadata):
    assert metadata.company == "宁德时代"
    assert metadata.fiscal_year == 2025
    assert metadata.publish_date == date(2026, 3, 10)
    assert metadata.doc_type == "年报"


def test_unit_filled_as_qianyuan(chunks, metadata):
    # 块级单位（P11/P111 表格内「单位：千元」）
    assert any(chunk.unit == "千元" for chunk in chunks)
    # 文档级单位
    assert metadata.unit == "千元"


def test_page_ranges_valid(chunks):
    assert chunks
    assert all(1 <= c.page_start <= c.page_end <= 232 for c in chunks)


def test_section_path_hierarchy(chunks):
    """section 由标题层级路径构成，含「 / 」的块应是多层级标题。"""
    nested = [c.section for c in chunks if " / " in c.section]
    assert any("财务报表" in section for section in nested)


def test_extract_unit_empty():
    assert extract_unit("无单位信息") == ""
    assert extract_unit("单位：千元") == "千元"


def test_sample_output_p105_to_p115(chunks, metadata):
    """切分产物样例写入 data/chunks/sections_catl2025_sample.json（P105–P115）。"""
    sample = [
        chunk.to_dict()
        for chunk in chunks
        if chunk.page_start <= 115 and chunk.page_end >= 105
    ]
    assert sample
    out_path = DATA_DIR / "chunks" / "sections_catl2025_sample.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "doc_id": metadata.doc_id,
                "company": metadata.company,
                "fiscal_year": metadata.fiscal_year,
                "publish_date": metadata.publish_date.isoformat(),
                "chunks": sample,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    assert out_path.exists()


def test_manifest_has_cat2025():
    entries = load_manifest()
    cat2025 = [e for e in entries if e.get("file") == "宁德时代_2025_年报.pdf"]
    assert len(cat2025) == 1
    assert cat2025[0]["date"] == "2026-03-10"
