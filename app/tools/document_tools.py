"""Công cụ truy xuất tài liệu RAG hai pha (BGE-M3 + Qwen3-Reranker-8B) kèm trích dẫn nguồn."""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field, StringConstraints

from app.core.agent_config import Principal
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import format_tool_json
from app.tools.registry import ToolEntry, require_principal

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def build_document_tools(knowledge_base: KnowledgeBaseManager) -> tuple[ToolEntry, ...]:
    """Khởi tạo bộ công cụ tra cứu, liệt kê và đọc chi tiết tài liệu nghiên cứu."""

    @tool
    def document_search(
        query: Annotated[
            NonEmptyStr,
            Field(description="Câu truy vấn ngữ nghĩa cần tìm trong kho tài liệu nghiên cứu."),
        ],
        runtime: ToolRuntime[Principal],
        top_k: Annotated[
            int,
            Field(ge=1, le=10, description="Số đoạn trích liên quan nhất cần lấy (mặc định 4)."),
        ] = 4,
        source_filter: Annotated[
            str | None,
            Field(description="Lọc theo tên tệp hoặc mã `doc_id` cụ thể (tùy chọn)."),
        ] = None,
    ) -> str:
        """Tìm kiếm ngữ nghĩa trên các tài liệu đã tải lên (Vector BGE-M3 + Qwen3-Reranker)."""
        require_principal(runtime)
        hits = knowledge_base.search(query, top_k=top_k, source_filter=source_filter)
        return format_tool_json({"query": query, "count": len(hits), "results": hits})

    @tool
    def list_documents(runtime: ToolRuntime[Principal]) -> str:
        """Liệt kê danh mục toàn bộ các tài liệu hiện có trong kho tri thức."""
        require_principal(runtime)
        docs = knowledge_base.list_documents()
        return format_tool_json({"total_documents": len(docs), "documents": docs})

    @tool
    def read_document_chunks(
        identifier: Annotated[
            NonEmptyStr,
            Field(description="Tên tệp hoặc mã `doc_id` của tài liệu cần đọc chi tiết."),
        ],
        runtime: ToolRuntime[Principal],
        max_chunks: Annotated[
            int,
            Field(ge=1, le=15, description="Số đoạn tối đa cần đọc từ tài liệu."),
        ] = 6,
    ) -> str:
        """Đọc trực tiếp các đoạn văn bản tuần tự của một tài liệu cụ thể kèm nhãn trích dẫn."""
        require_principal(runtime)
        chunks = knowledge_base.get_document_chunks(identifier, max_chunks=max_chunks)
        return format_tool_json(
            {"identifier": identifier, "chunk_count": len(chunks), "chunks": chunks}
        )

    return (
        ToolEntry(tool=document_search, required_scope="documents:read"),
        ToolEntry(tool=list_documents, required_scope="documents:read"),
        ToolEntry(tool=read_document_chunks, required_scope="documents:read"),
    )
