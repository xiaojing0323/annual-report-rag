"""系统级评测：真实编排证据回传与 runner 证据覆盖。"""

import json
from types import SimpleNamespace

import pytest

from app.db.session import get_session_factory, init_db
from app.evaluation.ask_generator import AskGenerator
from app.evaluation.report_runner import run_evaluation
from app.facts.extractor import FactRecord
from app.facts.sql import upsert_facts


@pytest.fixture
def session_with_facts(tmp_path):
    url = f"sqlite:///{tmp_path / 'facts.db'}"
    init_db(url)
    session = get_session_factory(url)()
    upsert_facts(session, [
        FactRecord(
            company="宁德时代", fiscal_year=2025, metric="资产总额",
            value=974_827_544, unit="千元", scope="合并",
            page_start=11, page_end=11,
            source_quote="单位：千元 资产总额 974,827,544",
        )
    ])
    yield session
    session.close()


class BoomLLM:
    model = "fake"

    def complete(self, *args, **kwargs):
        raise AssertionError("事实直答不应调用 LLM")


def test_ask_generator_returns_fact_evidence(session_with_facts):
    candidates = []
    generator = AskGenerator(
        retriever=SimpleNamespace(search=lambda *a, **k: SimpleNamespace(chunks=candidates)),
        llm=BoomLLM(),
        session_factory=lambda: session_with_facts,
    )
    generated = generator.generate("宁德时代2025年总资产是多少", candidates)
    assert generated["source"] == "fact"
    assert generated["status"] == "answered"
    assert generated["evidence"][0]["page_start"] == 11
    assert "974,827,544" in generated["evidence"][0]["raw_text"]


def test_runner_uses_generator_evidence_for_metrics(tmp_path):
    golden = tmp_path / "golden.jsonl"
    golden.write_text(json.dumps({
        "id": "S1", "question": "宁德时代2025年总资产是多少", "type": "数值型",
        "answer": "资产总额为974,827,544千元", "difficulty": "easy",
        "evidence": [{"doc": "catl2025.pdf", "page": 11, "section": "财务报表"}],
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    class Generator:
        def generate(self, question, candidates, expected_refusal=False):
            return {
                "answer": "资产总额为974,827,544千元",
                "status": "answered",
                "source": "fact",
                "evidence": [{
                    "raw_text": "资产总额 974,827,544 千元",
                    "chunk_id": "fact-catl", "page_start": 11, "page_end": 11,
                    "section": "结构化财务事实",
                }],
            }

    retriever = SimpleNamespace(
        search=lambda *a, **k: SimpleNamespace(chunks=[])
    )
    result = run_evaluation(
        config_name="system-test",
        retriever=retriever,
        generator=Generator(),
        golden_path=golden,
        use_query_rewrite=False,
        diagnose_ranking=False,
        save=False,
    )
    question = result["questions"][0]
    assert question["answer_source"] == "fact"
    assert question["recall_at"]["5"] == 1.0
    assert question["faithfulness"] == 1.0
