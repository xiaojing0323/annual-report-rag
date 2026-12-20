import json
import uuid
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app.db.models import FinancialFact
from app.db.session import init_db
from app.ingestion.models import AnnualReportChunk, make_chunk_id

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "data" / "annual_reports" / "anatomy" / "sample_parent_child_chunks.json"


def _load_child_chunk_payload() -> dict:
    """用 anatomy 样例子块字段 + 父级元数据构造 chunk 输入。"""
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    child = sample["children"][0]
    return {
        "doc_id": sample["doc"],
        "company": "宁德时代",
        "doc_type": "年报",
        "fiscal_year": 2025,
        "publish_date": date.fromisoformat(sample["disclosure_date"]),
        "section": child["section_hint"],
        "page_start": child["page_start"],
        "page_end": child["page_end"],
        "unit": sample["unit"],
        "parent_id": child["parent_id"],
        "is_table": True,
        "text": child["text"],
    }


def test_chunk_from_sample_child():
    payload = _load_child_chunk_payload()
    chunk = AnnualReportChunk(**payload)
    assert chunk.unit == "千元"
    assert chunk.parent_id == payload["parent_id"]
    assert chunk.page_start == payload["page_start"]
    assert chunk.doc_type == "年报"


def test_chunk_id_stable_uuid5():
    payload = _load_child_chunk_payload()
    first = AnnualReportChunk(**payload)
    second = AnnualReportChunk(**payload)
    assert first.id == second.id
    assert first.id == make_chunk_id(
        payload["doc_id"], payload["page_start"], payload["section"]
    )
    assert uuid.UUID(first.id).version == 5
    changed = AnnualReportChunk(**{**payload, "section": "其他章节"})
    assert changed.id != first.id


def test_chunk_rejects_invalid_page_range():
    payload = _load_child_chunk_payload()
    payload["page_end"] = payload["page_start"] - 1
    with pytest.raises(ValidationError):
        AnnualReportChunk(**payload)


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'facts.db'}"


def test_create_all_and_columns(db_url: str):
    init_db(db_url)
    engine = create_engine(db_url)
    with engine.connect() as connection:
        rows = connection.execute(text("PRAGMA table_info(financial_facts)")).fetchall()
    columns = [row[1] for row in rows]
    assert columns == [
        "id", "company", "fiscal_year", "metric", "value",
        "unit", "scope", "page_start", "page_end", "source_quote",
    ]


def _insert_fact(engine, **overrides):
    row = {
        "id": str(uuid.uuid4()),
        "company": "宁德时代",
        "fiscal_year": 2025,
        "metric": "营业收入",
        "value": 362013.0,
        "unit": "千元",
        "scope": "合并",
    }
    row.update(overrides)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO financial_facts "
                "(id, company, fiscal_year, metric, value, unit, scope) "
                "VALUES (:id, :company, :fiscal_year, :metric, :value, :unit, :scope)"
            ),
            row,
        )
    return row


def test_unique_company_year_metric_scope(db_url: str):
    init_db(db_url)
    engine = create_engine(db_url)
    _insert_fact(engine)
    with pytest.raises(IntegrityError):
        _insert_fact(engine)  # 同键、不同 id，唯一约束必须拦截


def test_scope_participates_in_unique_key(db_url: str):
    init_db(db_url)
    engine = create_engine(db_url)
    _insert_fact(engine, scope="合并")
    _insert_fact(engine, scope="母公司")  # scope 不同应允许
