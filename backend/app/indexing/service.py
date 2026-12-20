import hashlib
import math
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from qdrant_client import models as qm

from app.core.config import get_settings
from app.embedding.service import Embedder, EmbeddingError
from app.indexing.qdrant_store import QdrantStore


def _content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def report_point_id(business_id: str) -> str:
    """把父子块业务 id 映射为 Qdrant 合法 point id（稳定 uuid5）。

    Qdrant 只接受 UUID 或整数 id；业务 id 保留在 payload.chunk_id / parent_id。
    """
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"annual-report-rag/point/{business_id}")
    )


# ---------------------------------------------------------------------------
# T06 年报父子块索引
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportIndexResult:
    """一次年报索引的统计结果（chunk 数为实测值）。"""

    doc_id: str
    collection: str
    total: int
    embedded: int
    skipped: int
    vector_dim: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def report_chunk_payload(
    *,
    point_id: str,
    text: str,
    metadata: Any,
    section: str,
    page_start: int,
    page_end: int,
    parent_id: str,
    is_parent: bool,
    embedding_model: str,
    section_hint: str = "",
) -> dict[str, Any]:
    """年报父子块统一 payload；子块与父块存同一 collection，用 is_parent 区分。

    父块的 ``parent_id`` 指向自身，便于按 parent_id 取回父块；子块指向父块 id。
    """
    unit_line = f"单位：{metadata.unit}\n" if getattr(metadata, "unit", "") else ""
    return {
        "chunk_id": point_id,
        "doc_id": metadata.doc_id,
        "source_file": getattr(metadata, "source_file", ""),
        "company": metadata.company,
        "doc_type": metadata.doc_type,
        "fiscal_year": metadata.fiscal_year,
        "publish_date": metadata.publish_date.isoformat(),
        "unit": metadata.unit,
        "section": section,
        "section_hint": section_hint,
        "page_start": int(page_start),
        "page_end": int(page_end),
        "parent_id": parent_id,
        "is_parent": bool(is_parent),
        "raw_text": f"{unit_line}{text}",
        "content_sha256": _content_sha256(text),
        "embedding_model": embedding_model,
    }


def index_report_table(
    parent: Any,
    metadata: Any,
    store: QdrantStore,
    embedder: Embedder,
    batch_size: int | None = None,
) -> ReportIndexResult:
    """把 T05 的一个父块及其子块写入年报 collection（幂等，内容不变则跳过重算）。

    - 子块：检索单位，每个child_id为 point id，parent_id 指向父块，is_parent=False
    - 父块：供 small-to-big 回填，point id = parent.id，parent_id 指向自身，is_parent=True
    """
    batch = batch_size or get_settings().embedding_batch_size
    if store.embedding_model != embedder.model_name:
        raise EmbeddingError(
            f"Embedding 模型与 collection 不一致：collection 绑定 "
            f"{store.embedding_model}，当前模型 {embedder.model_name}"
        )

    # (point_id, text, payload) 待写入列表；point_id 为合法 uuid5，业务 id 存入 payload
    items: list[tuple[str, str, dict[str, Any]]] = []
    for child in parent.children:
        items.append(
            (
                report_point_id(child.child_id),
                child.text,
                report_chunk_payload(
                    point_id=child.child_id,
                    text=child.text,
                    metadata=metadata,
                    section=parent.section,
                    page_start=child.page_start,
                    page_end=child.page_end,
                    parent_id=parent.id,
                    is_parent=False,
                    embedding_model=embedder.model_name,
                    section_hint=child.section_hint,
                ),
            )
        )
    # 父块：用自身 id 作 parent_id，is_parent=True
    items.append(
        (
            report_point_id(parent.id),
            parent.text,
            report_chunk_payload(
                point_id=parent.id,
                text=parent.text,
                metadata=metadata,
                section=parent.section,
                page_start=parent.page_start,
                page_end=parent.page_end,
                parent_id=parent.id,
                is_parent=True,
                embedding_model=embedder.model_name,
            ),
        )
    )

    return _write_items(items, metadata.doc_id, store, embedder, batch)


def _write_items(
    items: list[tuple[str, str, dict[str, Any]]],
    doc_id: str,
    store: QdrantStore,
    embedder: Embedder,
    batch: int,
) -> ReportIndexResult:
    """把 (point_id, text, payload) 列表幂等写入 collection（父子块/节块共用）。"""
    ids = [point_id for point_id, _, _ in items]
    if len(set(ids)) != len(ids):
        raise EmbeddingError("年报切分结果包含重复 point_id，已停止写入")

    existing = store.retrieve_points(ids, with_vectors=True)
    pending: list[tuple[str, str, dict[str, Any]]] = []
    unchanged_points: list[qm.PointStruct] = []
    for point_id, text, payload in items:
        record = existing.get(point_id)
        vector = getattr(record, "vector", None) if record is not None else None
        same = (
            record is not None
            and vector is not None
            and (record.payload or {}).get("content_sha256") == payload["content_sha256"]
            and (record.payload or {}).get("embedding_model") == embedder.model_name
        )
        if same:
            # 批量收集后一次 upsert；逐条 wait=True 在数千点时是主要瓶颈
            unchanged_points.append(
                qm.PointStruct(id=point_id, vector=vector, payload=payload)
            )
        else:
            pending.append((point_id, text, payload))
    if unchanged_points:
        store.upsert(unchanged_points)

    embedded = 0
    for start in range(0, len(pending), batch):
        batch_items = pending[start : start + batch]
        vectors = embedder.encode([text for _, text, _ in batch_items])
        if len(vectors) != len(batch_items):
            raise EmbeddingError(
                f"向量数量不一致：输入 {len(batch_items)} 条，返回 {len(vectors)} 条"
            )
        points: list[qm.PointStruct] = []
        for (point_id, _, payload), vector in zip(batch_items, vectors):
            if len(vector) != store.dimension:
                raise EmbeddingError(
                    f"向量维度 {len(vector)} 与 collection 维度 {store.dimension} 不一致"
                )
            norm = math.sqrt(sum(float(value) ** 2 for value in vector))
            if not math.isfinite(norm) or not math.isclose(norm, 1.0, abs_tol=1e-3):
                raise EmbeddingError(f"年报向量归一化校验失败：范数 {norm:.6f}")
            points.append(
                qm.PointStruct(
                    id=point_id,
                    vector=[float(value) for value in vector],
                    payload=payload,
                )
            )
        store.upsert(points)
        embedded += len(points)

    return ReportIndexResult(
        doc_id=doc_id,
        collection=store.collection,
        total=len(items),
        embedded=embedded,
        skipped=len(items) - embedded,
        vector_dim=store.dimension,
    )


def index_sections(
    sections: list[Any],
    metadata: Any,
    store: QdrantStore,
    embedder: Embedder,
    batch_size: int | None = None,
) -> ReportIndexResult:
    """把公告/年报非表格章节的节块写入 collection（T19，幂等）。

    节块是纯文本检索单元，无父子关系：``is_parent=False``（可被 BM25/Dense 召回），
    ``parent_id`` 指向自身业务 id（命中后 small-to-big 回填取回自身完整 payload）。
    """
    batch = batch_size or get_settings().embedding_batch_size
    if store.embedding_model != embedder.model_name:
        raise EmbeddingError(
            f"Embedding 模型与 collection 不一致：collection 绑定 "
            f"{store.embedding_model}，当前模型 {embedder.model_name}"
        )

    items: list[tuple[str, str, dict[str, Any]]] = []
    for idx, section in enumerate(sections, start=1):
        text = section.text
        if not text.strip():
            continue
        business_id = f"{metadata.doc_id}-SEC-{idx:04d}"
        items.append(
            (
                report_point_id(business_id),
                text,
                report_chunk_payload(
                    point_id=business_id,
                    text=text,
                    metadata=metadata,
                    section=getattr(section, "section", "") or "正文",
                    page_start=section.page_start,
                    page_end=section.page_end,
                    parent_id=business_id,  # 指向自身：命中后回填取回完整 payload
                    is_parent=False,
                    embedding_model=embedder.model_name,
                    section_hint=getattr(section, "section", "") or "正文",
                ),
            )
        )
    return _write_items(items, metadata.doc_id, store, embedder, batch)


def filter_by_report(
    company: str | None = None,
    fiscal_year: int | None = None,
    doc_type: str | None = None,
) -> qm.Filter | None:
    """构建年报 payload 过滤条件（company / fiscal_year / doc_type 组合）。"""
    conditions: list[qm.FieldCondition] = []
    if company is not None:
        conditions.append(
            qm.FieldCondition(key="company", match=qm.MatchValue(value=company))
        )
    if fiscal_year is not None:
        conditions.append(
            qm.FieldCondition(key="fiscal_year", match=qm.MatchValue(value=fiscal_year))
        )
    if doc_type is not None:
        conditions.append(
            qm.FieldCondition(key="doc_type", match=qm.MatchValue(value=doc_type))
        )
    if not conditions:
        return None
    return qm.Filter(must=conditions)
