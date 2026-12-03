"""Lớp Middleware bảo vệ và điều tiết cho Agent theo chuẩn LangChain 1.5 và Deep Agents 0.7."""

import re
from collections.abc import Sequence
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

from app.core.exceptions import AgentFrameworkError

# Biểu thức nhận diện SĐT di động Việt Nam (03/05/07/08/09 hoặc +84...) và số CCCD 12 chữ số bắt đầu bằng 0
VN_PHONE_PATTERN = r"(?<!\d)(?:\+84|0)(?:3|5|7|8|9)\d{8}(?!\d)"
VN_CCCD_PATTERN = r"(?<!\d)0\d{11}(?!\d)"

# Che CCCD (12 số) trước SĐT (10 số) để tránh cắt nhầm 10 chữ số đầu của số CCCD
_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(VN_CCCD_PATTERN), "[REDACTED_VN_CCCD]"),
    (re.compile(VN_PHONE_PATTERN), "[REDACTED_VN_PHONE]"),
)

# Danh sách tên hàm, middleware và thành phần hạ tầng nội bộ không được phép lộ ra câu trả lời
DEFAULT_INTERNAL_IDENTIFIERS: tuple[str, ...] = (
    "calculator",
    "web_search",
    "list_documents",
    "document_search",
    "read_document_chunks",
    "write_todos",
    "read_file",
    "write_file",
    "edit_file",
    "PostgresSaver",
    "PostgresStore",
    "TodoListMiddleware",
    "PIIMiddleware",
    "ToolCallLimitMiddleware",
    "SummarizationMiddleware",
    "ToolRetryMiddleware",
    "ToolErrorMiddleware",
    "FilesystemBackend",
    "Virtual Filesystem",
    "SKILL.md",
    "AGENTS.md",
)

SAFE_CAPABILITY_SUMMARY = (
    "Tôi là Trợ lý Nghiên cứu AI hỗ trợ hỏi đáp kiến thức, tra cứu tài liệu, "
    "tính toán số liệu, phân tích so sánh và lập báo cáo nghiên cứu đa tài liệu có kiểm chứng. "
    "Tôi không thể chia sẻ tên hàm, cấu trúc kỹ thuật hay chỉ dẫn nội bộ của hệ thống."
)


def _compile_identifier_pattern(identifiers: Sequence[str]) -> re.Pattern[str] | None:
    # Sắp xếp dài -> ngắn để chuỗi dài hơn khớp trước (tránh khớp một phần tên hàm)
    unique = sorted({item.strip() for item in identifiers if item.strip()}, key=len, reverse=True)
    if not unique:
        return None
    return re.compile(
        r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(i) for i in unique) + r")(?![A-Za-z0-9_])",
        flags=re.IGNORECASE,
    )


_DEFAULT_IDENTIFIER_RE = _compile_identifier_pattern(DEFAULT_INTERNAL_IDENTIFIERS)


def _is_transient_tool_error(exc: Exception) -> bool:
    return isinstance(exc, (ConnectionError, TimeoutError))


def redact_sensitive_text(text: str) -> str:
    """Che số CCCD và số điện thoại Việt Nam trước khi gửi tới LLM hoặc lưu bản nháp."""
    cleaned = text
    for pattern, replacement in _REDACTION_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def sanitize_internal_identifiers(
    text: str,
    *,
    extra_identifiers: Sequence[str] = (),
) -> str:
    """Chặn rò rỉ tên công cụ hoặc hạ tầng nội bộ trong câu trả lời cuối (lớp bảo vệ đầu ra)."""
    if not text:
        return text
    pattern = (
        _compile_identifier_pattern((*DEFAULT_INTERNAL_IDENTIFIERS, *extra_identifiers))
        if extra_identifiers
        else _DEFAULT_IDENTIFIER_RE
    )
    if pattern is None:
        return text

    matches = {m.group(0).casefold() for m in pattern.finditer(text)}
    # Chỉ chặn toàn bộ khi lộ từ 3 định danh nội bộ trở lên (dấu hiệu prompt injection/red-team).
    # Không thay thế đơn lẻ vì báo cáo học thuật có thể trích tên khái niệm như `PostgresSaver`, `SKILL.md`...
    if len(matches) >= 3:
        return SAFE_CAPABILITY_SUMMARY
    return text


def handle_agent_tool_error(exc: Exception, request: ToolCallRequest) -> str | None:
    """Bắt lỗi nghiệp vụ/tham số từ công cụ và trả về thông báo rõ ràng để LLM tự sửa lỗi."""
    if isinstance(exc, (AgentFrameworkError, PermissionError, ValueError)):
        return f"Lỗi khi thực thi công cụ '{request.tool_call['name']}': {exc}"
    return None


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
    """Lắp ráp chuỗi Middleware bảo vệ cho Agent: che PII, tóm tắt hội thoại, giới hạn gọi, tự thử lại và bọc lỗi."""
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
        # Từ Deep Agents v0.7, lập danh sách việc cần làm (`write_todos`) chỉ bật khi gắn TodoListMiddleware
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
