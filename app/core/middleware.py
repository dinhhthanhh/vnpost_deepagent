"""Tầng Middleware dùng chung theo chuẩn LangChain 1.5: Guardrails, PII, Limits, Retry & Summary."""

import re
from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    PIIMiddleware,
    SummarizationMiddleware,
    TodoListMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
    ToolErrorMiddleware,
    ToolRetryMiddleware,
)
from langchain_core.language_models import BaseChatModel

from app.core.exceptions import (
    AgentFrameworkError,
    ExternalServiceError,
    ToolScopeError,
)

VN_PHONE_PATTERN = r"(?<!\d)(?:\+84|0)(?:3|5|7|8|9)\d{8}(?!\d)"
VN_CCCD_PATTERN = r"(?<!\d)0\d{11}(?!\d)"

_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(VN_CCCD_PATTERN), "[REDACTED_VN_CCCD]"),
    (re.compile(VN_PHONE_PATTERN), "[REDACTED_VN_PHONE]"),
)


def redact_sensitive_text(text: str) -> str:
    """Che số điện thoại di động và số CCCD Việt Nam trước khi định tuyến hoặc lưu nháp."""
    cleaned = text
    for pattern, replacement in _REDACTION_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def handle_agent_tool_error(exc: Exception, request: ToolCallRequest) -> str | None:
    """Chuyển đổi lỗi nghiệp vụ/tham số thành thông báo có cấu trúc để LLM tự điều chỉnh."""
    if isinstance(exc, (AgentFrameworkError, ExternalServiceError, ToolScopeError, PermissionError, ValueError)):
        return f"Lỗi khi thực thi công cụ '{request.tool_call['name']}': {exc}"
    return None


def _is_transient_tool_error(exc: Exception) -> bool:
    return isinstance(exc, (ConnectionError, TimeoutError))


def build_agent_middlewares(
    *,
    max_tool_calls: int = 6,
    max_model_calls: int = 12,
    enable_pii_guard: bool = True,
    enable_tool_retry: bool = True,
    enable_planning_todos: bool = False,
    enable_summarization: bool = False,
    summarization_model: BaseChatModel | None = None,
    max_tokens_before_summary: int = 4000,
) -> list[AgentMiddleware[Any, Any]]:
    """Lắp ráp danh sách Middleware chuẩn LangChain 1.5 / Deep Agents 0.7 theo cấu hình Agent."""
    stack: list[AgentMiddleware[Any, Any]] = []

    if enable_pii_guard:
        stack.append(PIIMiddleware("vn_cccd", detector=VN_CCCD_PATTERN))
        stack.append(PIIMiddleware("vn_phone", detector=VN_PHONE_PATTERN))

    if enable_summarization and summarization_model is not None:
        stack.append(
            SummarizationMiddleware(
                model=summarization_model,
                trigger=("tokens", max_tokens_before_summary),
                keep=("messages", 6),
            )
        )

    if enable_planning_todos:
        # Từ Deep Agents v0.7, task planning (`write_todos`) là opt-in qua TodoListMiddleware
        stack.append(TodoListMiddleware())

    if max_model_calls > 0:
        stack.append(ModelCallLimitMiddleware(run_limit=max_model_calls, exit_behavior="end"))

    if max_tool_calls > 0:
        stack.append(ToolCallLimitMiddleware(run_limit=max_tool_calls, exit_behavior="end"))

    if enable_tool_retry:
        stack.append(
            ToolRetryMiddleware(
                max_retries=2,
                retry_on=_is_transient_tool_error,
                initial_delay=0.2,
                backoff_factor=2.0,
            )
        )

    stack.append(ToolErrorMiddleware(handle_agent_tool_error))
    return stack
