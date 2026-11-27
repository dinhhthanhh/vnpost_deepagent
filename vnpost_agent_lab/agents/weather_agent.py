"""Cấu hình và khởi tạo Weather Agent cùng bộ middleware kiểm soát thực thi."""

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
from langchain.messages import AIMessage
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from vnpost_agent_lab.core.prompts import WEATHER_SYSTEM_PROMPT
from vnpost_agent_lab.core.schemas import UserContext, WeatherReport
from vnpost_agent_lab.integrations.weather.open_meteo_client import OpenMeteoError
from vnpost_agent_lab.tools.weather_tools import get_weather_forecast, weather_tools


def _handle_tool_error(exc: Exception, request: ToolCallRequest) -> str | None:
    """Chuyển lỗi từ dịch vụ thời tiết thành thông báo để model xử lý an toàn."""
    if isinstance(exc, (OpenMeteoError, ValueError)):
        return f"Lỗi khi gọi {request.tool_call['name']}: {exc}"
    return None


def build_weather_agent(
    model: BaseChatModel,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    store: BaseStore | None = None,
):
    """Khởi tạo Weather Agent đầy đủ bộ nhớ ngắn hạn, dài hạn, guardrail và HITL."""
    return create_agent(
        model=model,
        tools=weather_tools,
        system_prompt=WEATHER_SYSTEM_PROMPT,
        context_schema=UserContext,
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(),
        store=store if store is not None else InMemoryStore(),
        middleware=[
            PIIMiddleware("email", strategy="redact", apply_to_input=True),
            ToolCallLimitMiddleware(run_limit=4, exit_behavior="end"),
            ToolErrorMiddleware(_handle_tool_error),
            SummarizationMiddleware(model=model, trigger=("messages", 16), keep=("messages", 6)),
            HumanInTheLoopMiddleware(interrupt_on={"save_default_city": True}),
        ],
    )


def build_structured_weather_agent(model: BaseChatModel):
    """Khởi tạo Agent tra cứu thời tiết thực tế và xuất kết quả theo schema `WeatherReport`."""
    return create_agent(
        model=model,
        tools=[get_weather_forecast],
        system_prompt=WEATHER_SYSTEM_PROMPT,
        context_schema=UserContext,
        response_format=WeatherReport,
        middleware=[ToolErrorMiddleware(_handle_tool_error)],
    )


def extract_middleware_notices(update: dict[str, Any]) -> list[str]:
    """Trích xuất thông báo trạng thái từ các node middleware trong luồng `updates`."""
    notices: list[str] = []
    for node_name, node_data in update.items():
        if not node_data:
            continue
        if node_name.startswith("PIIMiddleware"):
            notices.append("[Middleware: PII] Đã che thông tin email nhạy cảm.")
        elif node_name.startswith("SummarizationMiddleware"):
            notices.append("[Middleware: Summarization] Đã tóm tắt lịch sử hội thoại cũ.")
        elif node_name.startswith("ToolCallLimitMiddleware") and isinstance(node_data, dict):
            for msg in node_data.get("messages", []):
                if isinstance(msg, AIMessage) and msg.content:
                    notices.append(f"[Middleware: ToolCallLimit] {msg.content}")
    return notices
