from datetime import date

from qdrant_client.http import models as qm


def build_report_filter(
    *,
    company: str | None = None,
    fiscal_year: int | None = None,
    doc_type: str | None = None,
    published_before: date | None = None,
    is_parent: bool | None = None,
) -> qm.Filter | None:
    """年报结构化过滤：company / fiscal_year / doc_type / publish_date / is_parent。

    全空时返回 None（不过滤）。
    """
    conditions: list[qm.FieldCondition] = []
    if company is not None:
        conditions.append(
            qm.FieldCondition(key="company", match=qm.MatchValue(value=company))
        )
    if fiscal_year is not None:
        conditions.append(
            qm.FieldCondition(
                key="fiscal_year", match=qm.MatchValue(value=int(fiscal_year))
            )
        )
    if doc_type is not None:
        conditions.append(
            qm.FieldCondition(key="doc_type", match=qm.MatchValue(value=doc_type))
        )
    if published_before is not None:
        conditions.append(
            qm.FieldCondition(
                key="publish_date",
                range=qm.Range(lte=published_before.isoformat()),
            )
        )
    if is_parent is not None:
        conditions.append(
            qm.FieldCondition(key="is_parent", match=qm.MatchValue(value=bool(is_parent)))
        )
    return qm.Filter(must=conditions) if conditions else None
