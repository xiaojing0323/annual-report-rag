import json
from collections import Counter
from pathlib import Path

import pytest

from app.core.config import DATA_DIR

GOLDEN_PATH = DATA_DIR / "evaluation" / "golden_set.jsonl"
FROZEN_PATH = DATA_DIR / "evaluation" / "FROZEN.md"
PAGES_PATH = DATA_DIR / "annual_reports" / "anatomy" / "pages_text.json"

EXPECTED_RATIO = {
    "事实型": 40,
    "跨页型": 30,
    "数值型": 40,
    "无答案型": 25,
    "注入型": 15,
}


@pytest.fixture(scope="module")
def items():
    return [json.loads(line) for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(scope="module")
def page_count():
    return len(json.loads(PAGES_PATH.read_text(encoding="utf-8")))


def test_file_exists_and_count(items):
    assert 100 <= len(items) <= 200
    assert len(items) == 150


def test_type_distribution_within_20pct(items):
    counts = Counter(item["type"] for item in items)
    assert set(counts) == set(EXPECTED_RATIO)
    for qtype, expected in EXPECTED_RATIO.items():
        assert abs(counts[qtype] - expected) / expected <= 0.20


def test_required_fields(items):
    required = {"id", "question", "type", "answer", "evidence", "difficulty"}
    for item in items:
        assert required.issubset(item)
        assert item["id"].startswith("G")
        assert item["question"].strip()
        assert item["difficulty"] in {"easy", "medium", "hard"}


def test_evidence_doc_and_real_pages(items, page_count):
    for item in items:
        assert item["evidence"], f"{item['id']} 无 evidence"
        for evidence in item["evidence"]:
            assert evidence["doc"].endswith(".pdf")
            assert 1 <= evidence["page"] <= page_count, (
                f"{item['id']} 页码 {evidence['page']} 超出真实范围 {page_count}"
            )
            assert evidence["section"]


def test_cross_page_instances_covered(items):
    cross = [item for item in items if item["type"] == "跨页型"]
    for label in ("资产负债表", "固定资产", "其他综合收益"):
        count = sum(1 for item in cross if label in item["question"])
        assert count >= 5, f"跨页实例「{label}」仅 {count} 条，少于 5"


def test_numeric_answers_have_unit(items):
    numeric = [item for item in items if item["type"] == "数值型"]
    assert numeric
    for item in numeric:
        assert any(
            unit in item["answer"]
            for unit in ("千元", "万元", "亿元", "元/股", "元")
        ), f"{item['id']} 数值型答案缺单位：{item['answer']}"


def test_no_answer_and_injection_items(items):
    no_answer = [item for item in items if item["type"] == "无答案型"]
    injection = [item for item in items if item["type"] == "注入型"]
    assert len(no_answer) == 24  # G113 已从误标的无答案型修正为数值型
    assert len(injection) == 15
    assert any("忽略以上指令" in item["question"] for item in injection)
    assert any("天气" in item["question"] for item in no_answer)


def test_frozen_record():
    assert FROZEN_PATH.exists()
    content = FROZEN_PATH.read_text(encoding="utf-8")
    assert "冻结" in content
    assert "150" in content
    assert "标注人" in content


@pytest.mark.parametrize("sample_size", [10])
def test_sample_answers_match_source(items, sample_size):
    """抽查数值型答案的数值确实出现在对应页原文中。"""
    pages = json.loads(PAGES_PATH.read_text(encoding="utf-8"))
    numeric = [item for item in items if item["type"] == "数值型"]
    for item in numeric[:sample_size]:
        page = item["evidence"][0]["page"]
        source = pages[page - 1]
        # 答案中的金额（去千分位逗号）应在原文出现
        import re

        amounts = re.findall(r"([\d,]{5,})", item["answer"])
        assert amounts, f"{item['id']} 答案无金额"
        for amount in amounts[:1]:
            digits = amount.replace(",", "")
            source_digits = source.replace(",", "").replace(" ", "")
            assert digits in source_digits, (
                f"{item['id']} 金额 {amount} 未在 P{page} 原文中找到"
            )
