"""Công cụ tìm kiếm công trình học thuật qua OpenAlex API (`web_search`)."""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from app.core.agent_config import Principal
from app.services.hub import ServiceHub, format_tool_json
from app.tools.registry import NonEmptyStr, ToolEntry, require_principal


def build_search_and_api_tools(services: ServiceHub) -> tuple[ToolEntry, ...]:
    """Khởi tạo công cụ tìm kiếm học thuật bên ngoài (`web_search`)."""

    @tool
    def web_search(
        query: Annotated[
            NonEmptyStr,
            Field(description="Chủ đề hoặc từ khóa nghiên cứu cần tìm kiếm bổ sung."),
        ],
        runtime: ToolRuntime[Principal],
        max_results: Annotated[
            int,
            Field(ge=1, le=8, description="Số lượng kết quả tối đa cần lấy."),
        ] = 4,
    ) -> str:
        """Tìm kiếm công trình học thuật và tài liệu tham khảo bên ngoài qua OpenAlex."""
        require_principal(runtime)
        hits = services.search.search(query, max_results=max_results)
        return format_tool_json({"query": query, "results": hits})

    return (ToolEntry(tool=web_search, required_scope="search:read"),)
