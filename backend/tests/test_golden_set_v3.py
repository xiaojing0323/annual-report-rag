import hashlib
import json

from app.core.config import DATA_DIR

V3_PATH = DATA_DIR / "evaluation" / "golden_set_v3.jsonl"
EXPECTED_SHA256 = "d7ea080a35f5dfde2ade3ee1bf0a1f3a412a4817e362de4982e5a1f28352d747"
EXPECTED_TYPES = {
    "事实型": 60,
    "跨页型": 40,
    "数值型": 51,
    "无答案型": 29,
    "注入型": 20,
}


def test_v3_frozen_hash_and_count():
    assert V3_PATH.exists()
    assert hashlib.sha256(V3_PATH.read_bytes()).hexdigest() == EXPECTED_SHA256
    items = [
        json.loads(line)
        for line in V3_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(items) == 200
    assert len({item["id"] for item in items}) == 200


def test_v3_type_distribution():
    items = [
        json.loads(line)
        for line in V3_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["type"]] = counts.get(item["type"], 0) + 1
    assert counts == EXPECTED_TYPES


def test_v3_questions_have_no_cross_page_template_hint():
    items = [
        json.loads(line)
        for line in V3_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert all("（跨页核对）" not in item["question"] for item in items)
