"""Các thành phần dùng chung cho kiểm thử đơn vị và kiểm thử tích hợp."""

from collections.abc import Callable, Sequence
from typing import Any

from langchain.messages import AIMessage
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool
from pydantic import Field


class FakeChatModel(BaseChatModel):
    """Mô hình chat giả lập tất định hỗ trợ `bind_tools` phục vụ kiểm thử offline."""

    responder: Callable[[list[BaseMessage]], AIMessage]
    bound_tools: list[Any] = Field(default_factory=list)
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "fake-chat-model"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        **kwargs: Any,
    ) -> "FakeChatModel":
        self.bound_tools = list(tools)
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=self.responder(messages))])
