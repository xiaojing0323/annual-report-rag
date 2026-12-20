"""幂等抽取 6 份年报财务事实入 SQLite，并落盘 T21 报告与 Agent 快照。

用法（项目根 backend/ 下）：
    python ../scripts/build_facts.py
    python ../scripts/build_facts.py --company 宁德时代          # 仅该公司
    python ../scripts/build_facts.py --fiscal-year 2025          # 仅该年度
    python ../scripts/build_facts.py --database-url sqlite:///data/app.db

覆盖：宁德时代/比亚迪 × 2022–2025；2022 年数据来自各自 2023 年报的上年同期列，
每条事实保留真实 PDF 页码与原文引用。重复执行按 (company, fiscal_year, metric, scope)
更新同一行，不产生重复事实。金额单位沿用年报原文（元/千元/万元），同比在 SQL 内归一。
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR, get_settings  # noqa: E402
from app.db.session import get_session_factory, init_db  # noqa: E402
from app.facts.extractor import extract_all_reports  # noqa: E402
from app.facts.sql import list_facts, upsert_facts, yoy  # noqa: E402

DEFAULT_REPORT = DATA_DIR / "reports" / "facts_extraction_report.json"
DEFAULT_SNAPSHOT = DATA_DIR / "reports" / "financial_facts_snapshot.json"
YOY_METRICS = ("营业收入", "归属于上市公司股东的净利润", "归属于母公司所有者权益合计", "固定资产")
YOY_PAIRS = ((2025, 2024), (2024, 2023), (2023, 2022))
COMPANIES = ("宁德时代", "比亚迪")


def _source_file_map(bundles: list[dict]) -> dict[tuple[str, int], str]:
    mapping: dict[tuple[str, int], str] = {}
    for bundle in bundles:
        for fact in bundle["facts"]:
            mapping.setdefault((fact.company, fact.fiscal_year), bundle["source_file"])
    return mapping


def build(
    database_url: str,
    report_path: Path,
    snapshot_path: Path,
    *,
    company: str | None = None,
    fiscal_year: int | None = None,
) -> dict:
    bundles = extract_all_reports()
    if company is not None:
        bundles = [bundle for bundle in bundles if bundle["company"] == company]
    if fiscal_year is not None:
        bundles = [
            bundle for bundle in bundles
            if bundle["fiscal_year"] == fiscal_year
            or (bundle["fiscal_year"] == 2023 and fiscal_year == 2022)
        ]
    if not bundles:
        raise ValueError("筛选条件下没有可抽取的年报")

    facts = [fact for bundle in bundles for fact in bundle["facts"]]
    if fiscal_year is not None:
        facts = [fact for fact in facts if fact.fiscal_year == fiscal_year]
    if any(fact.page_start is None or fact.page_start <= 0 or not fact.source_quote
           for fact in facts):
        raise ValueError("存在缺少 source_page/source_quote 的事实，拒绝入库")

    init_db(database_url)
    session = get_session_factory(database_url)()
    try:
        write_result = upsert_facts(session, facts)
        stored = list_facts(session)
        checks = []
        for name in COMPANIES:
            if company is not None and name != company:
                continue
            for y1, y2 in YOY_PAIRS:
                if fiscal_year is not None and y1 != fiscal_year:
                    continue
                for metric in YOY_METRICS:
                    result = yoy(session, name, metric, y1, y2)
                    if result is None:
                        raise ValueError(f"同比校验失败：{name} {metric} {y1}/{y2}")
                    checks.append({
                        "company": name,
                        "metric": metric,
                        "current": result["value"],
                        "current_unit": result["unit"],
                        "base": result["base_value"],
                        "base_unit": result["base_unit"],
                        "base_year": result["base_year"],
                        "yoy_pct": round(result["yoy_pct"], 4),
                        "normalized_unit": result["normalized_unit"],
                        "computed_by": result["computed_by"],
                        "source_page": result["source_page"],
                        "base_source_page": result["base_source_page"],
                    })
    finally:
        session.close()

    source_files = _source_file_map(bundles)
    fact_rows = [fact.to_row() for fact in facts]
    for row in fact_rows:
        row["source_file"] = source_files.get((row["company"], row["fiscal_year"]), "")

    coverage = [
        {
            "company": bundle["company"],
            "fiscal_year": bundle["fiscal_year"],
            "source_file": bundle["source_file"],
            "fact_count": bundle["fact_count"],
            "balance_sheet_pages": bundle["balance_sheet_pages"],
            "balance_sheet_unit": bundle["balance_sheet_unit"],
            "main_table_page": bundle["main_table_page"],
        }
        for bundle in bundles
    ]
    evidence = {
        bundle["company"]: {
            str(bundle["fiscal_year"]): bundle["management_discussion"]
        }
        for bundle in bundles
    }

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "task": "T21 事实抽取覆盖两公司多年份",
        "companies": list(COMPANIES),
        "years": [2022, 2023, 2024, 2025],
        "extraction": {
            "fact_count": len(facts),
            "metrics": sorted({fact.metric for fact in facts}),
            "unit_counts": {
                unit: sum(1 for fact in facts if fact.unit == unit)
                for unit in sorted({fact.unit for fact in facts})
            },
            "all_have_source_page": True,
            "all_have_source_quote": True,
        },
        "database": {
            "url": database_url,
            "inserted": write_result["inserted"],
            "updated": write_result["updated"],
            "stored_facts": len(stored),
        },
        "coverage": coverage,
        "yoy_checks": checks,
        "facts": fact_rows,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    snapshot = {
        "generated_at": report["generated_at"],
        "source_report": str(report_path),
        "facts": fact_rows,
        "management_discussion_evidence": evidence,
        "yoy_checks": checks,
    }
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", default=None, choices=COMPANIES)
    parser.add_argument("--fiscal-year", type=int, default=None)
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    args = parser.parse_args()

    database_url = args.database_url or get_settings().database_url
    report = build(
        database_url,
        args.report,
        args.snapshot,
        company=args.company,
        fiscal_year=args.fiscal_year,
    )
    print(
        f"facts ok companies={'/'.join(report['companies'])} "
        f"years={report['years']} extracted={report['extraction']['fact_count']} "
        f"inserted={report['database']['inserted']} updated={report['database']['updated']} "
        f"yoy_checks={len(report['yoy_checks'])} report={args.report} snapshot={args.snapshot}"
    )


if __name__ == "__main__":
    main()
