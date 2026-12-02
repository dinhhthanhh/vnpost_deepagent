"""Shared Tool Layer: Calculator, Document RAG, Web Search & External APIs."""

from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub
from app.tools.calculator_tools import build_calculator_tools
from app.tools.document_tools import build_document_tools
from app.tools.registry import ToolEntry, ToolRegistry, require_principal
from app.tools.search_tools import build_search_and_api_tools


def build_default_tool_registry(
    services: ServiceHub,
    knowledge_base: KnowledgeBaseManager,
) -> ToolRegistry:
    """Khởi tạo ToolRegistry đầy đủ các công cụ dùng chung cho toàn hệ thống."""
    entries: tuple[ToolEntry, ...] = (
        *build_calculator_tools(services.calculator),
        *build_document_tools(knowledge_base),
        *build_search_and_api_tools(services),
    )
    return ToolRegistry(entries)


__all__ = [
    "ToolEntry",
    "ToolRegistry",
    "build_default_tool_registry",
    "require_principal",
]
