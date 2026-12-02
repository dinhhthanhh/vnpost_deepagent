"""Quản lý Kho tài liệu RAG (`/documents/upload`, `/documents/ingest-text`, `/documents`)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from app.api.auth import resolve_principal
from app.api.routes.chat import get_runtime
from app.api.runtime import FrameworkRuntime
from app.api.schemas.requests import TextIngestRequest
from app.core.agent_config import Principal
from app.core.exceptions import DocumentProcessingError

documents_router = APIRouter(prefix="/documents", tags=["RAG Document Management"])


@documents_router.get("")
def list_documents(runtime: Annotated[FrameworkRuntime, Depends(get_runtime)]) -> dict[str, Any]:
    """Liệt kê toàn bộ tài liệu (PDF, DOCX, TXT, MD) đã nạp vào kho Vector BGE-M3."""
    docs = runtime.knowledge_base.list_documents()
    return {"total": len(docs), "documents": docs}


@documents_router.post("/upload")
async def upload_document(
    file: Annotated[UploadFile, File(description="Tệp tài liệu PDF, DOCX, TXT hoặc MD cần nạp.")],
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Tải lên tệp tài liệu, chia đoạn, nhúng bằng BGE-M3 và lập chỉ mục phục vụ RAG."""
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


@documents_router.post("/ingest-text")
def ingest_text_document(
    req: TextIngestRequest,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Nạp nhanh văn bản nghiên cứu thuần JSON vào kho tri thức Vector."""
    try:
        record = runtime.knowledge_base.ingest_text(
            title=req.title,
            content=req.content,
            uploaded_by=principal.user_id,
        )
    except DocumentProcessingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "indexed", "document": record}


@documents_router.delete("/{doc_id}")
def delete_document(
    doc_id: str,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Xóa một tài liệu khỏi kho tri thức Vector (chỉ dành cho operator/manager)."""
    if not principal.can_approve_hitl:
        raise HTTPException(status_code=403, detail="Chỉ operator hoặc manager mới được xóa tài liệu.")
    deleted = runtime.knowledge_base.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tài liệu mã '{doc_id}'.")
    return {"status": "deleted", "doc_id": doc_id}
