"""焦点科目词召回：query_rewrite 提取 + BM25 整词 + RRF 加权融合。"""

import pytest

from app.retrieval.bm25 import BM25Index, tokenize
from app.retrieval.hybrid import rrf_fuse
from app.retrieval.query_rewrite import (
    detect_focus_terms,
    expand_synonym_terms,
    rewrite_query,
)


def test_detect_focus_terms():
    q = "宁德时代2025年年报中「应收票据」的期末余额是多少？"
    assert detect_focus_terms(q) == ["应收票据"]
    assert detect_focus_terms('比亚迪"营业收入"是多少') == ["营业收入"]
    assert detect_focus_terms("应收票据的期末余额") == []


def test_detect_long_section_focus_term():
    """OCI 附注小节名（17 字）不能被 16 字上限截断，否则长小节题无法进焦点路。"""
    q = "宁德时代2025年P193–P194其他综合收益附注中，利润表口径下「一、不能重分类进损益的其他综合收益」的本期所得税前发生额是多少？"
    assert "一、不能重分类进损益的其他综合收益" in detect_focus_terms(q)


def test_rewrite_query_populates_focus_terms():
    plan = rewrite_query("宁德时代2025年年报中「应收票据」的期末余额是多少？")
    assert plan.focus_terms == ["应收票据"]
    assert plan.company == "宁德时代"
    assert plan.fiscal_year == 2025


def test_tokenize_keeps_accounting_term_whole():
    terms = ["应收票据"]
    tokens = tokenize("应收票据 333,512,927 应收账款", keep_terms=terms)
    assert "应收票据" in tokens  # 整词，不是 jieba 的「应收」「票据」
    assert "333,512,927" in tokens
    assert "应收账款" not in tokens  # 不在词典里，走 jieba 拆分


def test_bm25_index_uses_keep_terms():
    idx = BM25Index(keep_terms=["应收票据"])
    idx.build([
        {"point_id": "p1", "chunk_id": "c1", "text": "应收票据 期末余额"},
        {"point_id": "p2", "chunk_id": "c2", "text": "货币资金 期末余额"},
    ])
    ranked = idx.search("应收票据", top_k=2)
    assert ranked[0][0] == "p1"


def test_rrf_fuse_focus_weight():
    a = [("p1", 1.0)]  # 主路：p1 第一
    b = [("p2", 1.0)]  # Dense 路：p2 第一
    focus = [("p2", 1.0)]  # 焦点路：p2 第一
    plain = rrf_fuse(a, b, focus, focus_weight=1.0)
    boosted = rrf_fuse(a, b, focus, focus_weight=3.0)
    # 焦点路加权后 p2 相对 p1 的优势变大
    gap_plain = dict(plain)["p2"] - dict(plain)["p1"]
    gap_boost = dict(boosted)["p2"] - dict(boosted)["p1"]
    assert gap_boost > gap_plain


def test_synonym_expansion_adds_canonical_focus():
    # 无引号口语题：裸「营收」→ 补规范词「营业收入」作焦点
    plan = rewrite_query("宁德时代2025年营收是多少？")
    assert "营业收入" in plan.focus_terms
    # 「」内别名也扩展
    plan2 = rewrite_query('宁德时代「净利」是多少？')
    assert "净利润" in plan2.focus_terms
    # 已是规范词不重复
    extras = expand_synonym_terms("营业收入", ["营业收入"])
    assert "营业收入" not in extras


def test_synonym_expansion_longest_alias_first():
    # 「归母净利润」应映射到「归属于母公司股东的净利润」（子串「净利润」也会补，
    # 多一路召回无害），关键是长别名规范词必须在
    extras = expand_synonym_terms("归母净利润", [])
    assert "归属于母公司股东的净利润" in extras


def test_synonym_expansion_no_false_positive():
    # 无关查询不应凭空产生焦点词
    assert expand_synonym_terms("公司员工人数是多少", []) == []


def test_rrf_fuse_two_way_unchanged():
    a = [("p1", 1.0), ("p2", 0.5)]
    b = [("p2", 1.0), ("p1", 0.5)]
    r = rrf_fuse(a, b)
    assert r[0][0] == "p1" and r[1][0] == "p2"
