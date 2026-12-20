import re
from typing import Iterable

from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from app.core.config import get_settings

PAYLOAD_INDEXES: dict[str, qm.PayloadSchemaType] = {
    "company": qm.PayloadSchemaType.KEYWORD,
    "fiscal_year": qm.PayloadSchemaType.INTEGER,
    "doc_type": qm.PayloadSchemaType.KEYWORD,
    "parent_id": qm.PayloadSchemaType.KEYWORD,
    "page_start": qm.PayloadSchemaType.INTEGER,
    "is_parent": qm.PayloadSchemaType.BOOL,
}


class VectorStoreError(RuntimeError):
    """Qdrant 连接、集合配置或写入失败。"""


def model_slug(model_name: str) -> str:
    """把 BAAI/bge-m3 转成 bge_m3，用于 collection 命名。"""
    return re.sub(
        r"[^a-z0-9]+", "_", model_name.rsplit("/", 1)[-1].lower()
    ).strip("_")


def collection_name_for_model(
    model_name: str, prefix: str = "report_chunks"
) -> str:
    return f"{prefix}_{model_slug(model_name)}"


class QdrantStore:
    def __init__(
        self,
        *,
        url: str | None = None,
        collection: str | None = None,
        dimension: int | None = None,
        timeout: float | None = None,
        client: QdrantClient | None = None,
        create_indexes: bool = True,
        embedding_model: str | None = None,
    ) -> None:
        settings = get_settings()
        self.url = url or settings.qdrant_url
        self.collection = collection or settings.report_collection
        self.dimension = dimension or settings.embedding_dimension
        self.timeout = timeout or settings.qdrant_timeout_seconds
        self.create_indexes = create_indexes
        self.embedding_model = embedding_model or settings.embedding_model_name
        self.model_slug = model_slug(self.embedding_model)
        self._client = client

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            try:
                self._client = QdrantClient(url=self.url, timeout=self.timeout)
            except Exception as exc:
                raise VectorStoreError(
                    f"Qdrant 客户端初始化失败：{exc.__class__.__name__}: {exc}"
                ) from exc
        return self._client

    def ensure_collection(self, recreate: bool = False) -> None:
        # 模型变更必须换新 collection，避免混用不同向量空间。
        if not self.model_slug or self.model_slug not in self.collection:
            raise VectorStoreError(
                f"Collection {self.collection} 未包含 Embedding 模型标识 "
                f"{self.model_slug or '<空>'}；模型变更时必须使用新 collection，"
                f"例如 {collection_name_for_model(self.embedding_model)}"
            )
        try:
            exists = self.client.collection_exists(self.collection)
            if exists and recreate:
                self.client.delete_collection(self.collection)
                exists = False
            if not exists:
                self.client.create_collection(
                    collection_name=self.collection,
                    vectors_config=qm.VectorParams(
                        size=self.dimension, distance=qm.Distance.COSINE
                    ),
                )
            info = self.client.get_collection(self.collection)
            vectors = info.config.params.vectors
            size = getattr(vectors, "size", None)
            if size != self.dimension:
                raise VectorStoreError(
                    f"集合 {self.collection} 的向量维度为 {size}，"
                    f"与配置的 {self.dimension} 不一致；请使用新 collection 或先重建"
                )
            if self.create_indexes:
                existing_indexes = set((info.payload_schema or {}).keys())
                for field, schema in PAYLOAD_INDEXES.items():
                    if field in existing_indexes:
                        continue
                    try:
                        self.client.create_payload_index(
                            collection_name=self.collection,
                            field_name=field,
                            field_schema=schema,
                        )
                    except Exception as exc:
                        raise VectorStoreError(
                            f"创建 payload 索引 {field} 失败："
                            f"{exc.__class__.__name__}: {exc}"
                        ) from exc
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(
                f"Qdrant 集合初始化失败（{self.url} / {self.collection}）："
                f"{exc.__class__.__name__}: {exc}"
            ) from exc

    def retrieve_points(self, ids: list[str], with_vectors: bool = True):
        if not ids:
            return {}
        try:
            points = self.client.retrieve(
                collection_name=self.collection,
                ids=ids,
                with_payload=True,
                with_vectors=with_vectors,
            )
        except Exception as exc:
            raise VectorStoreError(
                f"读取已有向量失败：{exc.__class__.__name__}: {exc}"
            ) from exc
        return {str(point.id): point for point in points}

    def search(
        self,
        query_vector: list[float],
        limit: int,
        query_filter: qm.Filter | None = None,
    ):
        try:
            return self.client.search(
                collection_name=self.collection,
                query_vector=query_vector,
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
        except Exception as exc:
            raise VectorStoreError(
                f"Qdrant 向量检索失败：{exc.__class__.__name__}: {exc}"
            ) from exc

    def upsert(self, points: Iterable[qm.PointStruct], batch_size: int = 64) -> None:
        batch: list[qm.PointStruct] = []
        try:
            for point in points:
                batch.append(point)
                if len(batch) >= batch_size:
                    self.client.upsert(
                        collection_name=self.collection, points=batch, wait=True
                    )
                    batch = []
            if batch:
                self.client.upsert(
                    collection_name=self.collection, points=batch, wait=True
                )
        except Exception as exc:
            raise VectorStoreError(
                f"向量写入失败：{exc.__class__.__name__}: {exc}"
            ) from exc

    def get_point(self, point_id: str, with_vectors: bool = False):
        try:
            points = self.client.retrieve(
                collection_name=self.collection,
                ids=[point_id],
                with_payload=True,
                with_vectors=with_vectors,
            )
        except Exception as exc:
            raise VectorStoreError(
                f"读取向量点失败：{exc.__class__.__name__}: {exc}"
            ) from exc
        return points[0] if points else None

    def count(self) -> int:
        try:
            return int(
                self.client.count(
                    collection_name=self.collection, exact=True
                ).count
            )
        except Exception as exc:
            raise VectorStoreError(
                f"统计向量数量失败：{exc.__class__.__name__}: {exc}"
            ) from exc

    def all_ids(self, batch_size: int = 512) -> set[str]:
        """分页读取集合中的全部 point ID，用于清理过期向量。"""
        ids: set[str] = set()
        offset = None
        try:
            while True:
                points, offset = self.client.scroll(
                    collection_name=self.collection,
                    limit=batch_size,
                    offset=offset,
                    with_payload=False,
                    with_vectors=False,
                )
                ids.update(str(point.id) for point in points)
                if offset is None:
                    break
        except Exception as exc:
            raise VectorStoreError(
                f"读取集合 ID 失败：{exc.__class__.__name__}: {exc}"
            ) from exc
        return ids

    def delete_points(self, ids: Iterable[str], batch_size: int = 128) -> int:
        """按 ID 批量删除过期向量，返回实际提交删除的 ID 数。"""
        id_list = list(ids)
        try:
            for start in range(0, len(id_list), batch_size):
                batch = id_list[start : start + batch_size]
                self.client.delete(
                    collection_name=self.collection,
                    points_selector=qm.PointIdsList(points=batch),
                    wait=True,
                )
        except Exception as exc:
            raise VectorStoreError(
                f"删除过期向量失败：{exc.__class__.__name__}: {exc}"
            ) from exc
        return len(id_list)
