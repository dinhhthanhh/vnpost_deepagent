"""Quản lý Kho tri thức Vector bền vững trên Qdrant (`QdrantVectorStore` + BGE-M3 + Qwen3-Reranker)."""

import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient, models

from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError
from app.retrieval.embeddings import create_embeddings
from app.retrieval.loaders import load_raw_documents_from_bytes, split_documents_into_chunks
from app.retrieval.reranker import VNPostQwenReranker, create_reranker


class KnowledgeBaseManager:
    """Quản lý nạp tài liệu, lưu trữ bền vững trên Qdrant và tìm kiếm hai pha (Vector + Rerank)."""

    def __init__(
        self,
        *,
        embeddings: Embeddings | None = None,
        reranker: VNPostQwenReranker | None = None,
        settings: Settings | None = None,
        client: QdrantClient | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self._embeddings = embeddings or create_embeddings(cfg)
        self._reranker = reranker or create_reranker(cfg)
        self._collection_name = cfg.qdrant_collection_name
        self._lock = threading.Lock()

        if client is not None:
            self._client = client
        else:
            qdrant_url = cfg.qdrant_url.strip()
            if not qdrant_url:
                raise ConfigurationError(
                    "Thiếu QDRANT_URL. Hệ thống production yêu cầu kết nối Qdrant."
                )
            api_key = cfg.qdrant_api_key.get_secret_value().strip() or None
            self._client = QdrantClient(url=qdrant_url, api_key=api_key)

        self._ensure_collection()
        self._vector_store = QdrantVectorStore(
            client=self._client,
            collection_name=self._collection_name,
            embedding=self._embeddings,
        )

    def _ensure_collection(self) -> None:
        if self._client.collection_exists(self._collection_name):
            return
        dim = len(self._embeddings.embed_query("dimension_probe"))
        self._client.create_collection(
            collection_name=self._collection_name,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
        )

    def _scroll_points(self, *, scroll_filter: models.Filter | None = None) -> list[Any]:
        """Đọc tuần tự toàn bộ điểm vector (có thể kèm bộ lọc Qdrant), không tải mảng vector nặng."""
        points: list[Any] = []
        next_offset: Any = None
        while True:
            batch, next_offset = self._client.scroll(
                collection_name=self._collection_name,
                scroll_filter=scroll_filter,
                limit=256,
                offset=next_offset,
                with_payload=True,
                with_vectors=False,
            )
            points.extend(batch)
            if next_offset is None:
                break
        return points

    @property
    def document_count(self) -> int:
        """Tổng số tài liệu phân biệt hiện có trong Qdrant."""
        return len(self.list_documents())

    def ingest_bytes(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        uploaded_by: str = "system",
        doc_id: str | None = None,
        chunk_size: int = 900,
        chunk_overlap: int = 150,
    ) -> dict[str, Any]:
        """Đọc tệp, chia đoạn, nhúng BGE-M3 và lưu bền vững vào Qdrant."""
        assigned_id = doc_id or f"DOC-{uuid4().hex[:8].upper()}"
        created_at = datetime.now(UTC).isoformat()
        raw_docs = load_raw_documents_from_bytes(
            filename=filename,
            raw_bytes=raw_bytes,
            doc_id=assigned_id,
            extra_metadata={"uploaded_by": uploaded_by, "created_at": created_at},
        )
        chunks = split_documents_into_chunks(
            raw_docs,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        # Dùng UUIDv5 tất định theo (doc_id, thứ tự đoạn) để nạp lại cùng doc_id sẽ ghi đè thay vì nhân bản
        point_ids = [
            str(uuid5(NAMESPACE_DNS, f"{assigned_id}:{idx}"))
            for idx in range(1, len(chunks) + 1)
        ]
        with self._lock:
            self._vector_store.add_documents(chunks, ids=point_ids)

        return {
            "doc_id": assigned_id,
            "filename": filename,
            "file_type": Path(filename).suffix.lower().lstrip(".") or "txt",
            "chunk_count": len(chunks),
            "uploaded_by": uploaded_by,
            "created_at": created_at,
        }

    def preload_directory(self, directory: Path) -> list[dict[str, Any]]:
        """Nạp bộ tài liệu mẫu từ thư mục khi khởi động nếu tên tệp chưa có trong Qdrant."""
        if not directory.is_dir():
            return []
        existing_names = {info["filename"] for info in self.list_documents()}
        ingested: list[dict[str, Any]] = []
        for file_path in sorted(directory.iterdir()):
            if (
                file_path.is_file()
                and file_path.name not in existing_names
                and not file_path.name.startswith(".")
            ):
                ingested.append(
                    self.ingest_bytes(
                        filename=file_path.name,
                        raw_bytes=file_path.read_bytes(),
                        uploaded_by="system_preload",
                    )
                )
        return ingested

    def list_documents(self) -> list[dict[str, Any]]:
        """Tổng hợp danh sách tài liệu đang lưu trên Qdrant (nhóm theo `doc_id`)."""
        catalog: dict[str, dict[str, Any]] = {}
        with self._lock:
            points = self._scroll_points()

        for pt in points:
            payload = pt.payload or {}
            meta = payload.get("metadata") or {}
            doc_id = str(meta.get("doc_id") or "")
            if not doc_id:
                continue
            if doc_id not in catalog:
                catalog[doc_id] = {
                    "doc_id": doc_id,
                    "filename": str(meta.get("source") or ""),
                    "file_type": str(meta.get("file_type") or "txt"),
                    "chunk_count": 0,
                    "uploaded_by": str(meta.get("uploaded_by") or "system"),
                    "created_at": str(meta.get("created_at") or ""),
                }
            catalog[doc_id]["chunk_count"] += 1

        return sorted(catalog.values(), key=lambda item: item["created_at"])

    def get_document_chunks(self, identifier: str, *, max_chunks: int = 8) -> list[dict[str, Any]]:
        """Đọc các đoạn văn bản tuần tự của một tài liệu từ Qdrant theo `doc_id` hoặc tên tệp."""
        raw_id = identifier.strip()
        needle = raw_id.casefold()
        if not needle:
            return []

        # Ưu tiên lọc trực tiếp trên Qdrant theo doc_id chính xác; chỉ quét toàn bộ nếu người dùng truyền tên tệp
        exact_filter = models.Filter(
            must=[
                models.FieldCondition(
                    key="metadata.doc_id",
                    match=models.MatchValue(value=raw_id),
                )
            ]
        )
        with self._lock:
            points = self._scroll_points(scroll_filter=exact_filter)
            if not points:
                points = self._scroll_points()

        matched: list[tuple[int, dict[str, Any]]] = []
        for pt in points:
            payload = pt.payload or {}
            meta = payload.get("metadata") or {}
            doc_id = str(meta.get("doc_id") or "")
            source = str(meta.get("source") or "")
            if doc_id.casefold() == needle or needle in source.casefold():
                chunk_idx = int(meta.get("chunk_index") or 1)
                matched.append(
                    (
                        chunk_idx,
                        {
                            "doc_id": doc_id,
                            "source": source,
                            "page": int(meta.get("page") or 1),
                            "chunk_index": chunk_idx,
                            "citation": str(meta.get("citation") or ""),
                            "content": str(payload.get("page_content") or ""),
                        },
                    )
                )

        matched.sort(key=lambda pair: pair[0])
        return [item for _, item in matched[:max_chunks]]

    def delete_document(self, doc_id: str) -> bool:
        """Xóa toàn bộ điểm vector thuộc `doc_id` khỏi Qdrant; trả về False nếu không tồn tại."""
        doc_filter = models.Filter(
            must=[
                models.FieldCondition(
                    key="metadata.doc_id",
                    match=models.MatchValue(value=doc_id),
                )
            ]
        )
        with self._lock:
            # Dùng count() có bộ lọc thay vì quét toàn bộ collection để kiểm tra tồn tại
            if self._client.count(
                collection_name=self._collection_name,
                count_filter=doc_filter,
                exact=True,
            ).count == 0:
                return False
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=models.FilterSelector(filter=doc_filter),
            )
        return True

    def search(
        self,
        query: str,
        *,
        top_k: int = 4,
        fetch_k: int = 10,
        use_reranker: bool = True,
        file_ids: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Tìm kiếm hai pha: lọc nhanh bằng vector trên Qdrant (BGE-M3) rồi xếp hạng lại bằng Qwen3-Reranker."""
        if not query.strip():
            return []
        # Kiểm tra nhanh kho rỗng bằng count() O(1) thay vì quét toàn bộ collection
        if self._client.count(collection_name=self._collection_name, exact=False).count == 0:
            return []

        effective_fetch = max(top_k, fetch_k)
        qdrant_filter: models.Filter | None = None
        cleaned_ids = [item.strip() for item in (file_ids or ()) if item and item.strip()]
        if cleaned_ids:
            # Hỗ trợ lọc theo một hoặc nhiều `doc_id` hoặc tên tệp tài liệu trên Qdrant
            conditions: list[models.Condition] = []
            for needle in cleaned_ids:
                conditions.append(
                    models.FieldCondition(
                        key="metadata.doc_id",
                        match=models.MatchValue(value=needle),
                    )
                )
                conditions.append(
                    models.FieldCondition(
                        key="metadata.source",
                        match=models.MatchText(text=needle),
                    )
                )
            qdrant_filter = models.Filter(should=conditions)

        pairs = self._vector_store.similarity_search_with_score(
            query,
            k=effective_fetch,
            filter=qdrant_filter,
        )
        if not pairs:
            return []

        candidates = [
            Document(
                page_content=doc.page_content,
                metadata={**doc.metadata, "vector_score": round(float(vec_score), 4)},
            )
            for doc, vec_score in pairs
        ]

        if use_reranker and self._reranker.enabled and len(candidates) > 1:
            # Tạo bản sao nhẹ với top_k riêng để không ghi đè trạng thái của reranker dùng chung giữa các request
            reranker = (
                self._reranker
                if self._reranker.top_n == top_k
                else self._reranker.model_copy(update={"top_n": top_k})
            )
            selected = list(reranker.compress_documents(candidates, query))
        else:
            selected = candidates[:top_k]

        return [
            {
                "doc_id": item.metadata.get("doc_id", ""),
                "source": item.metadata.get("source", ""),
                "page": item.metadata.get("page", 1),
                "chunk_index": item.metadata.get("chunk_index", 1),
                "citation": item.metadata.get("citation", ""),
                "vector_score": item.metadata.get("vector_score", 0.0),
                "rerank_score": item.metadata.get("rerank_score"),
                "content": item.page_content,
            }
            for item in selected
        ]
