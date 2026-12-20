"""跨页表格父子块切分（方案 §5.2，small-to-big）。

识别含「单位：千元/元」的连续表格页（如 P111–P113 合并资产负债表），
合并为 1 个父块（带表头/单位/页码范围），再按科目组切成子块供检索。
命中子块后由检索层用 parent_id 取父块送模型。
"""

import re
from dataclasses import dataclass, field

from app.ingestion.metadata import SECTION_PATH, extract_unit

# 页眉：公司名 + 年份 + "年度报告全文"，或纯页码行
HEADER_RE = re.compile(r"年度报告全文\s*$")
PAGE_NUMBER_RE = re.compile(r"^\d{1,4}$")

# 科目组顺序（合并资产负债表）；每组起始标记。
# 宁德用「流动资产：」带冒号，比亚迪用「流动资产」不带冒号且末组叫「股东权益」，
# 统一按规范名匹配（去冒号 + 别名归一），section_hint 输出规范名。
SECTION_MARKERS = (
    "流动资产",
    "非流动资产",
    "流动负债",
    "非流动负债",
    "所有者权益",
)
_SECTION_ALIAS = {"股东权益": "所有者权益"}  # 比亚迪口径
# 下一个独立报表（出现即停止当前父块）：宁德「母公司资产负债表」、比亚迪「公司资产负债表」。
# 排除「合并资产负债表」自身，避免把起始行误判为结束边界。
NEXT_TABLE_RE = re.compile(r"^\d{1,2}、(?!合并资产负债表).*资产负债表$")


@dataclass
class TableLine:
    text: str
    page: int


@dataclass
class ChildBlock:
    child_id: str
    parent_id: str
    section_hint: str
    page_start: int
    page_end: int
    text: str
    char_count: int = 0

    def to_dict(self) -> dict:
        return {
            "child_id": self.child_id,
            "parent_id": self.parent_id,
            "section_hint": self.section_hint,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "char_count": self.char_count,
            "text": self.text,
        }


@dataclass
class ParentBlock:
    id: str
    section: str
    page_start: int
    page_end: int
    unit: str
    text: str
    doc: str = ""
    children: list[ChildBlock] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "section": self.section,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "unit": self.unit,
            "char_count": len(self.text),
            "text": self.text,
            "children": [child.to_dict() for child in self.children],
        }


def _clean_lines(pages: list[dict]) -> list[TableLine]:
    """去掉页眉/纯页码行，保留其余文本行并附物理页码。"""
    cleaned: list[TableLine] = []
    for page in pages:
        page_num = int(page["page"])
        for raw in page["text"].splitlines():
            line = raw.strip()
            if not line or PAGE_NUMBER_RE.match(line) or HEADER_RE.search(line):
                continue
            cleaned.append(TableLine(text=line, page=page_num))
    return cleaned


def _is_table_start(
    index: int, lines: list[TableLine], unit_hint: str = ""
) -> bool:
    """表格起点：出现「合并资产负债表」标题。

    单位行是可选信号：宁德在标题后写「单位：千元」，比亚迪不写、由报告级
    metadata 提供单位。标题正则本身足够严格，纯文本页不会误命中。
    """
    line = lines[index].text
    if not re.match(r"^\d{1,2}、合并资产负债表$", line):
        return False
    window = " ".join(item.text for item in lines[index : index + 12])
    return bool(extract_unit(window) or unit_hint)


def _build_parent(
    lines: list[TableLine],
    start: int,
    end: int,
    *,
    doc_id: str = "",
    doc: str = "",
) -> ParentBlock:
    """从 start..end（含）构建父块与科目组子块。"""
    segment = lines[start : end + 1]
    parent_text = " ".join(item.text for item in segment)
    unit = extract_unit(parent_text)
    page_start, page_end = segment[0].page, segment[-1].page

    # 子块切分：找科目组标记的行索引（相对 segment）
    # 兼容「流动资产」/「流动资产：」两种写法，以及比亚迪「股东权益」别名。
    marker_positions: list[tuple[int, str]] = []
    seen_markers: set[str] = set()
    for idx, item in enumerate(segment):
        normalized = item.text.rstrip("：:")
        normalized = _SECTION_ALIAS.get(normalized, normalized)
        # 每种科目组只取首次出现为边界：比亚迪「股东权益」在合计行反复出现，
        # 不去重会把同一权益段切成多块（章节标题 ≠ 科目合计行）。
        if normalized in SECTION_MARKERS and normalized not in seen_markers:
            marker_positions.append((idx, normalized))
            seen_markers.add(normalized)
    # 表头块（从父块首行到第一个科目组标记前）
    boundaries = [(0, "表头与编制信息")] + [
        (pos, marker.rstrip("：")) for pos, marker in marker_positions
    ]
    boundaries.append((len(segment), ""))

    parent_id = f"{doc_id}-BS-P{page_start}_P{page_end}" if doc_id else f"BS-P{page_start}_P{page_end}"
    children: list[ChildBlock] = []
    for order, ((begin, hint), (next_begin, _)) in enumerate(
        zip(boundaries[:-1], boundaries[1:]), start=1
    ):
        part = segment[begin:next_begin]
        if not part:
            continue
        text = " ".join(item.text for item in part)
        if not text.strip():
            continue
        children.append(
            ChildBlock(
                child_id=f"{parent_id}_C{order}",
                parent_id=parent_id,
                section_hint=hint,
                page_start=part[0].page,
                page_end=part[-1].page,
                text=text,
                char_count=len(text),
            )
        )

    return ParentBlock(
        id=parent_id,
        section=f"二、财务报表{SECTION_PATH}1、合并资产负债表",
        page_start=page_start,
        page_end=page_end,
        unit=unit,
        text=parent_text,
        doc=doc,
        children=children,
    )


def chunk_balance_sheet(
    pages: list[dict],
    *,
    doc_id: str = "",
    doc: str = "",
    unit_hint: str = "",
) -> ParentBlock:
    """定位并切分合并资产负债表；找不到或边界异常时抛 ValueError。

    unit_hint：报告级单位（如比亚迪年报的「元」），供标题页无「单位：X」行时兜底。
    """
    lines = _clean_lines(pages)
    starts = [idx for idx in range(len(lines)) if _is_table_start(idx, lines, unit_hint)]
    if not starts:
        raise ValueError("未找到含「合并资产负债表」的表格页")
    start = starts[0]

    end = None
    for idx in range(start + 1, len(lines)):
        if NEXT_TABLE_RE.match(lines[idx].text):
            end = idx - 1
            break
    if end is None:
        raise ValueError("合并资产负债表未找到结束边界（下一个报表标题）")

    parent = _build_parent(lines, start, end, doc_id=doc_id, doc=doc)
    if not parent.unit and unit_hint:
        parent.unit = unit_hint
    return parent


# 附注高频表：标题形如「17、固定资产」「46、其他综合收益」。
_APPENDIX_TITLE_RE = re.compile(
    r"^(\d{1,2})、(固定资产|其他综合收益)(?:情况)?(?=\s|$|[：:。])"
)
_APPENDIX_NUMBER_RE = re.compile(r"^(\d{1,2})、")
# 附注表内的行组标记：「一、账面原值」「（1）固定资产情况」「1.期初余额」。
_APPENDIX_ROW_RE = re.compile(r"^(?:[一二三四五六七八九十]+、|（\d+）|\(\d+\)|\d+\.)")


def chunk_appendix_tables(
    pages: list[dict],
    *,
    doc_id: str = "",
    doc: str = "",
    unit_hint: str = "",
    window_pages: int = 2,
) -> list[ParentBlock]:
    """为固定资产/其他综合收益附注表生成跨页父子块（最小 2 页窗口）。

    只处理「有编号标题 + 单位行 + 连续表格页」的表；表头/单位与相邻页金额
    留在同一个父块里，子块按行组切分供检索。找不到时返回空列表，不影响主索引。
    """
    lines = _clean_lines(pages)
    starts = [
        index for index, line in enumerate(lines)
        if _APPENDIX_TITLE_RE.match(line.text)
    ]
    parents: list[ParentBlock] = []
    for start in starts:
        title_match = _APPENDIX_TITLE_RE.match(lines[start].text)
        if title_match is None:
            continue
        table_number = int(title_match.group(1))
        title = title_match.group(2)
        window = " ".join(item.text for item in lines[start : start + 12])
        unit = extract_unit(window) or unit_hint
        if not unit:
            continue
        start_page = lines[start].page
        end = start
        for index in range(start + 1, len(lines)):
            line = lines[index]
            if line.page > start_page + window_pages - 1:
                break
            next_number = _APPENDIX_NUMBER_RE.match(line.text)
            if next_number and int(next_number.group(1)) > table_number:
                break  # 下一个编号表开始，当前附注表结束
            end = index
        segment = lines[start : end + 1]
        page_start, page_end = segment[0].page, segment[-1].page
        if page_end <= page_start:
            continue  # 只对跨页附注表建父子块；单页表沿用既有节块
        parent_id = (
            f"{doc_id}-APP-{title}-P{page_start}_P{page_end}" if doc_id
            else f"APP-{title}-P{page_start}_P{page_end}"
        )

        boundaries = [0]
        for offset, item in enumerate(segment[1:], start=1):
            if _APPENDIX_ROW_RE.match(item.text):
                boundaries.append(offset)
        boundaries.append(len(segment))
        children: list[ChildBlock] = []
        for order, (begin, finish) in enumerate(zip(boundaries[:-1], boundaries[1:]), start=1):
            part = segment[begin:finish]
            text = " ".join(item.text for item in part).strip()
            if not text:
                continue
            if len(text) < 20 and children:
                previous = children[-1]
                previous.text = f"{previous.text} {text}"
                previous.page_end = part[-1].page
                previous.char_count = len(previous.text)
                continue
            hint = part[0].text[:24] if begin else "表头与编制信息"
            children.append(
                ChildBlock(
                    child_id=f"{parent_id}_C{order}",
                    parent_id=parent_id,
                    section_hint=hint,
                    page_start=part[0].page,
                    page_end=part[-1].page,
                    text=text,
                    char_count=len(text),
                )
            )
        parents.append(
            ParentBlock(
                id=parent_id,
                section=f"七、合并财务报表项目注释{SECTION_PATH}{title}",
                page_start=page_start,
                page_end=page_end,
                unit=unit,
                text=" ".join(item.text for item in segment),
                doc=doc,
                children=children,
            )
        )
    return parents


def naive_fixed_chunks(text: str, size: int = 500) -> list[dict]:
    """固定字数硬切分，用于对照实验（复现断裂块）。"""
    return [
        {"chunk_id": f"naive_{idx}", "text": text[offset : offset + size]}
        for idx, offset in enumerate(range(0, len(text), size), start=1)
    ]
