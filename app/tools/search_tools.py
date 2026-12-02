"""Công cụ tìm kiếm thông tin mở (`web_search`) và tra cứu thời tiết (`get_weather_forecast`)."""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field, StringConstraints

from app.core.agent_config import Principal
from app.services.hub import ServiceHub, format_tool_json
from app.tools.registry import ToolEntry, require_principal

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def build_search_and_api_tools(services: ServiceHub) -> tuple[ToolEntry, ...]:
    """Khởi tạo bộ công cụ tìm kiếm học thuật/web và gọi API thời tiết Open-Meteo."""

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
        """Tìm kiếm công trình học thuật và tài liệu tham khảo bên ngoài."""
        require_principal(runtime)
        hits = services.search.search(query, max_results=max_results)
        return format_tool_json({"query": query, "results": hits})

    @tool
    def get_weather_forecast(
        city: Annotated[
            NonEmptyStr,
            Field(description='Tên thành phố cần xem thời tiết, ví dụ "Hà Nội", "Đà Nẵng".'),
        ],
        runtime: ToolRuntime[Principal],
        days: Annotated[
            int,
            Field(ge=1, le=7, description="Số ngày dự báo từ hôm nay (từ 1 đến 7 ngày)."),
        ] = 3,
    ) -> str:
        """Tra cứu thời tiết hiện tại và dự báo nhiều ngày thực tế từ Open-Meteo."""
        require_principal(runtime)
        return format_tool_json(services.weather.forecast(city, days=days))

    return (
        ToolEntry(tool=web_search, required_scope="search:read"),
        ToolEntry(tool=get_weather_forecast, required_scope="weather:read"),
    )
