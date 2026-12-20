from app.retrieval.query_rewrite import (
    detect_company,
    detect_doc_type,
    detect_fiscal_year,
    detect_metric,
    detect_page_range,
    detect_unit,
    is_yoy_query,
    rewrite_query,
)


def test_company_and_year_extracted():
    plan = rewrite_query("比亚迪2024年营收")
    assert plan.company == "比亚迪"
    assert plan.fiscal_year == 2024


def test_company_alias():
    assert detect_company("CATL 固定资产") == "宁德时代"
    assert detect_company("BYD 净利润") == "比亚迪"
    assert detect_company("今天天气") is None


def test_year_variants_and_bounds():
    assert detect_fiscal_year("2025年度报告") == 2025
    assert detect_fiscal_year("2023 年报") == 2023
    assert detect_fiscal_year("2019年营收") is None  # 非法年份


def test_doc_type_and_unit():
    assert detect_doc_type("合并资产负债表年报") == "年报"
    assert detect_doc_type("回购公告") == "公告"
    assert detect_unit("营收多少亿元") == "亿元"
    assert detect_unit("净利润") is None


def test_multi_query_expansion():
    plan = rewrite_query("宁德时代2025年固定资产")
    assert plan.company == "宁德时代"
    assert plan.fiscal_year == 2025
    assert plan.raw_query in plan.queries
    assert len(plan.queries) >= 2
    assert any("宁德时代" in q and "2025年" in q for q in plan.queries)
    # 去重保序
    assert len(plan.queries) == len(set(plan.queries))


def test_rewrite_no_crash_on_irrelevant():
    plan = rewrite_query("今天天气怎么样")
    assert plan.company is None
    assert plan.fiscal_year is None
    assert not plan.has_filter
    assert plan.queries == ["今天天气怎么样"]


def test_metric_alias_maps_to_fact_table_metric():
    assert detect_metric("宁德时代总资产是多少") == "资产总额"
    assert detect_metric("营收同比增长") == "营业收入"
    assert detect_metric("扣非净利润") == "归属于上市公司股东的扣除非经常性损益的净利润"
    assert detect_metric("今天天气怎么样") is None
    plan = rewrite_query("比亚迪2024年总资产")
    assert plan.metric == "资产总额"


def test_metric_alias_respects_longer_account_terms():
    """短别名不能从更长科目词里被切出来，否则会用错事实直答。"""
    assert detect_metric("宁德时代2025年应收款项融资") is None
    assert detect_metric("其他应收款的期末余额") is None
    assert detect_metric("长期应收款是多少") is None
    assert detect_metric("应收款是多少") == "应收账款"


def test_report_section_hint_enters_focus_terms():
    plan = rewrite_query("宁德时代2025年年报合并资产负债表中「长期应收款」的期末余额是多少？")
    assert "合并资产负债表" in plan.focus_terms
    assert "长期应收款" in plan.focus_terms
    plan = rewrite_query("宁德时代2025年「长期应收款」是多少")
    assert "合并资产负债表" not in plan.focus_terms


def test_page_range_from_question():
    assert detect_page_range("见P177–P178固定资产") == (177, 178)
    assert detect_page_range("第193至194页的其他综合收益") == (193, 194)
    assert detect_page_range("P11的资产总额") == (11, 11)
    assert detect_page_range("2025年营业收入") is None
    assert rewrite_query("P177–P178固定资产").page_range == (177, 178)


def test_yoy_detection():
    assert is_yoy_query("营业收入同比增长多少")
    assert is_yoy_query("相比2023年净利润增长率")
    assert not is_yoy_query("营业收入是多少")


def test_report_filter_structure():
    """结构化过滤条件可构造（供 hybrid 使用）。"""
    from app.retrieval.filters import build_report_filter

    flt = build_report_filter(company="宁德时代", fiscal_year=2025)
    assert flt is not None and len(flt.must) == 2
    assert build_report_filter() is None
