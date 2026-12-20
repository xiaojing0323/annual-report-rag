"""/api/facts 结构化取数与 SQL 同比端点（T15）。

响应固定携带 ``value / unit / source_page``；带 ``compare_year`` 时同一端点
返回 SQL 计算的同比，确保数值不由生成层心算。
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import require_api_key
from app.db.session import get_db
from app.facts.sql import get_fact, list_facts, yoy

router = APIRouter(prefix="/api", tags=["facts"], dependencies=[Depends(require_api_key)])


class FactRequest(BaseModel):
    company: str = Field(min_length=1)
    fiscal_year: int = Field(gt=0)
    metric: str = Field(min_length=1)
    scope: str | None = Field(default="合并")
    # 传入对比基期年份时，返回 yoy_pct（由 SQL 计算）
    compare_year: int | None = Field(default=None, gt=0)


class FactResponse(BaseModel):
    company: str
    fiscal_year: int
    metric: str
    value: float
    unit: str
    source_page: int | None
    page_start: int | None
    page_end: int | None
    source_quote: str | None
    scope: str | None
    mode: Literal["fact", "yoy"]
    base_year: int | None = None
    base_value: float | None = None
    base_unit: str | None = None
    base_source_page: int | None = None
    normalized_unit: str | None = None
    current_normalized_value: float | None = None
    base_normalized_value: float | None = None
    yoy_pct: float | None = None
    computed_by: str | None = None


class FactListResponse(BaseModel):
    count: int
    facts: list[FactResponse]


def _fact_model(item: dict, mode: Literal["fact", "yoy"] = "fact") -> FactResponse:
    return FactResponse(
        company=item["company"],
        fiscal_year=item["fiscal_year"],
        metric=item["metric"],
        value=item["value"],
        unit=item["unit"],
        source_page=item["source_page"],
        page_start=item["page_start"],
        page_end=item["page_end"],
        source_quote=item["source_quote"],
        scope=item["scope"],
        mode=mode,
        base_year=item.get("base_year"),
        base_value=item.get("base_value"),
        base_unit=item.get("base_unit"),
        base_source_page=item.get("base_source_page"),
        normalized_unit=item.get("normalized_unit"),
        current_normalized_value=item.get("current_normalized_value"),
        base_normalized_value=item.get("base_normalized_value"),
        yoy_pct=item.get("yoy_pct"),
        computed_by=item.get("computed_by"),
    )


@router.post("/facts", response_model=FactResponse)
def query_fact(request: FactRequest, session: Session = Depends(get_db)) -> FactResponse:
    if request.compare_year is None:
        fact = get_fact(
            session,
            request.company,
            request.fiscal_year,
            request.metric,
            scope=request.scope,
        )
        if fact is None:
            raise HTTPException(status_code=404, detail="事实不存在")
        return _fact_model(fact)

    result = yoy(
        session,
        request.company,
        request.metric,
        request.fiscal_year,
        request.compare_year,
        scope=request.scope,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="事实或对比基期不存在")
    return _fact_model(result, mode="yoy")


@router.get("/facts", response_model=FactListResponse)
def browse_facts(
    company: str | None = None,
    fiscal_year: int | None = None,
    session: Session = Depends(get_db),
) -> FactListResponse:
    facts = list_facts(session, company=company, fiscal_year=fiscal_year)
    return FactListResponse(count=len(facts), facts=[_fact_model(fact) for fact in facts])
