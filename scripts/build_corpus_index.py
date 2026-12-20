"""T19：索引 14 份公告 + 6 份年报的非表格章节（方案 §1.1 语料覆盖补齐）。

- 公告：无「合并资产负债表」，走 section_chunker 节块；fiscal_year 用披露年份
  （标题里的年份多为业务年度，如「2024年员工持股计划」会是 2026 披露，口径不统一）。
- 年报非表格章节：T18 已索引资产负债表父子块，这里只索引 section_chunker
  产出、且 section 不含「合并资产负债表」的节块，避免与父子块重复。

用法（项目根 backend/ 下）：
    python ../scripts/build_corpus_index.py
    python ../scripts/build_corpus_index.py --annuals-only
    python ../scripts/build_corpus_index.py --announcements-only

幂等：内容哈希未变的节块跳过重算；重复执行 chunk_count 不增长。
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
from app.indexing.service import index_sections  # noqa: E402
from app.ingestion.annual_parser import parse_annual_pdf  # noqa: E402
from app.ingestion.metadata import build_metadata, load_manifest  # noqa: E402
from app.ingestion.section_chunker import chunk_sections  # noqa: E402

RAW_DIR = DATA_DIR / "annual_reports" / "raw"
# 资产负债表父子块由 T18 索引，节块模式下跳过对应章节避免重复
TABLE_SECTION_MARK = "合并资产负债表"


def _index_doc(
    pdf_name: str,
    *,
    entry: dict,
    store: QdrantStore,
    embedder: Any,
    fiscal_year_override: int | None = None,
    skip_table_section: bool = False,
) -> dict[str, Any]:
    """解析 → 切节 → 索引单份文档，返回覆盖统计。"""
    pdf_path = RAW_DIR / pdf_name
    pages = parse_annual_pdf(pdf_path)
    metadata = build_metadata(pdf_path, pages=pages)
    original_year = metadata.fiscal_year
    if fiscal_year_override is not None:
        metadata = metadata.model_copy(update={"fiscal_year": fiscal_year_override})

    sections = chunk_sections(pages, max_chars=800)
    if skip_table_section:
        sections = [
            s for s in sections if TABLE_SECTION_MARK not in (s.section or "")
        ]
    sections = [s for s in sections if s.text.strip()]

    result = index_sections(sections, metadata, store, embedder)
    return {
        "pdf": pdf_name,
        "company": metadata.company,
        "doc_type": metadata.doc_type,
        "fiscal_year": metadata.fiscal_year,
        "fiscal_year_original": original_year,
        "pages": len(pages),
        "sections": len(sections),
        "embedded": result.embedded,
        "skipped": result.skipped,
        "status": "ok",
    }


def build_corpus(
    *,
    annuals: bool = True,
    announcements: bool = True,
) -> dict[str, Any]:
    """批量索引公告与年报非表格章节，逐份幂等，失败不阻断其余。"""
    settings = get_settings()
    store = QdrantStore(collection=settings.report_collection)
    store.ensure_collection(recreate=False)
    embedder = get_embedder()

    manifest = load_manifest()
    targets = [
        entry
        for entry in manifest
        if (annuals and entry.get("kind") == "年报")
        or (announcements and entry.get("kind") == "公告")
    ]

    reports: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for entry in targets:
        name = entry["file"]
        is_annual = entry.get("kind") == "年报"
        try:
            report = _index_doc(
                name,
                entry=entry,
                store=store,
                embedder=embedder,
                # 公告统一用披露年份；年报沿用标题解析的 fiscal_year
                fiscal_year_override=(
                    None if is_annual else int(entry["date"][:4])
                ),
                skip_table_section=is_annual,
            )
            reports.append(report)
        except Exception as exc:  # noqa: BLE001 - 逐份记录失败，不静默跳过
            failures.append(
                {"pdf": name, "error": f"{exc.__class__.__name__}: {exc}"}
            )

    return {
        "mode": "corpus",
        "collection": store.collection,
        "vector_dim": settings.embedding_dimension,
        "target_count": len(targets),
        "succeeded": len(reports),
        "failed": len(failures),
        "collection_count": store.count(),
        "reports": reports,
        "failures": failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="索引公告与年报非表格章节（T19）")
    parser.add_argument(
        "--annuals-only", action="store_true", help="只索引年报非表格章节"
    )
    parser.add_argument(
        "--announcements-only", action="store_true", help="只索引公告"
    )
    args = parser.parse_args()

    annuals = not args.announcements_only
    announcements = not args.annuals_only
    report = build_corpus(annuals=annuals, announcements=announcements)

    out_dir = DATA_DIR / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "corpus_coverage_report.json"
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
