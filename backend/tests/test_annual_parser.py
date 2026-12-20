import json
import re
import time
from pathlib import Path

import pytest

from app.core.config import DATA_DIR
from app.ingestion.annual_parser import (
    AnnualParseError,
    make_doc_id,
    parse_annual_pdf,
)

RAW_DIR = DATA_DIR / "annual_reports" / "raw"
ANATOMY_PATH = DATA_DIR / "annual_reports" / "anatomy" / "pages_text.json"
PDF_PATH = RAW_DIR / "宁德时代_2025_年报.pdf"


def _squash(text: str) -> str:
    """anatomy 文本为去空白的线性化文本，比对时统一折叠所有空白。"""
    return re.sub(r"\s+", "", text)


@pytest.fixture(scope="module")
def anatomy_pages() -> list[str]:
    return json.loads(ANATOMY_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def parsed_pages():
    started = time.perf_counter()
    pages = parse_annual_pdf(PDF_PATH)
    elapsed_ms = round((time.perf_counter() - started) * 1000)

    # 实测记录：页数与耗时（任务输出要求）
    report_path = DATA_DIR / "reports" / "parse_report_catl2025.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(
            {
                "pdf": PDF_PATH.name,
                "doc_id": make_doc_id(PDF_PATH),
                "page_count": len(pages),
                "elapsed_ms": elapsed_ms,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return pages


def test_parse_returns_232_pages(parsed_pages):
    assert len(parsed_pages) == 232


def test_page_order_starts_at_one(parsed_pages):
    assert [page["page"] for page in parsed_pages] == list(range(1, 233))


def test_doc_id_stable_and_shared(parsed_pages):
    expected = make_doc_id(PDF_PATH)
    assert parsed_pages[0]["doc_id"] == expected
    assert {page["doc_id"] for page in parsed_pages} == {expected}


def test_prefix_matches_anatomy(parsed_pages, anatomy_pages):
    # 均匀抽样 12 页（含封面、财务报表 P111、签字页 P101），验证无页序偏移
    sample_indexes = [0, 1, 25, 50, 75, 100, 101, 110, 150, 180, 200, 231]
    for index in sample_indexes:
        anatomy = _squash(anatomy_pages[index])
        parsed = _squash(parsed_pages[index]["text"])
        prefix_len = min(len(anatomy), len(parsed), 40)
        assert anatomy[:prefix_len] == parsed[:prefix_len], (
            f"第 {index + 1} 页文本前缀不一致"
        )


def test_no_empty_page_except_cover_and_signature(parsed_pages):
    short_pages = [
        page["page"] for page in parsed_pages if len(_squash(page["text"])) < 200
    ]
    assert short_pages == [1, 101]


def test_corrupt_pdf_raises(tmp_path: Path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nthis is not a valid pdf\n%%EOF")
    with pytest.raises(AnnualParseError, match="PDF 解析失败"):
        parse_annual_pdf(broken)


def test_missing_file_raises(tmp_path: Path):
    with pytest.raises(AnnualParseError, match="PDF 文件不存在"):
        parse_annual_pdf(tmp_path / "missing.pdf")
