"""年报元数据抽取：manifest.json 提供公司/类型/发布日期，文本提供年度与单位。"""

import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.config import DATA_DIR
from app.ingestion.annual_parser import make_doc_id

MANIFEST_PATH = DATA_DIR / "annual_reports" / "raw" / "manifest.json"
SECTION_PATH = " / "

# 「单位：千元」「财务附注中报表的单位为：千元」等口径行
UNIT_RE = re.compile(r"单位(?:为)?\s*[：:]\s*(千元|万元|百万元|元/股|元|%)")
# 标题中的 fiscal_year，如「2025 年年度报告」
YEAR_RE = re.compile(r"(20\d{2})\s*年")
# 文件名中的 fiscal_year，如「宁德时代_2025_年报.pdf」
FILE_YEAR_RE = re.compile(r"_((?:19|20)\d{2})(?:_|\b)")


class ReportMetadata(BaseModel):
    """一份年报/公告的稳定元数据，对齐方案 §5.1。"""

    doc_id: str = Field(min_length=1)
    company: str = Field(min_length=1)
    doc_type: Literal["年报", "公告"]
    fiscal_year: int = Field(gt=1900)
    publish_date: date
    unit: str = ""
    source_file: str

    @field_validator("unit", mode="before")
    @classmethod
    def empty_to_default(cls, value: object) -> str:
        return value or ""


def load_manifest(path: str | Path | None = None) -> list[dict]:
    """读取 manifest.json，返回条目列表。"""
    manifest_path = Path(path) if path else MANIFEST_PATH
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def find_manifest_entry(
    pdf_path: str | Path,
    manifest: list[dict] | None = None,
) -> dict:
    """按文件名定位 manifest 条目；找不到则抛错，禁止静默猜测元数据。"""
    entries = manifest if manifest is not None else load_manifest()
    filename = Path(pdf_path).name
    for entry in entries:
        if entry.get("file") == filename:
            return entry
    raise ValueError(f"manifest 中未找到条目：{filename}")


def extract_fiscal_year(*texts: str, fallback: int | None = None) -> int:
    """从标题/文件名中抽取会计年度；找不到时用 manifest 年份兜底。"""
    for text in texts:
        match = YEAR_RE.search(text or "")
        if match:
            return int(match.group(1))
    if fallback is not None:
        return fallback
    raise ValueError("未能从标题或文件名抽取 fiscal_year")


def extract_unit(text: str) -> str:
    """从文本中抽取首个「单位：千元」口径；无则空串。"""
    match = UNIT_RE.search(text or "")
    return match.group(1) if match else ""


def build_metadata(
    pdf_path: str | Path,
    *,
    pages: list[dict] | None = None,
    manifest: list[dict] | None = None,
) -> ReportMetadata:
    """从 manifest + PDF 文件名 + 逐页文本构建元数据。"""
    pdf = Path(pdf_path)
    entry = find_manifest_entry(pdf, manifest)

    # publish_date 从 manifest.date（ISO 格式）读取
    publish_date = date.fromisoformat(entry["date"])

    # fiscal_year 优先从文件名（宁德时代_2025_年报）/标题抽取，兜底用发布日期年份
    title = str(entry.get("title", ""))
    file_year_match = FILE_YEAR_RE.search(pdf.stem)
    fiscal_year = extract_fiscal_year(
        title,
        fallback=int(file_year_match.group(1)) if file_year_match else publish_date.year,
    )

    # unit：扫描页面文本，取首个匹配（P11 / P111 均为千元）
    unit = ""
    if pages:
        for page in pages:
            unit = extract_unit(page.get("text", ""))
            if unit:
                break

    return ReportMetadata(
        doc_id=make_doc_id(pdf),
        company=entry["company"],
        doc_type=entry["kind"],
        fiscal_year=fiscal_year,
        publish_date=publish_date,
        unit=unit,
        source_file=pdf.name,
    )
