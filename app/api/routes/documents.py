"""Quản lý Kho tài liệu RAG trên Qdrant (`/documents`, `/documents/upload`, `/documents/{doc_id}`)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from app.api.auth import resolve_principal
from app.api.routes.chat import get_runtime
from app.api.runtime import FrameworkRuntime
from app.core.agent_config import Principal
from app.core.exceptions import DocumentProcessingError

documents_router = APIRouter(prefix="/documents", tags=["RAG Document Management"])


@documents_router.get("")
def list_documents(runtime: Annotated[FrameworkRuntime, Depends(get_runtime)]) -> dict[str, Any]:
    """Liệt kê toàn bộ tài liệu (PDF, DOCX, TXT, MD) đã nạp vào kho Vector Qdrant."""
    docs = runtime.knowledge_base.list_documents()
    return {"total": len(docs), "documents": docs}


@documents_router.post("/upload")
async def upload_document(
    file: Annotated[UploadFile, File(description="Tệp tài liệu PDF, DOCX, TXT hoặc MD cần nạp.")],
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Tải lên tệp tài liệu, làm sạch, chia đoạn, nhúng BGE-M3 và lưu vào Qdrant."""
    filename = file.filename or "uploaded_document.txt"
    raw_bytes = await file.read()
    try:
        record = runtime.knowledge_base.ingest_bytes(
            filename=filename,
            raw_bytes=raw_bytes,
            uploaded_by=principal.user_id,
        )
    except DocumentProcessingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "indexed", "document": record}


@documents_router.delete("/{doc_id}")
def delete_document(
    doc_id: str,
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Xóa một tài liệu và toàn bộ vector liên quan khỏi Qdrant."""
    deleted = runtime.knowledge_base.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tài liệu mã '{doc_id}'.")
    return {"status": "deleted", "doc_id": doc_id}
