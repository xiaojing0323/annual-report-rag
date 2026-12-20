"""采集真实 /api/ask trace，统计 p50/p95 延迟与成本（T14 面试证据）。"""

import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "reports" / "performance_baseline.json"
BASE = "http://127.0.0.1:8000"
QUESTIONS = [
    "宁德时代2025固定资产",
    "宁德时代2025合并资产负债表货币资金",
    "宁德时代2025应收账款",
    "宁德时代2025营业收入",
    "宁德时代2025净利润",
]


def main() -> None:
    stats = None
    latencies = []
    with httpx.Client(timeout=60) as client:
        # 等服务就绪
        for _ in range(20):
            try:
                if client.get(f"{BASE}/health").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        for i in range(25):
            trace_id = f"perf-sample-{i:02d}"
            started = time.perf_counter()
            response = client.post(
                f"{BASE}/api/ask",
                json={"question": QUESTIONS[i % len(QUESTIONS)]},
                headers={"X-Trace-Id": trace_id},
            )
            latencies.append(round((time.perf_counter() - started) * 1000, 2))
            if response.status_code != 200:
                print(f"WARN sample {i}: HTTP {response.status_code}")
        stats = client.get(f"{BASE}/api/report/perf").json()

    payload = {
        "source": "真实 /api/ask trace（BGE-M3 + Qdrant + 真实 LLM）",
        "sample_size": stats["sample_size"],
        "questions": QUESTIONS,
        "p50_latency_ms": stats["p50_latency_ms"],
        "p95_latency_ms": stats["p95_latency_ms"],
        "client_wallclock_avg_ms": round(sum(latencies) / len(latencies), 2),
        "avg_prompt_tokens": stats["avg_prompt_tokens"],
        "avg_completion_tokens": stats["avg_completion_tokens"],
        "avg_cost_yuan": stats["avg_cost_yuan"],
        "total_cost_yuan": stats["total_cost_yuan"],
        "pricing_note": "按 DEFAULT_PRICING（元/1K token）与响应 usage 真实 token 计算",
        "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.exit(0)


if __name__ == "__main__":
    main()
