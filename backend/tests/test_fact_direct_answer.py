"""结构化事实直答：命中事实表时不走向量检索与 LLM，同比由 SQL 计算。"""

import pytest

from app.api.ask import FACT_PROMPT_VERSION, answer_question
from app.db.session import get_session_factory, init_db
from app.facts.extractor import FactRecord
from app.facts.sql import upsert_facts
from app.generation.report_service import REPORT_PROMPT_VERSION


@pytest.fixture
def facts_session(tmp_path):
    url = f"sqlite:///{tmp_path / 'facts.db'}"
    init_db(url)
    session = get_session_factory(url)()
    upsert_facts(session, [
        FactRecord(
            company="宁德时代", fiscal_year=2025, metric="资产总额",
            value=974_827_544, unit="千元", scope="合并",
            page_start=11, page_end=11,
            source_quote="单位：千元 资产总额 974,827,544",
        ),
        FactRecord(
            company="宁德时代", fiscal_year=2024, metric="资产总额",
            value=80_000_000, unit="万元", scope="合并",
            page_start=12, page_end=12,
            source_quote="单位：万元 资产总额 80,000,000",
        ),
        FactRecord(
            company="宁德时代", fiscal_year=2025, metric="营业收入",
            value=423_701_834, unit="千元", scope="合并",
            page_start=8, page_end=8,
            source_quote="单位：千元 营业收入 423,701,834",
        ),
        FactRecord(
            company="宁德时代", fiscal_year=2024, metric="营业收入",
            value=400_000_000, unit="千元", scope="合并",
            page_start=9, page_end=9,
            source_quote="单位：千元 营业收入 400,000,000",
        ),
        FactRecord(
            company="宁德时代", fiscal_year=2025,
            metric="归属于上市公司股东的扣除非经常性损益的净利润",
            value=64_507_864, unit="千元", scope="合并",
            page_start=11, page_end=11,
            source_quote="归属于上市公司股东的扣除非经常性损益的净利润 64,507,864",
        ),
    ])
    yield session
    session.close()


class NoCallRetriever:
    def __init__(self):
        self.called = False

    def search(self, *args, **kwargs):
        self.called = True
        raise AssertionError("事实命中时不应调用向量检索")


class NoCallLLM:
    def __init__(self):
        self.called = False

    def complete(self, *args, **kwargs):
        self.called = True
        raise AssertionError("事实命中时不应调用 LLM")


def test_fact_direct_answer_uses_source_page_and_quote(facts_session):
    retriever, llm = NoCallRetriever(), NoCallLLM()
    response = answer_question(
        "宁德时代2025年总资产是多少",
        retriever=retriever, llm=llm, session=facts_session,
    )
    assert response.status == "answered"
    assert response.should_refuse is False
    assert "974,827,544千元" in response.answer
    assert "资产总额" in response.answer
    assert response.evidence[0].page_start == 11
    assert response.evidence[0].quote == "单位：千元 资产总额 974,827,544"
    assert response.evidence[0].unit == "千元"
    assert response.prompt_version == "fact-direct-v1"
    assert retriever.called is False and llm.called is False


def test_yoy_answer_is_sql_computed_with_unit_normalization(facts_session):
    retriever, llm = NoCallRetriever(), NoCallLLM()
    response = answer_question(
        "宁德时代2025年总资产同比增长多少",
        retriever=retriever, llm=llm, session=facts_session,
    )
    assert response.status == "answered"
    assert "computed_by=sql" in response.answer
    # 本期千元、基期万元，SQL CASE 归一后计算：(974827544000-800000000000)/800000000000
    assert "21.8534%" in response.answer
    assert response.evidence[0].page_start == 11
    assert retriever.called is False and llm.called is False


def test_subitem_focus_term_does_not_hijack_fact_answer(facts_session):
    """「固定资产中「期初余额」」问的是表内子项，不能被固定资产总额直答抢走。"""
    from types import SimpleNamespace
    import json

    class Retriever:
        def __init__(self):
            self.called = False

        def search(self, query, **kwargs):
            self.called = True
            chunk = SimpleNamespace(
                chunk_id="c1", text="固定资产 期初余额 66,146,133 千元", score=0.03,
                top1_score=0.9, bm25_rank=1, dense_rank=1,
                company="宁德时代", fiscal_year=2025, doc_type="年报",
                section="财务报表附注", section_hint="固定资产", unit="千元",
                page_start=177, page_end=178, parent_id="p1",
                parent={
                    "doc_id": "doc1", "company": "宁德时代", "unit": "千元",
                    "page_start": 177, "page_end": 178,
                    "raw_text": "固定资产 期初余额 66,146,133 千元",
                },
            )
            return SimpleNamespace(chunks=[chunk])

    class LLM:
        model = "fake"

        def complete(self, messages):
            return json.dumps({
                "status": "answered",
                "sentences": [{
                    "text": "期初余额为66,146,133千元（宁德时代P177）。",
                    "source_ids": ["S1"],
                }],
            }, ensure_ascii=False)

    retriever = Retriever()
    response = answer_question(
        "宁德时代2025年固定资产中「期初余额」的金额是多少（跨页核对）",
        retriever=retriever, llm=LLM(), session=facts_session,
    )
    assert response.status == "answered"
    assert response.prompt_version == REPORT_PROMPT_VERSION
    assert "66,146,133" in response.answer
    assert retriever.called is True


def test_fact_miss_falls_back_to_rag(facts_session):
    class Retriever:
        def __init__(self):
            self.called = False

        def search(self, query, **kwargs):
            self.called = True
            from types import SimpleNamespace
            chunk = SimpleNamespace(
                chunk_id="c1", text="应收票据 10,000 千元", score=0.03,
                top1_score=0.8, bm25_rank=1, dense_rank=1,
                company="宁德时代", fiscal_year=2025, doc_type="年报",
                section="财务报表", section_hint="", unit="千元",
                page_start=20, page_end=20, parent_id="p1",
                parent={
                    "doc_id": "doc1", "company": "宁德时代", "unit": "千元",
                    "page_start": 20, "page_end": 20,
                    "raw_text": "应收票据 10,000 千元",
                },
            )
            return SimpleNamespace(chunks=[chunk])

    class LLM:
        model = "fake"

        def complete(self, messages):
            import json
            return json.dumps({
                "status": "answered",
                "sentences": [{
                    "text": "应收票据为10,000千元（宁德时代P20）。",
                    "source_ids": ["S1"],
                }],
            }, ensure_ascii=False)

    retriever = Retriever()
    response = answer_question(
        "宁德时代2025年应收票据是多少",
        retriever=retriever, llm=LLM(), session=facts_session,
    )
    assert response.status == "answered"
    assert response.prompt_version == REPORT_PROMPT_VERSION
    assert retriever.called is True


def test_synonym_focus_does_not_block_fact_direct(facts_session):
    """「扣除非经常性损益的净利润」不能被扩展出的「净利润」焦点词误判为口径不一致。"""
    retriever = NoCallRetriever()
    response = answer_question(
        "宁德时代2025年扣除非经常性损益的净利润是多少？",
        retriever=retriever, llm=None, session=facts_session,
    )
    assert response.status == "answered"
    assert response.prompt_version == FACT_PROMPT_VERSION
    assert "64,507,864千元" in response.answer
    assert retriever.called is False
