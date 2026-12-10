"""Tiện ích giải mã phản hồi LangChain, thuật ngữ viết tắt tiếng Việt và OpenTelemetry."""

import json
import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import AIMessageChunk
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from otel_helpers import set_request_attributes
from pydantic import BaseModel

from .model import RequestOptions

# Giá trị `incomplete_details.reason` khi phản hồi chạm trần output của endpoint `/responses`.
_INCOMPLETE_MAX_OUTPUT = "max_output_tokens"

# Giá trị `finish_reason` chuẩn hóa thống nhất cho log, OpenTelemetry và kiểm tra tràn ngữ cảnh.
_FINISH_STOP = "stop"
_FINISH_TOOL_CALLS = "tool_calls"
_FINISH_LENGTH = "length"


# --- Chuẩn hóa dữ liệu & giải mã message LangChain ---


def to_jsonable(obj: Any) -> Any:
    """Chuyển đệ quy object chứa Pydantic `BaseModel` sang dữ liệu có thể `json.dumps`.

    Các key nội bộ bắt đầu bằng `_` trong dict và các đối tượng callable (như callback
    stream theo request) bị loại bỏ để không rò ra log, trace hoặc payload trả về client.
    """
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if isinstance(obj, dict):
        return {
            key: to_jsonable(value)
            for key, value in obj.items()
            if not (isinstance(key, str) and key.startswith("_")) and not callable(value)
        }
    if isinstance(obj, list):
        return [to_jsonable(value) for value in obj if not callable(value)]
    if isinstance(obj, tuple):
        return tuple(to_jsonable(value) for value in obj if not callable(value))
    if callable(obj):
        return str(obj)
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    return str(obj)


class FunctionCallFunction(BaseModel):
    """Tên hàm và chuỗi JSON tham số của một tool call theo cấu trúc chat."""

    name: str
    arguments: str = ""


class FunctionCall(BaseModel):
    """Tool call chuẩn hóa theo cấu trúc `{id, function: {name, arguments}}`.

    Dùng thống nhất cho tầng thực thi tool, lịch sử hội thoại, ghi log và thuộc tính
    `gen_ai.output.messages` trên OpenTelemetry.
    """

    id: str
    function: FunctionCallFunction


def extract_reasoning_text(content_blocks: Sequence[dict[str, Any]]) -> str:
    """Trích nội dung suy luận từ danh sách `content_blocks` của message LangChain.

    Ưu tiên đọc trường `reasoning` trực tiếp trên block `type == "reasoning"`; chỉ duyệt
    mảng `content[].text` khi không có trường `reasoning` để tránh ghép trùng nội dung.
    """
    parts: list[str] = []
    for block in content_blocks:
        if not isinstance(block, dict) or block.get("type") != "reasoning":
            continue
        reasoning = block.get("reasoning")
        if reasoning:
            parts.append(str(reasoning))
            continue
        for part in block.get("content") or []:
            if isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
    return "".join(parts)


def extract_response_metadata(
    response: Any,
) -> tuple[str, str, tuple[int, int, int] | None]:
    """Đọc định danh phản hồi, tên model và thống kê token từ message của LangChain.

    Returns:
        tuple: `(response_id, response_model, usage_tokens)`, trong đó `usage_tokens` là
        `(input_tokens, output_tokens, total_tokens)` hoặc `None` nếu model không trả về
        thông tin usage.
    """
    if response is None:
        return "", "", None

    metadata = response.response_metadata or {}
    response_id = str(response.id or metadata.get("id") or "")
    response_model = str(metadata.get("model_name") or metadata.get("model") or "")

    usage = response.usage_metadata
    if not usage:
        return response_id, response_model, None

    usage_tokens = (
        usage.get("input_tokens") or 0,
        usage.get("output_tokens") or 0,
        usage.get("total_tokens") or 0,
    )
    return response_id, response_model, usage_tokens


def finish_reason_from_response(response: Any, has_tool_calls: bool) -> str:
    """Chuẩn hóa trạng thái kết thúc trong `response_metadata` về `"length"`, `"tool_calls"` hoặc `"stop"`."""
    if response is not None and response.response_metadata:
        metadata = response.response_metadata
        if metadata.get("normalized_finish_reason") == _FINISH_LENGTH:
            return _FINISH_LENGTH
        details = metadata.get("incomplete_details") or {}
        if (
            metadata.get("status") == "incomplete"
            and details.get("reason") == _INCOMPLETE_MAX_OUTPUT
        ):
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP


async def process_responses_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    print_output: bool = False,
) -> tuple[str, dict[str, Any], float | None, float, dict[str, Any]]:
    """Tiêu thụ stream `AIMessageChunk` từ `model.astream()` và gom nội dung hoàn chỉnh.

    Các chunk được cộng dồn trực tiếp bằng toán tử `+` để nối trọn vẹn mảnh JSON của
    `tool_calls`, `response_metadata` và `usage_metadata`.

    Args:
        stream: Async iterator phát ra `AIMessageChunk`.
        postprocess_func: Hàm hậu xử lý văn bản trả lời sau khi kết thúc stream.
        print_output: Có in dần từng phần văn bản ra stdout hay không.

    Returns:
        tuple: `(reasoning_content, ai_message, first_response_time, end_response_time, stream_meta)`.
    """
    message_content = ""
    reasoning_content = ""
    first_response_time: float | None = None
    final_response: AIMessageChunk | None = None

    async for chunk in stream:
        text_delta = chunk.text
        reasoning_delta = extract_reasoning_text(chunk.content_blocks)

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
    response_id, response_model, usage_tokens = extract_response_metadata(final_response)
    input_tokens, output_tokens, total_tokens = usage_tokens or (0, 0, 0)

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
    response: Any,
    postprocess_func: Callable[[str], str],
) -> tuple[str, str, list[FunctionCall]]:
    """Tách văn bản trả lời, suy luận và danh sách tool call từ message của LangChain.

    Các `invalid_tool_calls` (chuỗi JSON arguments bị lỗi cú pháp do LLM sinh ra) vẫn được
    giữ nguyên chuỗi thô để tầng thực thi tool phản hồi thông báo tham số không hợp lệ.

    Returns:
        tuple: `(reasoning_content, message_content, tool_calls)`.
    """
    if response is None:
        return "", "", []

    reasoning_content = extract_reasoning_text(response.content_blocks)
    tool_calls: list[FunctionCall] = []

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
    return reasoning_content, content, tool_calls


# --- Thuật ngữ & từ viết tắt tiếng Việt ---


def load_terminology(path: str) -> dict[str, str]:
    """Đọc bảng từ viết tắt từ file JSON; tự khởi tạo file rỗng `{}` nếu chưa tồn tại."""
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        with open(path, "w", encoding="utf-8") as file:
            json.dump({}, file, ensure_ascii=False, indent=2)
        return {}


def _normalize_text(text: str) -> str:
    """Chuẩn hóa văn bản tiếng Việt: chữ thường, đổi `đ` thành `d` và bỏ dấu."""
    lowered = text.lower().replace("đ", "d")
    return "".join(
        char for char in unicodedata.normalize("NFD", lowered) if unicodedata.category(char) != "Mn"
    )


def apply_terminology_hint(
    messages: list[dict[str, Any]],
    base_system_message: str,
    abbr: dict[str, str],
) -> None:
    """Cập nhật gợi ý từ viết tắt vào system message ở đầu `messages`.

    Cần chạy lại trước mỗi lượt gọi LLM vì kết quả trả về từ tool hoặc remote agent có thể
    chứa thêm thuật ngữ mới chưa xuất hiện ở câu hỏi ban đầu.
    """
    if not (messages and messages[0].get("role") == "system" and abbr):
        return
    all_text = " ".join(
        msg.get("content") or "" for msg in messages if isinstance(msg.get("content"), str)
    )
    normalized_text = _normalize_text(all_text)
    matched = {
        key: value
        for key, value in abbr.items()
        if re.search(r"\b" + re.escape(_normalize_text(key)) + r"\b", normalized_text)
    }
    hint = (
        "\nMột số từ viết tắt, thuật ngữ:\n"
        + "\n".join(f"- {key}: {value}" for key, value in matched.items())
        if matched
        else ""
    )
    messages[0]["content"] = base_system_message + hint


# --- OpenTelemetry (`gen_ai.*` semantic conventions) ---


def extract_parent_span_context(meta: dict[str, Any]) -> Context | None:
    """Trích xuất parent span context từ carrier `meta["otel_context"]` do caller A2A gửi sang.

    Chỉ trả về context khi span cha hợp lệ để tránh tạo root span ngoài ý muốn đối với các
    lời gọi HTTP thông thường vốn đã có ambient span từ FastAPI.
    """
    extracted = propagate.extract(meta.get("otel_context") or {})
    parent_span_ctx = trace.get_current_span(extracted).get_span_context()
    return extracted if parent_span_ctx.is_valid else None


def extract_last_user_question(messages: Sequence[dict[str, Any]]) -> str:
    """Lấy nội dung tin nhắn `role == "user"` gần nhất trong hội thoại."""
    for message in reversed(messages):
        if message.get("role") == "user":
            return message.get("content", "")
    return ""


def genai_output_messages_json(message: dict[str, Any]) -> str:
    """Serialize output message của assistant (kèm `tool_calls`) cho `gen_ai.output.messages`.

    Bắt buộc giữ trường `tool_calls` khi có để backend observability đối chiếu đúng tool đã
    được gọi so với danh sách khai báo trong `gen_ai.tool.definitions`.
    """
    output: dict[str, Any] = {
        "role": message.get("role", "assistant"),
        "content": message.get("content", ""),
    }
    tool_calls = to_jsonable(message.get("tool_calls") or [])
    if tool_calls:
        output["tool_calls"] = tool_calls
    return json.dumps([output], ensure_ascii=False)


def set_root_span_input(span: Any, user_question: str, meta: dict[str, Any]) -> None:
    """Gắn input và metadata định danh lên root HTTP span đúng một lần."""
    if span.is_recording() and "gen_ai.input.messages" not in span.attributes:
        span.set_attribute(
            "gen_ai.input.messages",
            json.dumps(
                {"messages": [{"role": "user", "content": user_question}]},
                ensure_ascii=False,
            ),
        )
        set_request_attributes(span, meta)


def set_root_span_output(span: Any, new_messages: Sequence[dict[str, Any]]) -> None:
    """Gắn câu trả lời assistant cuối cùng lên root HTTP span đúng một lần.

    Giữ lần ghi đầu tiên để các lời gọi phụ trên cùng request (như `/with_suggestions`) không
    ghi đè câu trả lời chính.
    """
    if span.is_recording() and "gen_ai.output.messages" not in span.attributes:
        final_answer = ""
        for message in reversed(new_messages):
            if message.get("role") == "assistant":
                final_answer = message.get("content") or ""
                break
        span.set_attribute(
            "gen_ai.output.messages",
            json.dumps(
                {"messages": [{"role": "assistant", "content": final_answer}]},
                ensure_ascii=False,
            ),
        )


def _set_genai_request_params(
    span: Any,
    *,
    temperature: float,
    top_p: float | None,
    top_k: int | None,
    min_p: float | None,
    presence_penalty: float | None,
    frequency_penalty: float | None,
    repetition_penalty: float | None,
    reasoning_effort: str,
) -> None:
    """Gắn các tham số sampling khác `None`/rỗng theo prefix `gen_ai.request.*`."""
    span.set_attribute("gen_ai.request.temperature", temperature)
    optional_params = (
        ("top_p", top_p),
        ("top_k", top_k),
        ("min_p", min_p),
        ("presence_penalty", presence_penalty),
        ("frequency_penalty", frequency_penalty),
        ("repetition_penalty", repetition_penalty),
    )
    for name, value in optional_params:
        if value is not None:
            span.set_attribute(f"gen_ai.request.{name}", value)
    if reasoning_effort:
        span.set_attribute("gen_ai.request.reasoning_effort", reasoning_effort)


def _set_genai_usage(
    span: Any,
    *,
    input_tokens: int,
    output_tokens: int,
    total_tokens: int,
) -> None:
    """Gắn thống kê token sử dụng theo semantic convention `gen_ai.usage.*`."""
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    span.set_attribute("gen_ai.usage.total_tokens", total_tokens)


def set_generation_request_attributes(
    span: Any,
    *,
    model_name: str,
    api_base: str,
    options: RequestOptions,
    is_streaming: bool,
    tool_defines: Sequence[dict[str, Any]],
    messages: Sequence[dict[str, Any]],
    user_question: str,
    meta: dict[str, Any],
) -> None:
    """Gắn đầy đủ thuộc tính đầu vào cho span `generate-response`."""
    span.set_attribute("gen_ai.operation.name", "chat")
    span.set_attribute("gen_ai.request.model", model_name)
    span.set_attribute("gen_ai.provider.name", "openai")
    span.set_attribute("openai.api_base", api_base)
    _set_genai_request_params(
        span,
        temperature=options.temperature,
        top_p=options.top_p,
        top_k=options.top_k,
        min_p=options.min_p,
        presence_penalty=options.presence_penalty,
        frequency_penalty=options.frequency_penalty,
        repetition_penalty=options.repetition_penalty,
        reasoning_effort=options.reasoning_effort,
    )
    span.set_attribute("is_streaming", is_streaming)
    span.set_attribute("gen_ai.tool.definitions", json.dumps(list(tool_defines), ensure_ascii=False))
    span.set_attribute(
        "gen_ai.input.messages",
        json.dumps(to_jsonable(messages), ensure_ascii=False),
    )
    span.set_attribute("input.input_message", user_question)
    span.set_attribute("meta", json.dumps(to_jsonable(meta), ensure_ascii=False))
    set_request_attributes(span, meta)


def set_generation_response_attributes(
    span: Any,
    *,
    response_id: str,
    response_model: str,
    finish_reason: str,
    reasoning_content: str,
    message: dict[str, Any],
    usage_tokens: tuple[int, int, int] | None,
    first_token_wall: float | None = None,
) -> None:
    """Gắn thuộc tính đầu ra, token usage và mốc TTFT (nếu có) cho span `generate-response`."""
    span.set_attribute("response.id", response_id)
    span.set_attribute("gen_ai.response.model", response_model)
    span.set_attribute("response.finish_reason", finish_reason)
    span.set_attribute("response.reasoning", reasoning_content or "")
    if usage_tokens is not None:
        input_tokens, output_tokens, total_tokens = usage_tokens
        _set_genai_usage(
            span,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
        )
    span.set_attribute("gen_ai.output.messages", genai_output_messages_json(message))
    if first_token_wall is not None:
        span.set_attribute(
            "gen_ai.response.first_token_time",
            datetime.fromtimestamp(first_token_wall, tz=timezone.utc).isoformat(),
        )
