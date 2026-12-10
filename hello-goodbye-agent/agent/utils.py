"""Tiện ích giải mã phản hồi LangChain, thuật ngữ viết tắt tiếng Việt và OpenTelemetry."""

import json
import re
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from otel_helpers import set_request_attributes
from pydantic import BaseModel

from .model import NON_DICT_ARGS_KEY, RequestOptions

# Giá trị `incomplete_details.reason` khi phản hồi chạm trần output của endpoint `/responses`.
_INCOMPLETE_MAX_OUTPUT = "max_output_tokens"

# Giá trị `finish_reason` chuẩn hóa thống nhất cho log, OpenTelemetry và kiểm tra tràn ngữ cảnh.
_FINISH_STOP = "stop"
_FINISH_TOOL_CALLS = "tool_calls"
_FINISH_LENGTH = "length"


# --- Chuẩn hóa dữ liệu & giải mã message LangChain ---


def to_jsonable(value: Any) -> Any:
    """Chuyển đệ quy dữ liệu chứa Pydantic `BaseModel` sang dạng có thể `json.dumps`.

    Các key nội bộ bắt đầu bằng `_` trong dict và các đối tượng callable (như callback
    stream theo request) bị loại bỏ để không rò ra log, trace hoặc payload trả về client.
    """
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, dict):
        return {
            key: to_jsonable(item)
            for key, item in value.items()
            if not (isinstance(key, str) and key.startswith("_")) and not callable(item)
        }
    if isinstance(value, (list, tuple)):
        return type(value)(to_jsonable(item) for item in value if not callable(item))
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    return str(value)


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
        for part in block.get("content") or ():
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

    return (
        response_id,
        response_model,
        (
            usage.get("input_tokens") or 0,
            usage.get("output_tokens") or 0,
            usage.get("total_tokens") or 0,
        ),
    )


def finish_reason_from_response(response: Any, has_tool_calls: bool) -> str:
    """Chuẩn hóa trạng thái kết thúc trong `response_metadata` về `"length"`, `"tool_calls"` hoặc `"stop"`."""
    if response is not None and response.response_metadata:
        metadata = response.response_metadata
        if metadata.get("normalized_finish_reason") == _FINISH_LENGTH:
            return _FINISH_LENGTH
        incomplete_details = metadata.get("incomplete_details") or {}
        if (
            metadata.get("status") == "incomplete"
            and incomplete_details.get("reason") == _INCOMPLETE_MAX_OUTPUT
        ):
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP


def normalize_tool_name(raw_name: str) -> str:
    """Cắt bỏ hậu tố đặc biệt bắt đầu bằng `<|` do một số model vLLM sinh dư sau tên tool."""
    return raw_name.split("<|")[0]


def _unwrap_raw_arguments(raw_arguments: str) -> str:
    """Khôi phục chuỗi `arguments` gốc nếu đã được `adapt_openai_client` bọc tạm bằng `NON_DICT_ARGS_KEY`."""
    try:
        parsed = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError, ValueError):
        return raw_arguments
    if isinstance(parsed, dict) and set(parsed.keys()) == {NON_DICT_ARGS_KEY}:
        return str(parsed[NON_DICT_ARGS_KEY])
    return raw_arguments


def _to_function_call(item: Mapping[str, Any], *, serialize_arguments: bool) -> FunctionCall:
    """Chuyển một mục `tool_calls` hoặc `invalid_tool_calls` của LangChain sang `FunctionCall`."""
    raw_arguments = item.get("args")
    arguments = (
        json.dumps(raw_arguments or {}, ensure_ascii=False)
        if serialize_arguments
        else str(raw_arguments or "")
    )
    return FunctionCall(
        id=str(item.get("id") or ""),
        function=FunctionCallFunction(
            name=normalize_tool_name(str(item.get("name") or "")),
            arguments=arguments,
        ),
    )


def _extract_raw_function_calls(response: Any) -> list[FunctionCall]:
    """Đọc block `type == "function_call"` gốc trong `response.content` để không mất JSON lỗi khi stream."""
    raw_content = getattr(response, "content", None)
    if not isinstance(raw_content, list):
        return []
    return [
        FunctionCall(
            id=str(block.get("call_id") or block.get("id") or ""),
            function=FunctionCallFunction(
                name=normalize_tool_name(str(block.get("name") or "")),
                arguments=_unwrap_raw_arguments(str(block.get("arguments") or "")),
            ),
        )
        for block in raw_content
        if isinstance(block, Mapping) and block.get("type") == "function_call"
    ]


def to_model_messages(serialized_messages: Sequence[dict[str, Any]]) -> list[Any]:
    """Chuyển lịch sử message sang đầu vào an toàn cho `model.ainvoke()` / `model.astream()`.

    Khi message `assistant` chứa tool call có `arguments` không phải chuỗi JSON object hợp lệ
    (ví dụ JSON bị gãy cú pháp do LLM sinh ở vòng trước), bộ chuyển đổi dict mặc định của
    `langchain_core` sẽ raise `JSONDecodeError`. Hàm này chuyển riêng các message đó sang
    `AIMessage` tách rõ `tool_calls` và `invalid_tool_calls` để payload gửi `/v1/responses`
    vẫn giữ nguyên chuỗi thô cho LLM tự sửa ở lượt kế tiếp.
    """
    converted: list[Any] = []
    for message in serialized_messages:
        raw_tool_calls = message.get("tool_calls")
        if message.get("role") != "assistant" or not raw_tool_calls:
            converted.append(message)
            continue

        valid_tool_calls: list[dict[str, Any]] = []
        invalid_tool_calls: list[dict[str, Any]] = []
        has_openai_shape = True
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, Mapping) or "function" not in tool_call:
                has_openai_shape = False
                break
            function_data = tool_call.get("function") or {}
            call_id = str(tool_call.get("id") or "")
            name = normalize_tool_name(str(function_data.get("name") or ""))
            raw_arguments = function_data.get("arguments")
            try:
                parsed_arguments = (
                    json.loads(raw_arguments)
                    if isinstance(raw_arguments, str)
                    else raw_arguments
                )
            except (json.JSONDecodeError, TypeError, ValueError):
                parsed_arguments = None

            if isinstance(parsed_arguments, dict):
                valid_tool_calls.append(
                    {"id": call_id, "name": name, "args": parsed_arguments, "type": "tool_call"}
                )
            else:
                invalid_tool_calls.append(
                    {
                        "id": call_id,
                        "name": name,
                        "args": "" if raw_arguments is None else str(raw_arguments),
                        "error": "Invalid tool call arguments JSON",
                        "type": "invalid_tool_call",
                    }
                )

        if has_openai_shape and invalid_tool_calls:
            converted.append(
                AIMessage(
                    content=message.get("content") or "",
                    tool_calls=valid_tool_calls,
                    invalid_tool_calls=invalid_tool_calls,
                )
            )
        else:
            converted.append(message)
    return converted


async def process_responses_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    on_text: Callable[[str], None] | None = None,
    on_reasoning: Callable[[str], None] | None = None,
) -> tuple[str, dict[str, Any], float | None, float, dict[str, Any]]:
    """Tiêu thụ stream `AIMessageChunk` từ `model.astream()` và gom nội dung hoàn chỉnh.

    Các chunk được cộng dồn trực tiếp bằng toán tử `+` để nối trọn vẹn mảnh JSON của
    `tool_calls`, `response_metadata` và `usage_metadata`.

    Args:
        stream: Async iterator phát ra `AIMessageChunk`.
        postprocess_func: Hàm hậu xử lý văn bản trả lời sau khi kết thúc stream.
        on_text: Callback nhận ngay từng mảnh văn bản trả lời khi stream.
        on_reasoning: Callback nhận ngay từng mảnh nội dung suy luận khi stream.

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
            if on_text is not None:
                on_text(text_delta)
            message_content += text_delta
        if reasoning_delta:
            if on_reasoning is not None:
                on_reasoning(reasoning_delta)
            reasoning_content += reasoning_delta

        final_response = chunk if final_response is None else final_response + chunk

    _, _, tool_calls = responses_to_message(final_response, postprocess_func)
    finish_reason = finish_reason_from_response(final_response, bool(tool_calls))
    response_id, response_model, usage_tokens = extract_response_metadata(final_response)
    input_tokens, output_tokens, total_tokens = usage_tokens or (0, 0, 0)

    return (
        reasoning_content,
        {
            "role": "assistant",
            "content": postprocess_func(message_content).strip(),
            "tool_calls": tool_calls,
        },
        first_response_time,
        time.perf_counter(),
        {
            "response_id": response_id,
            "model": response_model,
            "finish_reason": finish_reason,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
        },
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

    tool_calls = _extract_raw_function_calls(response) or [
        *(_to_function_call(item, serialize_arguments=True) for item in response.tool_calls or ()),
        *(
            _to_function_call(item, serialize_arguments=False)
            for item in response.invalid_tool_calls or ()
        ),
    ]
    return (
        extract_reasoning_text(response.content_blocks),
        postprocess_func(response.text.strip()),
        tool_calls,
    )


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
        character
        for character in unicodedata.normalize("NFD", lowered)
        if unicodedata.category(character) != "Mn"
    )


def apply_terminology_hint(
    messages: list[dict[str, Any]],
    base_system_message: str,
    abbreviations: Mapping[str, str],
) -> None:
    """Cập nhật gợi ý từ viết tắt vào system message ở đầu `messages`.

    Cần chạy lại trước mỗi lượt gọi LLM vì kết quả trả về từ tool hoặc remote agent có thể
    chứa thêm thuật ngữ mới chưa xuất hiện ở câu hỏi ban đầu.
    """
    if not (messages and messages[0].get("role") == "system" and abbreviations):
        return
    combined_text = " ".join(
        message.get("content") or ""
        for message in messages
        if isinstance(message.get("content"), str)
    )
    normalized_text = _normalize_text(combined_text)
    matched = {
        key: definition
        for key, definition in abbreviations.items()
        if re.search(r"\b" + re.escape(_normalize_text(key)) + r"\b", normalized_text)
    }
    hint = (
        "\nMột số từ viết tắt, thuật ngữ:\n"
        + "\n".join(f"- {key}: {definition}" for key, definition in matched.items())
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
    parent_span_context = trace.get_current_span(extracted).get_span_context()
    return extracted if parent_span_context.is_valid else None


def extract_last_user_question(messages: Sequence[dict[str, Any]]) -> str:
    """Lấy nội dung tin nhắn `role == "user"` gần nhất trong hội thoại."""
    return next(
        (message.get("content", "") for message in reversed(messages) if message.get("role") == "user"),
        "",
    )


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
        final_answer = next(
            (
                message.get("content") or ""
                for message in reversed(new_messages)
                if message.get("role") == "assistant"
            ),
            "",
        )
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
    for name, value in (
        ("top_p", top_p),
        ("top_k", top_k),
        ("min_p", min_p),
        ("presence_penalty", presence_penalty),
        ("frequency_penalty", frequency_penalty),
        ("repetition_penalty", repetition_penalty),
    ):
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
    tool_defines_json: str,
    serialized_messages: Sequence[dict[str, Any]],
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
    span.set_attribute("gen_ai.tool.definitions", tool_defines_json)
    span.set_attribute("gen_ai.input.messages", json.dumps(serialized_messages, ensure_ascii=False))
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
