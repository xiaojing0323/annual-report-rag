"""年报 PDF 解析器：逐页抽取文本，页序从物理页 1 起算。

年报按页保留原始文本（含换行），不做跨页合并或条款清洗，
供 T04 标题层级切分与 T05 表格父子块切分使用。anatomy/pages_text.json 是本模块
输出去空白后的线性化结果，用于逐页对齐校验。
"""

import hashlib
import logging
import uuid
from pathlib import Path

import pymupdf

logger = logging.getLogger(__name__)


class AnnualParseError(RuntimeError):
    """PDF 无法读取或抽取失败时抛出，禁止静默返回空页列表。"""


def make_doc_id(path: str | Path) -> str:
    """用「文件名 + 内容 sha256」生成稳定 doc_id，对齐方案 §5.1。"""
    pdf_path = Path(path)
    digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"annual-report-rag/doc/{pdf_path.name}/{digest}"))


def parse_annual_pdf(
    path: str | Path,
    *,
    doc_id: str | None = None,
) -> list[dict]:
    """逐页解析年报 PDF，返回 ``[{"page", "text", "doc_id"}, ...]``。

    ``page`` 从 1 起算（物理页序，与 anatomy/pages_text.json 索引 +1 对齐）。
    任何读取/抽取失败都抛 :class:`AnnualParseError`，不静默丢页。
    """
    pdf_path = Path(path)
    if not pdf_path.is_file():
        raise AnnualParseError(f"PDF 文件不存在：{pdf_path}")
    resolved_doc_id = doc_id or make_doc_id(pdf_path)
    try:
        with pymupdf.open(pdf_path) as document:
            if document.page_count == 0:
                raise AnnualParseError(f"PDF 无页面：{pdf_path}")
            pages: list[dict] = []
            for index in range(document.page_count):
                try:
                    text = document[index].get_text("text")
                except Exception as exc:
                    raise AnnualParseError(
                        f"第 {index + 1} 页文本抽取失败：{exc.__class__.__name__}: {exc}"
                    ) from exc
                pages.append(
                    {"page": index + 1, "text": text, "doc_id": resolved_doc_id}
                )
    except AnnualParseError:
        raise
    except Exception as exc:
        logger.error(
            "annual_pdf_parse_failed",
            extra={"path": str(pdf_path), "error": f"{exc.__class__.__name__}: {exc}"},
        )
        raise AnnualParseError(
            f"PDF 解析失败：{pdf_path}（{exc.__class__.__name__}: {exc}）"
        ) from exc

    logger.info(
        "annual_pdf_parsed",
        extra={"path": str(pdf_path), "page_count": len(pages), "doc_id": resolved_doc_id},
    )
    return pages
