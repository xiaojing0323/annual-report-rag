"""按标题层级把年报逐页文本切成节，生成 section 路径与页码范围。

识别三级标题：一/二/…（level1）、（一）/（二）（level2）、1、/2、（level3）。
section 路径由当前生效的各级标题用 `` / `` 连接；遇到更高级标题时重置下级。
"""

import re
from dataclasses import dataclass, field

from app.ingestion.metadata import SECTION_PATH, extract_unit

HEADING_LEVEL1_RE = re.compile(r"^[一二三四五六七八九十百]+、\S")
HEADING_LEVEL2_RE = re.compile(r"^（[一二三四五六七八九十百]+）\S")
HEADING_LEVEL3_RE = re.compile(r"^\d{1,2}、\S")


@dataclass
class SectionChunk:
    """一个标题层级节（可跨页）；字段供 T05 表格切分与 T06 索引使用。"""

    section: str
    text: str
    page_start: int
    page_end: int
    unit: str = ""

    def to_dict(self) -> dict:
        return {
            "section": self.section,
            "text": self.text,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "unit": self.unit,
        }


def _heading_level(line: str) -> int:
    """返回标题层级（1/2/3），非标题返回 0。"""
    if HEADING_LEVEL1_RE.match(line):
        return 1
    if HEADING_LEVEL2_RE.match(line):
        return 2
    if HEADING_LEVEL3_RE.match(line):
        return 3
    return 0


def _build_path(headings: dict[int, str]) -> str:
    parts = [headings[level] for level in (1, 2, 3) if headings.get(level)]
    return SECTION_PATH.join(parts)


class SectionChunker:
    """流式累积标题下的文本，超过 max_chars 时在行边界切分。"""

    def __init__(self, max_chars: int = 800) -> None:
        if max_chars <= 0:
            raise ValueError("max_chars 必须为正整数")
        self.max_chars = max_chars
        self.headings: dict[int, str] = {}
        self.chunks: list[SectionChunk] = []
        self._lines: list[str] = []
        self._page_start: int = 0
        self._page_end: int = 0

    def _flush(self) -> None:
        if not self._lines:
            return
        text = "\n".join(self._lines).strip()
        if text:
            self.chunks.append(
                SectionChunk(
                    section=_build_path(self.headings) or "正文",
                    text=text,
                    page_start=self._page_start,
                    page_end=self._page_end,
                    unit=extract_unit(text),
                )
            )
        self._lines = []
        self._page_start = 0
        self._page_end = 0

    def _add_line(self, line: str, page: int) -> None:
        stripped = line.strip()
        if not stripped:
            return
        # 单块超长：在行边界切出一块，新块继承当前标题与当前页
        if self._lines and len("\n".join(self._lines)) + len(stripped) > self.max_chars:
            self._flush()
        if not self._lines:
            self._page_start = page
        self._lines.append(stripped)
        self._page_end = page

    def feed_page(self, text: str, page: int) -> None:
        for line in text.splitlines():
            stripped = line.strip()
            level = _heading_level(stripped)
            if level:
                self._flush()
                # 遇到更高级标题时清空更低级的标题（level 数字越大越低）
                for deeper in range(level, 4):
                    self.headings.pop(deeper, None)
                self.headings[level] = stripped
                # 标题行本身作为新块首行
                self._add_line(stripped, page)
            else:
                self._add_line(line, page)

    def finish(self) -> list[SectionChunk]:
        self._flush()
        return self.chunks


def chunk_sections(pages: list[dict], max_chars: int = 800) -> list[SectionChunk]:
    """对 parse_annual_pdf 的输出逐页切节。"""
    chunker = SectionChunker(max_chars=max_chars)
    for page in pages:
        chunker.feed_page(page["text"], int(page["page"]))
    return chunker.finish()
