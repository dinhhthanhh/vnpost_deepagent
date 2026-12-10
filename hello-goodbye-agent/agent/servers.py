"""Adapter expose `Agent` thành ứng dụng A2A (Starlette) và HTTP chat (FastAPI)."""

import json
import logging
import traceback
import uuid
from typing import Any

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard, TaskState, TaskStatus, TaskStatusUpdateEvent
from a2a.utils import new_agent_text_message
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .model import ContextLengthExceededError

_EMPTY_OR_OVERFLOW_MESSAGE = (
    "Tôi không tìm thấy nội dung này trong kho tri thức của tôi. Vui lòng đặt câu hỏi khác!"
)
_INTERNAL_ERROR_MESSAGE = "Đã có lỗi xảy ra."
_CONTEXT_TOO_LONG_DETAIL = "Cuộc hội thoại quá dài, xin vui lòng bắt đầu một cuộc hội thoại mới"
_SUGGESTION_INSTRUCTION = (
    "Hãy tạo ra 5 câu hỏi gợi ý mà người dùng có thể hỏi tiếp mà bạn có thể trả lời được.\n"
    "Câu hỏi phải ở dạng người dùng hỏi: ví dụ 'Thời tiết hôm nay như thế nào?' "
    "thay vì 'Bạn muốn biết thời tiết hôm nay không?'\n"
    "Trả về mỗi câu hỏi trên 1 dòng.\n"
    "Không giải thích gì thêm."
)
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class CustomAgentExecutor(AgentExecutor):
    """Cầu nối nhận request A2A và chuyển tiếp luồng streaming từ `Agent.stream_invoke`."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        """Tiêu thụ SSE từ agent, phát từng token ở trạng thái `working` và gửi phản hồi cuối."""
        try:
            full_text = ""
            additional_data: list[Any] = []
            task_id = context.task_id or uuid.uuid4().hex
            context_id = context.context_id or uuid.uuid4().hex

            async for chunk_str in self.agent.stream_invoke(
                messages=[{"role": "user", "content": context.get_user_input()}],
                meta=context.metadata,
            ):
                if not chunk_str.startswith("data: "):
                    continue
                data_body = chunk_str.removeprefix("data: ").strip()
                if not data_body or data_body == "[DONE]":
                    continue

                try:
                    payload = json.loads(data_body)
                except json.JSONDecodeError:
                    continue

                chunk_type = payload.get("type")
                if chunk_type == "token":
                    content_token = payload.get("content", "")
                    if content_token:
                        full_text += content_token
                        await event_queue.enqueue_event(
                            TaskStatusUpdateEvent(
                                task_id=task_id,
                                context_id=context_id,
                                final=False,
                                status=TaskStatus(
                                    state=TaskState.working,
                                    message=new_agent_text_message(content_token),
                                ),
                            )
                        )
                elif chunk_type == "done":
                    for message in payload.get("new_messages", []):
                        if isinstance(message, dict) and message.get("additional_data"):
                            additional_data.extend(message["additional_data"])

            if not full_text:
                await event_queue.enqueue_event(
                    new_agent_text_message(_EMPTY_OR_OVERFLOW_MESSAGE)
                )
            elif additional_data:
                wrapped = json.dumps(
                    {"result": full_text, "additional_data": additional_data},
                    ensure_ascii=False,
                )
                await event_queue.enqueue_event(new_agent_text_message(wrapped))
            else:
                await event_queue.enqueue_event(new_agent_text_message(full_text))
        except ContextLengthExceededError:
            await event_queue.enqueue_event(new_agent_text_message(_EMPTY_OR_OVERFLOW_MESSAGE))
        except Exception:
            logging.error(traceback.format_exc())
            await event_queue.enqueue_event(new_agent_text_message(_INTERNAL_ERROR_MESSAGE))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        """Từ chối yêu cầu hủy tác vụ (hiện chưa hỗ trợ cancel request)."""
        raise Exception("cancel not supported")


def build_a2a_app(agent: Any, agent_card: AgentCard) -> Any:
    """Dựng ứng dụng Starlette chuẩn A2A từ `agent` và `agent_card` khai báo năng lực."""
    request_handler = DefaultRequestHandler(
        agent_executor=CustomAgentExecutor(agent),
        task_store=InMemoryTaskStore(),
    )
    server = A2AStarletteApplication(
        agent_card=agent_card,
        http_handler=request_handler,
    )
    return server.build()


class MessagesModel(BaseModel):
    """Payload JSON đầu vào cho các endpoint chat."""

    messages: list[dict[str, Any]]
    meta: dict[str, Any] = Field(default_factory=dict)


def build_chat_app(agent: Any) -> FastAPI:
    """Tạo FastAPI sub-app expose các route `/`, `/stream` và `/with_suggestions`."""
    app = FastAPI(title="Chat Agent Server")

    @app.post("/")
    async def invoke_endpoint(body: MessagesModel) -> list[dict[str, Any]]:
        try:
            return await agent.invoke(messages=body.messages, meta=body.meta)
        except ContextLengthExceededError as exc:
            raise HTTPException(status_code=413, detail=_CONTEXT_TOO_LONG_DETAIL) from exc

    @app.post("/stream")
    @app.post("/stream/")
    async def stream_endpoint(body: MessagesModel) -> StreamingResponse:
        # Đăng ký đồng thời `/stream` và `/stream/` để tránh FastAPI phản hồi 307 redirect,
        # vốn làm phát sinh thêm một HTTP span rỗng không có `gen_ai.input.messages`.
        return StreamingResponse(
            agent.stream_invoke(messages=body.messages, meta=body.meta),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    @app.post("/with_suggestions")
    async def invoke_with_suggestions(body: MessagesModel) -> dict[str, Any]:
        try:
            new_messages = await agent.invoke(messages=body.messages, meta=body.meta)
        except ContextLengthExceededError as exc:
            raise HTTPException(status_code=413, detail=_CONTEXT_TOO_LONG_DETAIL) from exc

        suggestion_messages = [
            *body.messages,
            *new_messages,
            {"role": "user", "content": _SUGGESTION_INSTRUCTION},
        ]

        # Nếu bước sinh gợi ý chạm trần ngữ cảnh thì vẫn giữ nguyên câu trả lời chính.
        try:
            suggestion_result = await agent.invoke(messages=suggestion_messages, meta=body.meta)
            suggestion_text = suggestion_result[-1]["content"]
            suggestions = [line.strip() for line in suggestion_text.split("\n") if line.strip()]
        except ContextLengthExceededError:
            suggestions = []

        return {"new_messages": new_messages, "suggestions": suggestions}

    return app
