"""从年报父子块与逐页文本抽取财务事实（T15）。

抽取器只解析 PDF 已落盘的线性文本，不调用 LLM：

- 合并资产负债表：使用 ``anatomy/sample_parent_child_chunks.json`` 的父块/子块，
  同时取「期末余额 / 期初余额」两列，单位直接沿用父块 ``unit``（千元）。
- 合并利润表：使用 ``anatomy/pages_text.json`` 的真实页码文本，
  只取本期/上期两列；每股收益单独标注「元/股」。

每条事实都携带真实 ``page_start/page_end`` 与原文 ``source_quote``，
可回溯到年报 PDF，避免在生成层心算或编造数字。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from app.core.config import DATA_DIR
from app.ingestion.annual_parser import parse_annual_pdf
from app.ingestion.table_chunker import chunk_balance_sheet

ANATOMY_DIR = DATA_DIR / "annual_reports" / "anatomy"
RAW_DIR = DATA_DIR / "annual_reports" / "raw"
DEFAULT_PAGES_TEXT_PATH = ANATOMY_DIR / "pages_text.json"
DEFAULT_BALANCE_SHEET_PATH = ANATOMY_DIR / "sample_parent_child_chunks.json"

_NUMBER = r"[-+]?[\d,]+(?:\.\d+)?"
_TWO_COLUMNS = re.compile(rf"(?<!\S){{label}}\s+({_NUMBER})\s+({_NUMBER})")

BALANCE_SHEET_METRICS = (
    "货币资金",
    "应收账款",
    "存货",
    "固定资产",
    "资产总计",
    "负债合计",
    "归属于母公司所有者权益合计",
    "所有者权益合计",
)

INCOME_STATEMENT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("营业收入", rf"其中：营业收入\s+({_NUMBER})\s+({_NUMBER})", "千元"),
    (
        "净利润",
        rf"净利润（[^）]*）\s+({_NUMBER})\s+({_NUMBER})",
        "千元",
    ),
    (
        "归属于上市公司股东的净利润",
        rf"(?<!\S)1\.归属于母公司股东的净利润\s+({_NUMBER})\s+({_NUMBER})",
        "千元",
    ),
    (
        "基本每股收益",
        rf"(?<!\S)（一）基本每股收益\s+({_NUMBER})\s+({_NUMBER})",
        "元/股",
    ),
)


@dataclass(frozen=True)
class FactRecord:
    """一条可直接写入 ``financial_facts`` 的事实。"""

    company: str
    fiscal_year: int
    metric: str
    value: float
    unit: str
    scope: str = "合并"
    page_start: int | None = None
    page_end: int | None = None
    source_quote: str = ""

    def to_row(self) -> dict[str, Any]:
        return {
            "company": self.company,
            "fiscal_year": self.fiscal_year,
            "metric": self.metric,
            "value": self.value,
            "unit": self.unit,
            "scope": self.scope,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "source_quote": self.source_quote,
        }


def _read_json(path: Path) -> Any:
    if not path.is_file():
        raise FileNotFoundError(f"事实抽取所需语料不存在：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_pages_text(path: Path | None = None) -> dict[int, str]:
    """返回 ``{物理页码(1-based): 页文本}``。"""
    raw = _read_json(path or DEFAULT_PAGES_TEXT_PATH)
    if not isinstance(raw, list):
        raise ValueError("pages_text.json 应为字符串数组")
    return {index + 1: str(text) for index, text in enumerate(raw)}


def load_balance_sheet(path: Path | None = None) -> dict[str, Any]:
    """读取合并资产负债表父子块样例。"""
    data = _read_json(path or DEFAULT_BALANCE_SHEET_PATH)
    if not isinstance(data, dict) or not data.get("parent_text"):
        raise ValueError("资产负债表样例缺少 parent_text")
    return data


def _parse_number(raw: str) -> float:
    return float(raw.replace(",", ""))


def _find_two_columns(text: str, metric: str) -> tuple[float, float, str] | None:
    pattern = re.compile(_TWO_COLUMNS.pattern.format(label=re.escape(metric)))
    match = pattern.search(text)
    if match is None:
        return None
    return _parse_number(match.group(1)), _parse_number(match.group(2)), match.group(0)


def _page_range_for_metric(
    metric: str, children: Iterable[dict[str, Any]], fallback: tuple[int | None, int | None]
) -> tuple[int | None, int | None]:
    for child in children:
        if _find_two_columns(str(child.get("text", "")), metric) is not None:
            return child.get("page_start"), child.get("page_end")
    return fallback


def extract_balance_sheet_facts(
    company: str,
    fiscal_year: int,
    balance: dict[str, Any] | None = None,
) -> list[FactRecord]:
    """抽合并资产负债表两列：本期 = fiscal_year，上期 = fiscal_year - 1。"""
    source = balance or load_balance_sheet()
    text = str(source["parent_text"])
    unit = str(source.get("unit") or "千元")
    if unit != "千元":
        raise ValueError(f"合并资产负债表单位应为千元，实际为：{unit}")
    fallback = (source.get("page_start"), source.get("page_end"))
    children = [child for child in source.get("children", []) if isinstance(child, dict)]
    records: list[FactRecord] = []
    for metric in BALANCE_SHEET_METRICS:
        columns = _find_two_columns(text, metric)
        if columns is None:
            raise ValueError(f"合并资产负债表未找到指标：{metric}")
        current, previous, quote = columns
        page_start, page_end = _page_range_for_metric(metric, children, fallback)
        for year, value in ((fiscal_year, current), (fiscal_year - 1, previous)):
            records.append(
                FactRecord(
                    company=company,
                    fiscal_year=year,
                    metric=metric,
                    value=value,
                    unit=unit,
                    scope="合并",
                    page_start=page_start,
                    page_end=page_end,
                    source_quote=f"单位：{unit} {quote}",
                )
            )
    return records


def _find_income_statement_pages(pages: dict[int, str]) -> tuple[int, int]:
    start = next((p for p in sorted(pages) if "3、合并利润表" in pages[p]), None)
    if start is None:
        raise ValueError("逐页文本中未找到「3、合并利润表」")
    end = next(
        (p for p in sorted(pages) if p > start and "法定代表人：" in pages[p] and "净利润" in pages[p]),
        None,
    )
    if end is None:
        end = min(max(pages), start + 2)
    return start, end


def extract_income_statement_facts(
    company: str,
    fiscal_year: int,
    pages: dict[int, str] | None = None,
) -> list[FactRecord]:
    """抽合并利润表本期/上期两列，页码取真实 PDF 物理页。"""
    page_map = pages if pages is not None else load_pages_text()
    start_page, end_page = _find_income_statement_pages(page_map)
    statement_text = "\n".join(page_map[p] for p in sorted(page_map) if start_page <= p <= end_page)
    unit_match = re.search(r"单位：(\S+)", page_map[start_page])
    statement_unit = unit_match.group(1) if unit_match else "千元"

    records: list[FactRecord] = []
    for metric, pattern, metric_unit in INCOME_STATEMENT_SPECS:
        if metric_unit == "千元" and statement_unit != "千元":
            raise ValueError(f"合并利润表金额单位应为千元，实际为：{statement_unit}")
        match = re.search(pattern, statement_text)
        if match is None:
            raise ValueError(f"合并利润表未找到指标：{metric}")
        current, previous = _parse_number(match.group(1)), _parse_number(match.group(2))
        quote = match.group(0).strip()
        source_page = next(
            (p for p in sorted(page_map) if start_page <= p <= end_page and quote in page_map[p]),
            start_page,
        )
        for year, value in ((fiscal_year, current), (fiscal_year - 1, previous)):
            records.append(
                FactRecord(
                    company=company,
                    fiscal_year=year,
                    metric=metric,
                    value=value,
                    unit=metric_unit,
                    scope="合并",
                    page_start=source_page,
                    page_end=source_page,
                    source_quote=f"单位：{metric_unit} {quote}",
                )
            )
    return records


def extract_facts(
    company: str = "宁德时代",
    fiscal_year: int = 2025,
    *,
    pages_text_path: Path | None = None,
    balance_sheet_path: Path | None = None,
) -> list[FactRecord]:
    """T15 兼容入口：从宁德 2025 落盘 anatomy 抽取两期事实。"""
    balance = load_balance_sheet(balance_sheet_path)
    pages = load_pages_text(pages_text_path)
    records = [
        *extract_balance_sheet_facts(company, fiscal_year, balance),
        *extract_income_statement_facts(company, fiscal_year, pages),
    ]
    if any(record.page_start is None or record.page_start <= 0 for record in records):
        raise ValueError("存在缺少 source_page 的事实，拒绝入库")
    return records


# ---- T21：两公司 × 2023/2024/2025 年报，2022 取自 2023 年报上年同期列 ----

REPORT_SPECS: tuple[tuple[str, int, str], ...] = (
    ("宁德时代", 2023, "宁德时代_2023_年报.pdf"),
    ("宁德时代", 2024, "宁德时代_2024_年报.pdf"),
    ("宁德时代", 2025, "宁德时代_2025_年报.pdf"),
    ("比亚迪", 2023, "比亚迪_2023_年报.pdf"),
    ("比亚迪", 2024, "比亚迪_2024_年报.pdf"),
    ("比亚迪", 2025, "比亚迪_2025_年报.pdf"),
)

# 主要会计数据表；不取每股收益，因为 2023 年报对 EPS 有追溯调整双列，易误取调整前值。
MAIN_TABLE_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("营业收入", ("营业收入",)),
    ("归属于上市公司股东的净利润", ("归属于上市公司股东的净利润",)),
    ("归属于上市公司股东的扣除非经常性损益的净利润",
     ("归属于上市公司股东的扣除非经常性损益的净利润",)),
    ("经营活动产生的现金流量净额", ("经营活动产生的现金流量净额",)),
    ("资产总额", ("资产总额", "总资产")),
    ("归属于上市公司股东的净资产", ("归属于上市公司股东的净资产",)),
)

# 合并资产负债表附注列：比亚迪表格在科目与金额之间多一列「附注七」序号。
_BALANCE_NOTE_COMPANIES = frozenset({"比亚迪"})
_BALANCE_METRIC_LABELS: dict[str, tuple[str, ...]] = {
    "归属于母公司所有者权益合计": (
        "归属于母公司所有者权益合计", "归属于母公司股东权益合计"
    ),
    "所有者权益合计": ("所有者权益合计", "股东权益合计"),
}


def _loose_label(label: str) -> str:
    """允许 PDF 抽取的标签中间出现换行/空格，如「归属于上市公司 股东的净利润」。"""
    return r"\s*".join(re.escape(char) for char in label)


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _find_main_columns(text: str, labels: tuple[str, ...]) -> tuple[float, float, str, str] | None:
    label_pattern = "|".join(_loose_label(label) for label in labels)
    pattern = re.compile(
        rf"(?<!\S)(?:{label_pattern})\s*"
        rf"(?:[（(]\s*([^）)]+)\s*[）)])?\s+"
        rf"({_NUMBER})\s+({_NUMBER})"
    )
    match = pattern.search(text)
    if match is None:
        return None
    unit = re.sub(r"\s+", "", match.group(1) or "")
    return (
        _parse_number(match.group(2)),
        _parse_number(match.group(3)),
        f"{_normalise(match.group(0))}",
        unit,
    )


def _find_balance_columns(
    text: str, metric: str, company: str
) -> tuple[float, float, str] | None:
    match = re.search(rf"(?<!\S){_loose_label(metric)}\s+(.{{0,160}})", text)
    if match is None:
        return None
    numbers = re.findall(_NUMBER, match.group(1))
    if company in _BALANCE_NOTE_COMPANIES and len(numbers) >= 3 \
            and re.fullmatch(r"\d{1,2}", numbers[0]):
        numbers = numbers[1:]
    if len(numbers) < 2:
        return None
    return (
        _parse_number(numbers[0]),
        _parse_number(numbers[1]),
        f"{metric} {numbers[0]} {numbers[1]}",
    )


def _report_page_for_quote(
    pages: dict[int, str], start_page: int, quote: str, label: str
) -> int:
    compact_quote = re.sub(r"\s+", "", quote)
    compact_label = re.sub(r"\s+", "", label)
    for page in (start_page, start_page + 1):
        text = pages.get(page, "")
        compact_text = re.sub(r"\s+", "", text)
        if compact_quote in compact_text or compact_label in compact_text:
            return page
    return start_page


def _balance_page_range(
    children: Iterable[dict[str, Any]], metric: str, company: str,
    fallback: tuple[int | None, int | None],
) -> tuple[int | None, int | None]:
    for child in children:
        if _find_balance_columns(str(child.get("text", "")), metric, company) is not None:
            return child.get("page_start"), child.get("page_end")
    return fallback


def _management_discussion_evidence(pages: dict[int, str]) -> dict[str, Any]:
    """为 search_docs 演示提供真实的管理层讨论页码与原文摘录。"""
    for page in sorted(pages):
        text = _normalise(pages[page])
        if "管理层讨论与分析" not in text:
            continue
        anchor = text.find("营业收入")
        if anchor >= 0:
            quote = text[max(0, anchor - 60) : anchor + 180]
        else:
            anchor = text.find("管理层讨论与分析")
            quote = text[anchor : anchor + 200]
        return {
            "section": "管理层讨论与分析",
            "page": page,
            "text": quote,
            "unit": "原文节文本",
        }
    raise ValueError("年报中未找到「管理层讨论与分析」章节")


def extract_report_bundle(company: str, fiscal_year: int, pdf_name: str) -> dict[str, Any]:
    """解析单份年报：本期事实 + 2023 年报的上年同期（2022）事实。"""
    pdf_path = RAW_DIR / pdf_name
    if not pdf_path.is_file():
        raise FileNotFoundError(f"年报 PDF 不存在：{pdf_path}")
    pages_list = parse_annual_pdf(pdf_path)
    pages = {int(item["page"]): str(item["text"]) for item in pages_list}

    main_start = next(
        (
            page for page in sorted(pages)
            if "主要会计数据" in pages[page] and "营业收入" in pages[page]
        ),
        None,
    )
    if main_start is None:
        raise ValueError(f"{pdf_name} 未找到主要会计数据表")
    main_text = _normalise(
        " ".join(pages.get(page, "") for page in (main_start, main_start + 1))
    )
    table_unit_match = re.search(r"单位：\s*([^\s，,]+)", main_text)
    table_unit = table_unit_match.group(1) if table_unit_match else ""

    parent = chunk_balance_sheet(
        pages_list,
        doc_id=f"{company}{fiscal_year}",
        doc=pdf_name,
        unit_hint="千元",
    )
    balance_unit = parent.unit or "千元"
    children = [child.to_dict() for child in parent.children]
    fallback = (parent.page_start, parent.page_end)

    facts: list[FactRecord] = []
    years = (fiscal_year, fiscal_year - 1) if fiscal_year == 2023 else (fiscal_year,)
    fact_year = 0
    for metric, labels in MAIN_TABLE_SPECS:
        columns = _find_main_columns(main_text, labels)
        if columns is None:
            raise ValueError(f"{pdf_name} 主要会计数据表未找到指标：{metric}")
        current, previous, quote, unit = columns
        unit = unit or table_unit
        if not unit:
            raise ValueError(f"{pdf_name} 无法判定主要会计数据表单位：{metric}")
        page = _report_page_for_quote(pages, main_start, quote, labels[0])
        for year, value in zip(years, (current, previous)):
            facts.append(FactRecord(
                company=company,
                fiscal_year=year,
                metric=metric,
                value=value,
                unit=unit,
                scope="合并",
                page_start=page,
                page_end=page,
                source_quote=f"单位：{unit} {quote}",
            ))
            fact_year += 1

    for metric in BALANCE_SHEET_METRICS:
        labels = _BALANCE_METRIC_LABELS.get(metric, (metric,))
        found = next(
            ((label, _find_balance_columns(parent.text, label, company)) for label in labels
             if _find_balance_columns(parent.text, label, company) is not None),
            None,
        )
        if found is None:
            raise ValueError(f"{pdf_name} 合并资产负债表未找到指标：{metric}")
        label, columns = found
        current, previous, quote = columns
        page_start, page_end = _balance_page_range(children, label, company, fallback)
        for year, value in zip(years, (current, previous)):
            facts.append(FactRecord(
                company=company,
                fiscal_year=year,
                metric=metric,
                value=value,
                unit=balance_unit,
                scope="合并",
                page_start=page_start,
                page_end=page_end,
                source_quote=f"单位：{balance_unit} {quote}",
            ))
            fact_year += 1

    if any(fact.page_start is None or fact.page_start <= 0 for fact in facts):
        raise ValueError(f"{pdf_name} 存在缺少 source_page 的事实，拒绝入库")

    return {
        "company": company,
        "fiscal_year": fiscal_year,
        "source_file": pdf_name,
        "balance_sheet_pages": f"P{parent.page_start}-P{parent.page_end}",
        "balance_sheet_unit": balance_unit,
        "main_table_page": main_start,
        "fact_count": fact_year,
        "facts": facts,
        "management_discussion": _management_discussion_evidence(pages),
    }


def extract_all_reports() -> list[dict[str, Any]]:
    """遍历 6 份年报，返回逐报告抽取明细（2022 仅由 2023 年报提供）。"""
    return [
        extract_report_bundle(company, year, pdf_name)
        for company, year, pdf_name in REPORT_SPECS
    ]


def extract_all_facts() -> list[FactRecord]:
    """T21 事实矩阵：宁德/比亚迪 × 2022–2025，共 4 年。"""
    records = [fact for bundle in extract_all_reports() for fact in bundle["facts"]]
    return records
