"""Thiết lập tác nhân trợ lý thời tiết cùng các lớp kiểm soát an toàn thực thi."""

from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    PIIMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
    ToolErrorMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from vnpost_agent_lab.core.prompts import WEATHER_SYSTEM_PROMPT
from vnpost_agent_lab.integrations.weather.open_meteo_client import OpenMeteoError
from vnpost_agent_lab.tools.weather_tools import weather_tools


def _handle_tool_error(exc: Exception, request: ToolCallRequest) -> str | None:
    """Chuyển đổi ngoại lệ nghiệp vụ từ công cụ thành thông báo rõ nghĩa để mô hình phản hồi."""
    if isinstance(exc, (OpenMeteoError, ValueError)):
        return f"Lỗi khi gọi {request.tool_call['name']}: {exc}"
    return None


def build_weather_agent(
    model: BaseChatModel,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    store: BaseStore | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Khởi tạo trợ lý thời tiết tích hợp bộ nhớ hai tầng, bảo vệ dữ liệu và phê duyệt."""
    return create_agent(
        model=model,
        tools=weather_tools,
        system_prompt=WEATHER_SYSTEM_PROMPT,
        checkpointer=checkpointer or InMemorySaver(),
        store=store or InMemoryStore(),
        middleware=[
            PIIMiddleware("email"),
            ToolCallLimitMiddleware(run_limit=4, exit_behavior="end"),
            ToolErrorMiddleware(_handle_tool_error),
            SummarizationMiddleware(model=model, trigger=("messages", 16), keep=("messages", 6)),
            HumanInTheLoopMiddleware(interrupt_on={"save_default_city": True}),
        ],
        name="vnpost_weather_agent",
    )
