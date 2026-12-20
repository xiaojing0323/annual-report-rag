"""T15 结构化事实抽取、SQLite 幂等写入与 /api/facts 验收测试。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import FinancialFact
from app.db.session import get_db, get_session_factory, init_db
from app.facts import extract_facts, get_fact, upsert_facts, yoy
from app.main import app


@pytest.fixture
def facts_db(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'facts.db'}"
    init_db(url)
    session: Session = get_session_factory(url)()
    try:
        yield url, session
    finally:
        session.close()


def test_extract_catl2025_facts_from_real_documents():
    facts = extract_facts("宁德时代", 2025)
    current = {fact.metric: fact for fact in facts if fact.fiscal_year == 2025}

    assert len(current) >= 5
    assert all(fact.company == "宁德时代" for fact in facts)
    assert all(fact.page_start and fact.page_start > 0 for fact in facts)
    assert all(fact.source_quote for fact in facts)
    assert {fact.fiscal_year for fact in facts} == {2024, 2025}
    # 千元不得被写成元；仅每股收益按原文使用元/股。
    assert all(
        fact.unit == "元/股" if fact.metric == "基本每股收益" else fact.unit == "千元"
        for fact in facts
    )

    expected = {
        "营业收入": 423_701_834.0,
        "净利润": 76_786_309.0,
        "固定资产": 146_400_592.0,
        "货币资金": 333_512_927.0,
        "资产总计": 974_827_544.0,
    }
    for metric, value in expected.items():
        assert current[metric].value == value
        assert current[metric].unit == "千元"
    assert current["固定资产"].page_start == 111
    assert current["营业收入"].page_start == 116
    assert current["净利润"].page_start == 117
    assert current["基本每股收益"].unit == "元/股"

    previous_revenue = next(
        fact.value for fact in facts
        if fact.fiscal_year == 2024 and fact.metric == "营业收入"
    )
    assert previous_revenue == 362_012_554.0


def test_upsert_is_idempotent_and_yoy_is_sql_computed(facts_db):
    _url, session = facts_db
    facts = extract_facts("宁德时代", 2025)

    first = upsert_facts(session, facts)
    assert first["inserted"] == len(facts)
    assert session.scalar(select(func.count()).select_from(FinancialFact)) == len(facts)

    second = upsert_facts(session, facts)
    assert second == {"inserted": 0, "updated": len(facts), "total": len(facts)}
    assert session.scalar(select(func.count()).select_from(FinancialFact)) == len(facts)

    result = yoy(session, "宁德时代", "营业收入", 2025, 2024)
    assert result is not None
    assert result["computed_by"] == "sql"
    assert result["value"] == 423_701_834.0
    assert result["base_value"] == 362_012_554.0
    assert result["yoy_pct"] == pytest.approx(
        (423_701_834.0 - 362_012_554.0) / 362_012_554.0 * 100, rel=1e-9
    )
    assert result["yoy_pct"] == pytest.approx(17.0406, abs=1e-3)
    assert result["unit"] == "千元"
    assert result["source_page"] == 116
    assert result["base_source_page"] == 116

    missing = yoy(session, "宁德时代", "不存在指标", 2025, 2024)
    assert missing is None


def test_get_fact_returns_source_page_and_none_for_missing(facts_db):
    _url, session = facts_db
    upsert_facts(session, extract_facts(company="宁德时代", fiscal_year=2025))
    fact = get_fact(session, "宁德时代", 2025, "固定资产")
    assert fact is not None
    assert fact["value"] == 146_400_592.0
    assert fact["unit"] == "千元"
    assert fact["source_page"] in (111, 112)
    assert "固定资产" in fact["source_quote"]
    assert get_fact(session, "宁德时代", 1999, "固定资产") is None


def test_facts_api_returns_value_unit_source_page_and_sql_yoy(facts_db):
    from fastapi.testclient import TestClient

    from app.db.session import get_db
    from app.main import app

    _url, session = facts_db
    upsert_facts(session, extract_facts(company="宁德时代", fiscal_year=2025))
    app.dependency_overrides[get_db] = lambda: session
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/facts",
                json={
                    "company": "宁德时代",
                    "fiscal_year": 2025,
                    "metric": "营业收入",
                },
            )
            assert response.status_code == 200
            body = response.json()
            assert body["mode"] == "fact"
            assert body["value"] == 423701834.0
            assert body["unit"] == "千元"
            assert body["source_page"] == 116

            yoy_response = client.post(
                "/api/facts",
                json={
                    "company": "宁德时代",
                    "fiscal_year": 2025,
                    "metric": "营业收入",
                    "compare_year": 2024,
                },
            )
            assert yoy_response.status_code == 200
            yoy_body = yoy_response.json()
            assert yoy_body["mode"] == "yoy"
            assert yoy_body["computed_by"] == "sql"
            assert yoy_body["yoy_pct"] == pytest.approx(17.0406, abs=1e-3)
            assert yoy_body["source_page"] == 116
            assert yoy_body["base_value"] == 362012554.0

            listing = client.get("/api/facts", params={"company": "宁德时代"})
            assert listing.status_code == 200
            assert listing.json()["count"] == 24

            missing = client.post(
                "/api/facts",
                json={
                    "company": "宁德时代",
                    "fiscal_year": 2025,
                    "metric": "不存在指标",
                },
            )
            assert missing.status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_extractor_rejects_wrong_unit():
    from app.facts.extractor import extract_balance_sheet_facts

    bad_source = {
        "parent_text": "1、合并资产负债表 单位：元 项目 期末余额 期初余额 货币资金 100 90",
        "unit": "元",
        "page_start": 1,
        "page_end": 1,
        "children": [],
    }
    with pytest.raises(ValueError, match="千元"):
        extract_balance_sheet_facts("测试公司", 2025, bad_source)


def test_t21_six_reports_cover_two_companies_and_four_years():
    from app.facts import extract_all_facts, extract_all_reports

    bundles = extract_all_reports()
    facts = extract_all_facts()

    assert len(bundles) == 6
    assert {bundle["company"] for bundle in bundles} == {"宁德时代", "比亚迪"}
    assert {bundle["fiscal_year"] for bundle in bundles} == {2023, 2024, 2025}
    assert all(bundle["management_discussion"]["page"] > 0 for bundle in bundles)
    assert all(fact.page_start and fact.page_start > 0 for fact in facts)
    assert all(fact.source_quote and "单位：" in fact.source_quote for fact in facts)

    for company in ("宁德时代", "比亚迪"):
        years = {fact.fiscal_year for fact in facts if fact.company == company}
        assert {2022, 2023, 2024, 2025} <= years
        metrics = {fact.metric for fact in facts if fact.company == company}
        assert {"营业收入", "归属于上市公司股东的净利润", "固定资产", "货币资金"} <= metrics

    revenue_2022 = [
        fact for fact in facts
        if fact.fiscal_year == 2022 and fact.metric == "营业收入"
    ]
    assert len(revenue_2022) == 2
    assert all("2023_年报" in next(
        bundle["source_file"] for bundle in bundles
        if bundle["company"] == fact.company
    ) for fact in revenue_2022)


def test_t21_yoy_uses_sql_for_both_companies_and_mixed_units(facts_db):
    _url, session = facts_db
    from app.facts import extract_all_facts

    upsert_facts(session, extract_all_facts())

    catl = yoy(session, "宁德时代", "营业收入", 2025, 2024)
    assert catl is not None
    assert catl["computed_by"] == "sql"
    assert catl["yoy_pct"] == pytest.approx(17.0406, abs=1e-3)
    assert catl["unit"] == "千元"

    catl_old = yoy(session, "宁德时代", "营业收入", 2024, 2023)
    assert catl_old is not None
    assert catl_old["unit"] == "千元"
    assert catl_old["base_unit"] == "万元"
    assert catl_old["normalized_unit"] == "元"
    assert catl_old["current_normalized_value"] == pytest.approx(362_012_554_000.0)
    assert catl_old["base_normalized_value"] == pytest.approx(400_917_044_900.0)
    assert catl_old["yoy_pct"] == pytest.approx(-9.7039, abs=1e-3)

    byd = yoy(session, "比亚迪", "营业收入", 2025, 2024)
    assert byd is not None
    assert byd["computed_by"] == "sql"
    assert byd["yoy_pct"] == pytest.approx(3.4568, abs=1e-3)
    assert byd["unit"] == byd["base_unit"] == "元"


def test_t21_generated_report_and_snapshot():
    import json

    from app.core.config import DATA_DIR

    report = json.loads(
        (DATA_DIR / "reports" / "facts_extraction_report.json").read_text(encoding="utf-8")
    )
    snapshot = json.loads(
        (DATA_DIR / "reports" / "financial_facts_snapshot.json").read_text(encoding="utf-8")
    )
    assert report["companies"] == ["宁德时代", "比亚迪"]
    assert report["years"] == [2022, 2023, 2024, 2025]
    assert len(report["coverage"]) == 6
    assert all(item["fact_count"] > 0 for item in report["coverage"])
    assert report["extraction"]["all_have_source_page"] is True
    assert len(snapshot["facts"]) == report["extraction"]["fact_count"]
    assert set(snapshot["management_discussion_evidence"]) == {"宁德时代", "比亚迪"}
