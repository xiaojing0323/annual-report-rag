"""financial_facts 的写入/读取与 SQL 同比计算（T15）。

金额、比率与同比全部在此层用 SQL/确定性代码完成，生成层只组织语言。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, case, select
from sqlalchemy.orm import Session, aliased

from app.db.models import FinancialFact
from app.facts.extractor import FactRecord


def _fact_id(company: str, fiscal_year: int, metric: str, scope: str | None) -> str:
    key = f"annual-report-rag/fact/{company}/{fiscal_year}/{metric}/{scope or ''}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))


def _as_record(fact: FactRecord | dict[str, Any]) -> FactRecord:
    if isinstance(fact, FactRecord):
        return fact
    return FactRecord(**fact)


def _row_to_dict(row: FinancialFact) -> dict[str, Any]:
    return {
        "company": row.company,
        "fiscal_year": row.fiscal_year,
        "metric": row.metric,
        "value": row.value,
        "unit": row.unit,
        "scope": row.scope,
        "source_page": row.page_start,
        "page_start": row.page_start,
        "page_end": row.page_end,
        "source_quote": row.source_quote,
    }


def upsert_facts(session: Session, facts: Sequence[FactRecord | dict[str, Any]]) -> dict[str, int]:
    """按业务唯一键幂等写入；重复抽取只更新，不产生重复行。"""
    inserted = 0
    updated = 0
    for item in facts:
        fact = _as_record(item)
        existing = session.scalar(
            select(FinancialFact).where(
                FinancialFact.company == fact.company,
                FinancialFact.fiscal_year == fact.fiscal_year,
                FinancialFact.metric == fact.metric,
                FinancialFact.scope == fact.scope,
            )
        )
        row = fact.to_row()
        if existing is None:
            session.add(FinancialFact(id=_fact_id(**{
                key: row[key]
                for key in ("company", "fiscal_year", "metric", "scope")
            }), **row))
            inserted += 1
        else:
            for key, value in row.items():
                setattr(existing, key, value)
            updated += 1
    session.commit()
    return {"inserted": inserted, "updated": updated, "total": inserted + updated}


def get_fact(
    session: Session,
    company: str,
    fiscal_year: int,
    metric: str,
    scope: str | None = "合并",
) -> dict[str, Any] | None:
    """精确取一条事实，``source_page`` 映射自 DB 的 ``page_start``。"""
    row = session.scalar(
        select(FinancialFact).where(
            FinancialFact.company == company,
            FinancialFact.fiscal_year == fiscal_year,
            FinancialFact.metric == metric,
            FinancialFact.scope == scope,
        )
    )
    return _row_to_dict(row) if row is not None else None


def list_facts(
    session: Session,
    company: str | None = None,
    fiscal_year: int | None = None,
) -> list[dict[str, Any]]:
    """按公司/年度筛选已入库事实，供 API 与脚本核对。"""
    query = select(FinancialFact)
    if company is not None:
        query = query.where(FinancialFact.company == company)
    if fiscal_year is not None:
        query = query.where(FinancialFact.fiscal_year == fiscal_year)
    rows = session.scalars(query.order_by(
        FinancialFact.company,
        FinancialFact.fiscal_year,
        FinancialFact.metric,
    )).all()
    return [_row_to_dict(row) for row in rows]


def yoy(
    session: Session,
    company: str,
    metric: str,
    y1: int,
    y2: int,
    scope: str | None = "合并",
) -> dict[str, Any] | None:
    """用 SQL JOIN + CASE 计算同比，支持元/千元/万元在 SQL 内归一，不返回模型心算值。

    2023 年报金额多为「万元」、2024/2025 为「千元」或「元」，
    直接拿展示值相除会差 1000/10000 倍；归一因子同样写在 SQL CASE 中。
    """
    current = aliased(FinancialFact, name="current_fact")
    base = aliased(FinancialFact, name="base_fact")

    def unit_factor(unit_column) -> Any:
        return case(
            (unit_column == "元", 1.0),
            (unit_column == "千元", 1000.0),
            (unit_column == "万元", 10000.0),
            (unit_column == "元/股", 1.0),
            else_=1.0,
        )

    current_yuan = (current.value * unit_factor(current.unit)).label("current_yuan")
    base_yuan = (base.value * unit_factor(base.unit)).label("base_yuan")
    yoy_expression = case(
        (base.value != 0, (current_yuan - base_yuan) / base_yuan * 100),
        else_=None,
    )
    stmt = (
        select(
            current.company,
            current.metric,
            current.fiscal_year.label("fiscal_year"),
            current.value.label("value"),
            current.unit,
            current.scope,
            current.page_start,
            current.page_end,
            current.source_quote,
            base.fiscal_year.label("base_year"),
            base.value.label("base_value"),
            base.unit.label("base_unit"),
            base.page_start.label("base_page_start"),
            current_yuan,
            base_yuan,
            yoy_expression.label("yoy_pct"),
        )
        .select_from(current)
        .join(
            base,
            and_(
                base.company == current.company,
                base.metric == current.metric,
                base.scope == current.scope,
                base.fiscal_year == y2,
            ),
        )
        .where(
            current.company == company,
            current.metric == metric,
            current.fiscal_year == y1,
            current.scope == scope,
        )
    )
    row = session.execute(stmt).one_or_none()
    if row is None:
        return None
    return {
        "company": row.company,
        "metric": row.metric,
        "fiscal_year": row.fiscal_year,
        "value": row.value,
        "unit": row.unit,
        "scope": row.scope,
        "source_page": row.page_start,
        "page_start": row.page_start,
        "page_end": row.page_end,
        "source_quote": row.source_quote,
        "base_year": row.base_year,
        "base_value": row.base_value,
        "base_unit": row.base_unit,
        "base_source_page": row.base_page_start,
        "current_normalized_value": row.current_yuan,
        "base_normalized_value": row.base_yuan,
        "normalized_unit": "元",
        "yoy_pct": row.yoy_pct,
        "computed_by": "sql",
    }
