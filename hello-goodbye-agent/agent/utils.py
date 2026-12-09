import json
import time
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessageChunk
from pydantic import BaseModel


# Lý do `Response.status == "incomplete"` do chạm trần output (tương đương
# `finish_reason == "length"` của chat/completions).
_INCOMPLETE_MAX_OUTPUT = "max_output_tokens"


def to_jsonable(obj):
    """Chuyển object từ dạng có chứa Pydantic BaseModel sang dạng có thể json.dump được"""
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    elif isinstance(obj, dict):
        return {
            k: to_jsonable(v)
            for k, v in obj.items()
            if not (isinstance(k, str) and k.startswith("_")) and not callable(v)
        }
    elif isinstance(obj, list):
        return [to_jsonable(v) for v in obj if not callable(v)]
    elif isinstance(obj, tuple):
        return tuple(to_jsonable(v) for v in obj if not callable(v))
    elif callable(obj):
        return str(obj)
    elif isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    else:
        return str(obj)


class FunctionCallFunction(BaseModel):
    """Phần `function` của một tool call, tương thích shape chat/completions."""

    name: str
    arguments: str = ""


class FunctionCall(BaseModel):
    """Tool call đã chuẩn hoá về shape chat/completions.

    `/responses` trả tool call dạng item phẳng (`name`/`arguments`/`call_id` ngay
    trên item). Toàn bộ code consume tool call — execute, log, `gen_ai.output.messages`
    — đọc `tool_call.function.name` / `.arguments`. Chuẩn hoá về shape cũ ở đây
    giữ nguyên các call site đó, và `to_jsonable` vẫn dump ra
    `{"id":..., "function": {...}}` như trước.
    """

    id: str
    function: FunctionCallFunction


# `/responses` không có `finish_reason`; chuẩn hoá về giá trị tương đương
# chat/completions để các call site kiểm tra `"length"` không phải sửa.
_FINISH_STOP = "stop"
_FINISH_TOOL_CALLS = "tool_calls"
_FINISH_LENGTH = "length"


def finish_reason_from_response(response: Any, has_tool_calls: bool) -> str:
    if response is not None and response.response_metadata:
        response_metadata = response.response_metadata
        if response_metadata.get("normalized_finish_reason") == _FINISH_LENGTH:
            return _FINISH_LENGTH
        details = response_metadata.get("incomplete_details") or {}
        if response_metadata.get("status") == "incomplete" and details.get("reason") == _INCOMPLETE_MAX_OUTPUT:
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP


async def process_responses_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    print_output: bool = False,
) -> tuple[str, dict[str, Any], float, float, dict[str, Any]]:
    """Đọc stream `AIMessageChunk` từ `model.astream()` và gom nội dung, reasoning, tool call."""
    message_content = ""
    reasoning_content = ""
    first_response_time: float = None
    response_id = ""
    response_model = ""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    finish_reason = _FINISH_STOP

    final_response: AIMessageChunk | None = None

    async for chunk in stream:
        text_delta = chunk.text
        reasoning_delta = "".join(
            str(block["reasoning"])
            for block in chunk.content_blocks
            if block.get("type") == "reasoning" and block.get("reasoning")
        )

        if (
            reasoning_delta or text_delta or chunk.tool_call_chunks or chunk.tool_calls
        ) and first_response_time is None:
            first_response_time = time.perf_counter()

        if text_delta:
            if print_output:
                print(text_delta, end="", flush=True)
            message_content += text_delta
        if reasoning_delta:
            reasoning_content += reasoning_delta

        final_response = chunk if final_response is None else final_response + chunk

    message_content = postprocess_func(message_content)
    _, _, tool_calls = responses_to_message(final_response, postprocess_func)
    finish_reason = finish_reason_from_response(final_response, bool(tool_calls))

    if final_response is not None:
        response_metadata = final_response.response_metadata or {}
        response_id = str(final_response.id or response_metadata.get("id") or "")
        response_model = str(response_metadata.get("model_name") or response_metadata.get("model") or "")
        if final_response.usage_metadata:
            input_tokens = final_response.usage_metadata.get("input_tokens") or 0
            output_tokens = final_response.usage_metadata.get("output_tokens") or 0
            total_tokens = final_response.usage_metadata.get("total_tokens") or 0

    ai_message: dict[str, Any] = {
        "role": "assistant",
        "content": message_content.strip(),
        "tool_calls": tool_calls,
    }

    stream_meta: dict[str, Any] = {
        "response_id": response_id,
        "model": response_model,
        "finish_reason": finish_reason,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }

    return (
        reasoning_content,
        ai_message,
        first_response_time,
        time.perf_counter(),
        stream_meta,
    )


def responses_to_message(
    response: Any, postprocess_func: Callable[[str], str]
) -> tuple[str, str, list[FunctionCall]]:
    """Tách text, reasoning và tool call từ `AIMessage` của LangChain.

    Returns:
        tuple: (reasoning_content, message_content, tool_calls).
    """
    if response is None:
        return "", "", []

    reasoning_parts: list[str] = []
    tool_calls: list[FunctionCall] = []

    for block in response.content_blocks:
        if block.get("type") == "reasoning":
            if block.get("reasoning"):
                reasoning_parts.append(str(block["reasoning"]))
            for part in block.get("content") or []:
                if isinstance(part, dict) and part.get("text"):
                    reasoning_parts.append(str(part["text"]))

    for item in response.tool_calls or []:
        tool_calls.append(
            FunctionCall(
                id=str(item.get("id") or ""),
                function=FunctionCallFunction(
                    name=str(item.get("name") or ""),
                    arguments=json.dumps(item.get("args") or {}, ensure_ascii=False),
                ),
            )
        )
    for item in response.invalid_tool_calls or []:
        tool_calls.append(
            FunctionCall(
                id=str(item.get("id") or ""),
                function=FunctionCallFunction(
                    name=str(item.get("name") or ""),
                    arguments=str(item.get("args") or ""),
                ),
            )
        )

    content = postprocess_func(response.text.strip())
    return "".join(reasoning_parts), content, tool_calls
