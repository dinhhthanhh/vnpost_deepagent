"""Quản lý Kho tri thức Vector (InMemoryVectorStore + BGE-M3 + Qwen3-Reranker-8B)."""

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.vectorstores import InMemoryVectorStore

from app.core.config import Settings, get_settings
from app.retrieval.embeddings import create_embeddings
from app.retrieval.loaders import load_raw_documents_from_bytes, split_documents_into_chunks
from app.retrieval.reranker import VNPostQwenReranker, create_reranker


class KnowledgeBaseManager:
    """Quản lý nạp tài liệu, tìm kiếm hai pha (Vector + Rerank) và xuất trích dẫn chuẩn xác."""

    def __init__(
        self,
        *,
        embeddings: Embeddings | None = None,
        reranker: VNPostQwenReranker | None = None,
        settings: Settings | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self._embeddings = embeddings or create_embeddings(cfg)
        self._reranker = reranker or create_reranker(cfg)
        self._vector_store = InMemoryVectorStore(embedding=self._embeddings)
        self._lock = threading.Lock()
        self._catalog: dict[str, dict[str, Any]] = {}
        self._chunks_by_doc: dict[str, list[Document]] = {}

    @property
    def document_count(self) -> int:
        """Tổng số tài liệu hiện có trong kho tri thức."""
        return len(self._catalog)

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
        """Tải tệp, tách đoạn, nhúng BGE-M3 và lưu vào kho Vector kèm danh mục siêu dữ liệu."""
        assigned_id = doc_id or f"DOC-{uuid4().hex[:8].upper()}"
        raw_docs = load_raw_documents_from_bytes(
            filename=filename,
            raw_bytes=raw_bytes,
            doc_id=assigned_id,
            extra_metadata={"uploaded_by": uploaded_by},
        )
        chunks = split_documents_into_chunks(
            raw_docs,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        chunk_ids = [f"{assigned_id}-C{idx:03d}" for idx in range(1, len(chunks) + 1)]
        with self._lock:
            self._vector_store.add_documents(chunks, ids=chunk_ids)
            record = {
                "doc_id": assigned_id,
                "filename": filename,
                "file_type": Path(filename).suffix.lower().lstrip(".") or "txt",
                "chunk_count": len(chunks),
                "uploaded_by": uploaded_by,
                "created_at": datetime.now(UTC).isoformat(),
            }
            self._catalog[assigned_id] = record
            self._chunks_by_doc[assigned_id] = chunks
        return record

    def ingest_text(
        self,
        *,
        title: str,
        content: str,
        uploaded_by: str = "system",
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """Nạp nhanh một văn bản thuần vào kho tri thức Vector."""
        safe_name = title if Path(title).suffix else f"{title}.md"
        return self.ingest_bytes(
            filename=safe_name,
            raw_bytes=content.encode("utf-8"),
            uploaded_by=uploaded_by,
            doc_id=doc_id,
        )

    def preload_directory(self, directory: Path) -> list[dict[str, Any]]:
        """Tự động nạp bộ tài liệu nghiên cứu mẫu từ thư mục khi khởi động nếu chưa có."""
        if not directory.is_dir():
            return []
        existing_names = {info["filename"] for info in self._catalog.values()}
        ingested: list[dict[str, Any]] = []
        for file_path in sorted(directory.iterdir()):
            if file_path.is_file() and file_path.name not in existing_names and not file_path.name.startswith("."):
                ingested.append(
                    self.ingest_bytes(
                        filename=file_path.name,
                        raw_bytes=file_path.read_bytes(),
                        uploaded_by="system_preload",
                    )
                )
        return ingested

    def list_documents(self) -> list[dict[str, Any]]:
        """Liệt kê toàn bộ danh mục tài liệu đã nạp."""
        with self._lock:
            return [dict(item) for item in self._catalog.values()]

    def get_document_chunks(self, identifier: str, *, max_chunks: int = 8) -> list[dict[str, Any]]:
        """Lấy các đoạn văn bản của một tài liệu theo `doc_id` hoặc tên tệp gần đúng."""
        needle = identifier.strip().casefold()
        with self._lock:
            matched_id: str | None = None
            for doc_id, meta in self._catalog.items():
                if doc_id.casefold() == needle or needle in str(meta["filename"]).casefold():
                    matched_id = doc_id
                    break
            if matched_id is None:
                return []
            chunks = self._chunks_by_doc.get(matched_id, [])[:max_chunks]
        return [
            {
                "doc_id": c.metadata.get("doc_id"),
                "source": c.metadata.get("source"),
                "page": c.metadata.get("page", 1),
                "chunk_index": c.metadata.get("chunk_index", 1),
                "citation": c.metadata.get("citation", ""),
                "content": c.page_content,
            }
            for c in chunks
        ]

    def delete_document(self, doc_id: str) -> bool:
        """Xóa một tài liệu và toàn bộ các đoạn vector tương ứng khỏi kho tri thức."""
        with self._lock:
            if doc_id not in self._catalog:
                return False
            chunks = self._chunks_by_doc.pop(doc_id, [])
            chunk_ids = [f"{doc_id}-C{idx:03d}" for idx in range(1, len(chunks) + 1)]
            if chunk_ids:
                self._vector_store.delete(ids=chunk_ids)
            self._catalog.pop(doc_id, None)
            return True

    def search(
        self,
        query: str,
        *,
        top_k: int = 4,
        fetch_k: int = 10,
        use_reranker: bool = True,
        source_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """Tìm kiếm hai pha: Dense Vector (BGE-M3) -> Cross-Encoder Rerank (Qwen3-Reranker-8B)."""
        if not query.strip() or not self._catalog:
            return []

        effective_fetch = max(top_k, fetch_k)

        def _filter_fn(doc: Document) -> bool:
            if not source_filter:
                return True
            needle = source_filter.strip().casefold()
            return (
                needle in str(doc.metadata.get("source", "")).casefold()
                or needle == str(doc.metadata.get("doc_id", "")).casefold()
            )

        pairs = self._vector_store.similarity_search_with_score(
            query,
            k=effective_fetch,
            filter=_filter_fn if source_filter else None,
        )
        if not pairs:
            return []

        candidates: list[Document] = []
        for doc, vec_score in pairs:
            candidates.append(
                Document(
                    page_content=doc.page_content,
                    metadata={**doc.metadata, "vector_score": round(float(vec_score), 4)},
                )
            )

        if use_reranker and self._reranker.enabled and len(candidates) > 1:
            self._reranker.top_n = top_k
            selected = list(self._reranker.compress_documents(candidates, query))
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
