"""幂等构建年报向量索引：解析 → 父子块切分 → BGE-M3 编码 → Qdrant 写入。

用法（项目根 backend/ 下）：
    python ../scripts/build_report_index.py --pdf-name 宁德时代_2025_年报.pdf
    python ../scripts/build_report_index.py --all-annual          # 6 份年报批量（T18）
    python ../scripts/build_report_index.py --all-annual --recreate

重复执行不会重复灌数：内容哈希未变的点跳过重算，只刷新 payload。
批量模式逐篇幂等，单篇失败不阻断其余，失败项写入覆盖率报告。
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# 允许从 scripts/ 直接运行时导入 app
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import DATA_DIR, get_settings  # noqa: E402
from app.embedding.service import get_embedder  # noqa: E402
from app.indexing.qdrant_store import QdrantStore  # noqa: E402
from app.indexing.service import index_report_table  # noqa: E402
from app.ingestion.annual_parser import parse_annual_pdf  # noqa: E402
from app.ingestion.metadata import build_metadata, load_manifest  # noqa: E402
from app.ingestion.table_chunker import (  # noqa: E402
    chunk_appendix_tables,
    chunk_balance_sheet,
)

RAW_DIR = DATA_DIR / "annual_reports" / "raw"
DEFAULT_PDF = "宁德时代_2025_年报.pdf"


def build(pdf_name: str, recreate: bool = False) -> dict:
    """索引单份年报；失败时抛异常（由调用方记录）。"""
    settings = get_settings()
    pdf_path = RAW_DIR / pdf_name
    if not pdf_path.is_file():
        raise FileNotFoundError(f"年报 PDF 不存在：{pdf_path}")

    pages = parse_annual_pdf(pdf_path)
    metadata = build_metadata(pdf_path, pages=pages)
    parent = chunk_balance_sheet(
        pages, doc_id=metadata.doc_id, doc=pdf_name, unit_hint=metadata.unit
    )

    store = QdrantStore(collection=settings.report_collection)
    store.ensure_collection(recreate=recreate)
    embedder = get_embedder()
    result = index_report_table(parent, metadata, store, embedder)
    appendix = chunk_appendix_tables(
        pages, doc_id=metadata.doc_id, doc=pdf_name, unit_hint=metadata.unit
    )
    for item in appendix:
        index_report_table(item, metadata, store, embedder)

    return {
        "pdf": pdf_name,
        "company": metadata.company,
        "fiscal_year": metadata.fiscal_year,
        "unit": parent.unit,
        "collection": store.collection,
        "vector_dim": store.dimension,
        "pages": len(pages),
        "parent_pages": f"P{parent.page_start}-P{parent.page_end}",
        "appendix_tables": [
            {
                "title": item.section.rsplit("/", 1)[-1].strip(),
                "pages": f"P{item.page_start}-P{item.page_end}",
                "children": len(item.children) + 1,
            }
            for item in appendix
        ],
        "chunk_count": len(parent.children) + 1 + sum(
            len(item.children) + 1 for item in appendix
        ),
        "collection_count": store.count(),
        **result.as_dict(),
    }


def build_all_annual(recreate: bool = False) -> dict:
    """批量索引 manifest 中 6 份年报，逐篇幂等，失败项不阻断其余。"""
    settings = get_settings()
    store = QdrantStore(collection=settings.report_collection)
    # 批量模式只在开头重建一次 collection，避免逐篇 --recreate 清空已灌入数据
    store.ensure_collection(recreate=recreate)
    embedder = get_embedder()

    annuals = [
        entry["file"]
        for entry in load_manifest()
        if entry.get("kind") == "年报"
    ]
    reports: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for pdf_name in annuals:
        pdf_path = RAW_DIR / pdf_name
        try:
            if not pdf_path.is_file():
                raise FileNotFoundError(f"年报 PDF 不存在：{pdf_path}")
            pages = parse_annual_pdf(pdf_path)
            metadata = build_metadata(pdf_path, pages=pages)
            parent = chunk_balance_sheet(
                pages, doc_id=metadata.doc_id, doc=pdf_name, unit_hint=metadata.unit
            )
            result = index_report_table(parent, metadata, store, embedder)
            appendix = chunk_appendix_tables(
                pages, doc_id=metadata.doc_id, doc=pdf_name, unit_hint=metadata.unit
            )
            for item in appendix:
                index_report_table(item, metadata, store, embedder)
            reports.append(
                {
                    "pdf": pdf_name,
                    "company": metadata.company,
                    "fiscal_year": metadata.fiscal_year,
                    "unit": parent.unit,
                    "pages": len(pages),
                    "parent_pages": f"P{parent.page_start}-P{parent.page_end}",
                    "appendix_tables": [
                        f"{item.section.rsplit('/', 1)[-1].strip()} "
                        f"P{item.page_start}-P{item.page_end}"
                        for item in appendix
                    ],
                    "children": len(parent.children) + 1 + sum(
                        len(item.children) + 1 for item in appendix
                    ),
                    "embedded": result.embedded,
                    "skipped": result.skipped,
                    "status": "ok",
                }
            )
        except Exception as exc:  # noqa: BLE001 - 批量模式逐篇记录失败，不静默跳过
            failures.append(
                {
                    "pdf": pdf_name,
                    "error": f"{exc.__class__.__name__}: {exc}",
                }
            )

    return {
        "mode": "all-annual",
        "collection": store.collection,
        "vector_dim": store.dimension,
        "annual_count": len(annuals),
        "succeeded": len(reports),
        "failed": len(failures),
        "collection_count": store.count(),
        "reports": reports,
        "failures": failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="构建年报向量索引（幂等）")
    parser.add_argument(
        "--pdf-name", default=DEFAULT_PDF, help=f"单篇 PDF 文件名（默认 {DEFAULT_PDF}）"
    )
    parser.add_argument(
        "--all-annual", action="store_true", help="批量索引 manifest 中 6 份年报（T18）"
    )
    parser.add_argument(
        "--recreate", action="store_true", help="重建 collection（维度变更时使用）"
    )
    args = parser.parse_args()

    if args.all_annual:
        report = build_all_annual(recreate=args.recreate)
        out_name = "index_coverage_report.json"
    else:
        report = build(args.pdf_name, recreate=args.recreate)
        out_name = "index_build_report.json"

    out_dir = DATA_DIR / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / out_name
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
