import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

DocType = Literal["年报", "公告"]


def make_chunk_id(doc_id: str, page_start: int, section: str) -> str:
    """按「文档 + 起始页 + 章节路径」生成稳定 chunk id（uuid5）。

    同一份 PDF 重复解析、切分不应产生不同 ID，便于去重与增量索引。
    """
    key = f"annual-report-rag/chunk/{doc_id}/{page_start}/{section}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))


class AnnualReportChunk(BaseModel):
    """一个可检索的年报 chunk；字段对齐方案 §5.1。"""

    id: str = ""
    doc_id: str = Field(min_length=1)
    company: str = Field(min_length=1)
    doc_type: DocType
    fiscal_year: int = Field(gt=0)
    publish_date: date
    section: str = Field(min_length=1)
    page_start: int = Field(gt=0)
    page_end: int = Field(gt=0)
    unit: str = Field(min_length=1)
    parent_id: str = Field(min_length=1)
    is_table: bool = True
    text: str = ""

    @model_validator(mode="after")
    def fill_id_and_check_pages(self) -> "AnnualReportChunk":
        if self.page_end < self.page_start:
            raise ValueError("page_end 不能早于 page_start")
        if not self.id:
            self.id = make_chunk_id(self.doc_id, self.page_start, self.section)
        return self
