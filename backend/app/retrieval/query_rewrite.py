"""年报查询改写：识别公司名、会计年度、金额单位，并做多查询扩展。

输出结构化过滤条件 + 扩展查询列表，供 filters 与 hybrid 检索使用。
"""

import re
from dataclasses import dataclass, field

COMPANY_ALIASES: dict[str, str] = {
    "宁德时代": "宁德时代",
    "宁德": "宁德时代",
    "CATL": "宁德时代",
    "catl": "宁德时代",
    "比亚迪": "比亚迪",
    "BYD": "比亚迪",
    "byd": "比亚迪",
}
VALID_YEARS = frozenset({2023, 2024, 2025, 2026})
# 金额单位提示词（仅做识别与查询扩展，不改变原始数值口径）
UNIT_MARKERS = ("千元", "万元", "亿元", "元/股", "百分比", "%")
# 焦点词正则：「」或 "" 内的科目名/小节名（如「应收票据」「一、不能重分类进损益的其他综合收益」），
# 作为 BM25 整词召回的高精度信号。上限 32 以容纳 OCI 附注等长小节名（17 字），
# 否则长小节名会被截断、无法进入焦点路与证据口径打分。
_FOCUS_RE = re.compile(r"[「\"“]([^」\"”]{2,32})[」\"”]")

# 会计科目口语别名 → 账面规范词。只映射到 ACCOUNTING_TERMS 中存在的规范词，
# 保证 BM25 整词路能用规范词命中正文；值须与 hybrid.ACCOUNTING_TERMS 保持一致。
ACCOUNTING_SYNONYMS: dict[str, str] = {
    "营收": "营业收入",
    "营业收入": "营业收入",
    "净利": "净利润",
    "净利润": "净利润",
    "归母净利": "归属于母公司股东的净利润",
    "归母净利润": "归属于母公司股东的净利润",
    "扣非净利": "净利润",
    "扣非净利润": "净利润",
    "应收款": "应收账款",
    "应付款": "应付账款",
}

# 口语/报表别名 → financial_facts.metric（与 extractor.RePORT_SPECS 的落库口径对齐）。
# 只在命中别名时给 QueryPlan.metric 赋值，未命中则完全走原向量检索路径。
FACT_METRIC_ALIASES: dict[str, str] = {
    "总资产": "资产总额",
    "资产总额": "资产总额",
    "资产总计": "资产总额",
    "营业收入": "营业收入",
    "营收": "营业收入",
    "销售收入": "营业收入",
    "归属于上市公司股东的扣除非经常性损益的净利润":
        "归属于上市公司股东的扣除非经常性损益的净利润",
    "扣除非经常性损益的净利润": "归属于上市公司股东的扣除非经常性损益的净利润",
    "扣非净利润": "归属于上市公司股东的扣除非经常性损益的净利润",
    "扣非净利": "归属于上市公司股东的扣除非经常性损益的净利润",
    "归属于上市公司股东的净利润": "归属于上市公司股东的净利润",
    "归属于母公司股东的净利润": "归属于上市公司股东的净利润",
    "归母净利润": "归属于上市公司股东的净利润",
    "归母净利": "归属于上市公司股东的净利润",
    "净利润": "归属于上市公司股东的净利润",
    "净利": "归属于上市公司股东的净利润",
    "经营活动产生的现金流量净额": "经营活动产生的现金流量净额",
    "经营活动现金流量净额": "经营活动产生的现金流量净额",
    "经营现金流": "经营活动产生的现金流量净额",
    "现金流净额": "经营活动产生的现金流量净额",
    "归属于上市公司股东的净资产": "归属于上市公司股东的净资产",
    "归母净资产": "归属于上市公司股东的净资产",
    "净资产": "归属于上市公司股东的净资产",
    "归属于母公司所有者权益合计": "归属于母公司所有者权益合计",
    "所有者权益合计": "所有者权益合计",
    "股东权益合计": "所有者权益合计",
    "负债合计": "负债合计",
    "负债总额": "负债合计",
    "货币资金": "货币资金",
    "应收账款": "应收账款",
    "应收款": "应收账款",
    "存货": "存货",
    "固定资产": "固定资产",
}

# 题干里的页码提示：P177–P178 / 第177至178页 / P177（单页）。
_PAGE_RANGE_RE = re.compile(r"[Pp]\s*(\d{1,4})\s*(?:[–—\-~至]\s*[Pp]?\s*(\d{1,4}))?")
_CN_PAGE_RANGE_RE = re.compile(r"第\s*(\d{1,4})\s*(?:[–—\-~至]\s*(\d{1,4}))?\s*页")

# 长科目词：短别名若落在这些词内部则不算独立命中（如「应收款」不能从
# 「应收款项融资」「其他应收款」「长期应收款」里被切出来）。
_EXTRA_LONG_TERMS: tuple[str, ...] = (
    "应收款项融资", "其他应收款", "长期应收款", "固定资产情况",
    "期初余额", "期末余额", "期初金额", "本期增加金额", "本期减少金额",
    "在建工程转入", "权益工具投资", "资本溢价", "其他资本公积",
    "库存股", "其他权益工具投资公允价值变动", "处置或报废",
)

# 题干明确点名的报表：作为焦点词参与 BM25 整词路，避免合并/母公司表串味。
REPORT_SECTION_HINTS = ("合并资产负债表", "母公司资产负债表", "利润表", "现金流量表")
# 表格内同名行跨小节出现时，用题干点名的小节消歧（固定资产附注 / 其他综合收益）。
TABLE_SECTION_HINTS = (
    "账面原值", "累计折旧", "减值准备", "账面价值",
    "资产负债表口径", "利润表口径",
)

# 同比问法标记；命中后必须走 SQL yoy()，不允许生成层心算。
YOY_MARKERS = ("同比", "增长率", "同比增长", "同比下降", "较上年", "比上年", "较去年", "相比去年", "增幅", "降幅")


@dataclass
class QueryPlan:
    raw_query: str
    normalized_query: str
    company: str | None = None
    fiscal_year: int | None = None
    doc_type: str | None = None
    unit: str | None = None
    # 命中会计科目别名时记录事实表 metric，供 /api/ask 走结构化直答
    metric: str | None = None
    # 题干显式给出的页码提示（如 P177–P178）；未给出时为 None
    page_range: tuple[int, int] | None = None
    # 「」内科目词，作为 BM25 整词召回的焦点词（高精度，避免句式模板词稀释）
    focus_terms: list[str] = field(default_factory=list)
    # 原始「」焦点词（未做同义扩展），用于证据打包时优先于扩展词
    primary_focus_terms: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)

    @property
    def has_filter(self) -> bool:
        return any(
            value is not None
            for value in (self.company, self.fiscal_year, self.doc_type)
        )


def detect_company(query: str) -> str | None:
    """按别名识别公司（长名优先，避免「宁德」抢先匹配）。"""
    for alias in sorted(COMPANY_ALIASES, key=len, reverse=True):
        if alias in query:
            return COMPANY_ALIASES[alias]
    return None


def detect_fiscal_year(query: str) -> int | None:
    """识别 20xx 年（含「2024年」「2024 年度」）；非法年份返回 None。"""
    for match in re.finditer(r"(20\d{2})\s*年", query):
        year = int(match.group(1))
        if year in VALID_YEARS:
            return year
    # 纯四位年份（如「比亚迪2024营收」）
    for match in re.finditer(r"(?<!\d)(20\d{2})(?!\d)", query):
        year = int(match.group(1))
        if year in VALID_YEARS:
            return year
    return None


def detect_doc_type(query: str) -> str | None:
    if "年报" in query or "年度报告" in query:
        return "年报"
    if "公告" in query:
        return "公告"
    return None


def detect_unit(query: str) -> str | None:
    for marker in UNIT_MARKERS:
        if marker in query:
            return marker
    return None


def detect_focus_terms(query: str) -> list[str]:
    """提取「」/""内的科目词，去空白、去重、保序。

    这类词是用户明确点名的查询对象（如「应收票据」），
    作为 BM25 整词召回的焦点词，避免被句式模板词（年报/期末余额/多少）稀释。
    """
    terms: list[str] = []
    for match in _FOCUS_RE.finditer(query or ""):
        term = re.sub(r"\s+", "", match.group(1)).strip()
        if term and term not in terms:
            terms.append(term)
    return terms


def _known_long_terms() -> set[str]:
    """已知会计科目词：用于判断短别名是否只是长科目的一部分。"""
    from app.retrieval.hybrid import ACCOUNTING_TERMS  # 延迟导入，避免模块循环

    return set(ACCOUNTING_TERMS) | set(FACT_METRIC_ALIASES) | set(_EXTRA_LONG_TERMS)


def _alias_is_independent(text: str, alias: str, start: int, known: set[str]) -> bool:
    """别名出现区间是否被更长的已知科目词覆盖。"""
    end = start + len(alias)
    for term in known:
        if len(term) <= len(alias):
            continue
        for match in re.finditer(re.escape(term), text):
            if match.start() <= start and end <= match.end():
                return False
    return True


def detect_metric(query: str) -> str | None:
    """口语/报表别名 → 事实表 metric。

    长别名优先；短别名必须独立出现，不能被更长科目词包含（例如「应收款」
    不应从「应收款项融资」「其他应收款」「长期应收款」中被切出来）。
    """
    text = str(query or "")
    known = _known_long_terms()
    for alias in sorted(FACT_METRIC_ALIASES, key=len, reverse=True):
        positions = [
            match.start() for match in re.finditer(re.escape(alias), text)
            if _alias_is_independent(text, alias, match.start(), known)
        ]
        if positions:
            return FACT_METRIC_ALIASES[alias]
    return None


def detect_page_range(query: str) -> tuple[int, int] | None:
    """解析题干页码提示；支持 P177–P178、P177、第177至178页。"""
    text = str(query or "")
    for pattern in (_PAGE_RANGE_RE, _CN_PAGE_RANGE_RE):
        for match in pattern.finditer(text):
            start = int(match.group(1))
            end = int(match.group(2) or start)
            if start <= 0 or end <= 0:
                continue
            return (start, end) if start <= end else (end, start)
    return None


def is_yoy_query(query: str) -> bool:
    """同比类问法：必须交给 SQL yoy()，不允许 LLM 心算。"""
    text = str(query or "")
    return any(marker in text for marker in YOY_MARKERS)


def detect_base_year(query: str, current_year: int) -> int:
    """显式给出对比年份时取小于当前年份的最近一个，否则默认上一年。"""
    years = {
        int(match.group(1))
        for match in re.finditer(r"(?<!\d)(20\d{2})(?!\d)", str(query or ""))
        if int(match.group(1)) in VALID_YEARS and int(match.group(1)) < current_year
    }
    return max(years) if years else current_year - 1


def expand_synonym_terms(query: str, focus_terms: list[str]) -> list[str]:
    """把查询中出现的口语别名映射为账面规范词，追加到焦点词。

    - 扫描范围：「」内焦点词 + 整句（覆盖"营收是多少"这类无引号口语题）
    - 只追加规范词，不删除用户原词；去重保序；规范词 == 原词时不重复添加。
    - 匹配用"长别名优先"，避免"净利"先于"净利润"命中导致漏映射。
    """
    extras: list[str] = []
    seen = set(focus_terms)
    scopes = list(focus_terms) + [query or ""]
    joined = " ".join(scopes)
    for alias in sorted(ACCOUNTING_SYNONYMS, key=len, reverse=True):
        canonical = ACCOUNTING_SYNONYMS[alias]
        if alias in joined and canonical not in seen:
            extras.append(canonical)
            seen.add(canonical)
    return extras


def expand_queries(
    raw_query: str,
    *,
    company: str | None,
    fiscal_year: int | None,
    unit: str | None,
) -> list[str]:
    """生成 1~3 条扩展查询：原句 + 实体补全句 + 单位口径句（去重、保序）。"""
    queries = [raw_query.strip()]
    parts: list[str] = []
    if company:
        parts.append(company)
    if fiscal_year:
        parts.append(f"{fiscal_year}年")
    if parts:
        augmented = " ".join(parts) + " " + raw_query.strip()
        queries.append(augmented)
    if unit and company:
        queries.append(f"{company} {raw_query.strip()} {unit}")
    seen: set[str] = set()
    result: list[str] = []
    for query in queries:
        if query not in seen:
            seen.add(query)
            result.append(query)
    return result


def rewrite_query(raw_query: str) -> QueryPlan:
    """把自然语言问题解析为 QueryPlan（识别失败不抛错，返回空过滤条件）。"""
    query = str(raw_query or "").strip()
    company = detect_company(query)
    fiscal_year = detect_fiscal_year(query)
    doc_type = detect_doc_type(query)
    unit = detect_unit(query)
    metric = detect_metric(query)
    page_range = detect_page_range(query)
    focus_terms = detect_focus_terms(query)
    primary_focus_terms = list(focus_terms)
    # 题干点名表格小节时同时加入召回焦点与证据打包原始焦点，避免同名行串到别的小节
    section_hints = [
        term for term in TABLE_SECTION_HINTS if term in query and term not in focus_terms
    ]
    primary_focus_terms += section_hints
    focus_terms += section_hints
    # 口语别名→规范词：追加账面规范词作焦点，提升 BM25 整词路对口语提问的召回
    focus_terms = focus_terms + expand_synonym_terms(query, focus_terms)
    # 题干明确点名报表时追加为焦点词，压低母公司/关联方等相似科目的干扰
    focus_terms = focus_terms + [
        term for term in REPORT_SECTION_HINTS if term in query and term not in focus_terms
    ]
    return QueryPlan(
        raw_query=query,
        normalized_query=query,
        company=company,
        fiscal_year=fiscal_year,
        doc_type=doc_type,
        unit=unit,
        metric=metric,
        page_range=page_range,
        focus_terms=focus_terms,
        primary_focus_terms=primary_focus_terms,
        queries=expand_queries(
            query, company=company, fiscal_year=fiscal_year, unit=unit
        ),
    )
