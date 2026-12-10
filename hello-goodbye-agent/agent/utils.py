"""Tiện ích chuyển đổi `BaseMessage` ở biên API, đọc stream LangChain, thuật ngữ và OTel."""

import json
import re
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    ChatMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from otel_helpers import set_request_attributes
from pydantic import BaseModel

from .model import NON_DICT_ARGS_KEY, RequestOptions

_INCOMPLETE_MAX_OUTPUT = "max_output_tokens"
_FINISH_STOP = "stop"
_FINISH_TOOL_CALLS = "tool_calls"
_FINISH_LENGTH = "length"


def to_jsonable(value: Any) -> Any:
    """Chuyển đệ quy dữ liệu sang dạng serialize được bằng `json.dumps`, bỏ key `_` và callable."""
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


def normalize_tool_name(raw_name: str) -> str:
    """Cắt bỏ hậu tố đặc biệt bắt đầu bằng `<|` do một số model vLLM sinh dư sau tên tool."""
    return raw_name.split("<|")[0]


def extract_reasoning_text(content_blocks: Sequence[dict[str, Any]]) -> str:
    """Trích nội dung suy luận từ `content_blocks`, ưu tiên `block["reasoning"]` để tránh lặp."""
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
    """Đọc `(response_id, response_model, usage_tokens)` từ `AIMessage` / `AIMessageChunk`."""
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
    """Chuẩn hóa trạng thái kết thúc trong `response_metadata` về `length`, `tool_calls` hoặc `stop`."""
    if response is not None and response.response_metadata:
        metadata = response.response_metadata
        if metadata.get("normalized_finish_reason") == _FINISH_LENGTH:
            return _FINISH_LENGTH
        details = metadata.get("incomplete_details") or {}
        if metadata.get("status") == "incomplete" and details.get("reason") == _INCOMPLETE_MAX_OUTPUT:
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP


def _split_tool_calls(
    raw_calls: Sequence[tuple[str, str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[bool, int]] | None]:
    """Tách tool call thành `(tool_calls, invalid_tool_calls, mixed_order)` và giải bọc non-dict JSON."""
    valid_calls: list[dict[str, Any]] = []
    invalid_calls: list[dict[str, Any]] = []
    order: list[tuple[bool, int]] = []
    for call_id, raw_name, raw_arguments in raw_calls:
        name = normalize_tool_name(raw_name)
        if isinstance(raw_arguments, str):
            try:
                parsed: Any = json.loads(raw_arguments)
            except (json.JSONDecodeError, TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict) and set(parsed.keys()) == {NON_DICT_ARGS_KEY}:
                raw_arguments = str(parsed[NON_DICT_ARGS_KEY])
                parsed = None
        else:
            parsed = raw_arguments

        if isinstance(parsed, dict):
            order.append((True, len(valid_calls)))
            valid_calls.append({"id": call_id, "name": name, "args": parsed, "type": "tool_call"})
        else:
            order.append((False, len(invalid_calls)))
            invalid_calls.append(
                {
                    "id": call_id,
                    "name": name,
                    "args": "" if raw_arguments is None else str(raw_arguments),
                    "error": "Invalid tool call arguments JSON",
                    "type": "invalid_tool_call",
                }
            )
    return valid_calls, invalid_calls, (order if valid_calls and invalid_calls else None)


def iter_ai_tool_calls(message: AIMessage) -> list[tuple[bool, Mapping[str, Any]]]:
    """Liệt kê `(is_valid, call_dict)` của `AIMessage` theo đúng thứ tự model phát sinh."""
    order = message.additional_kwargs.get("_call_order")
    if order:
        return [
            (is_valid, (message.tool_calls if is_valid else message.invalid_tool_calls)[index])
            for is_valid, index in order
        ]
    return [
        *((True, call) for call in message.tool_calls),
        *((False, call) for call in message.invalid_tool_calls),
    ]


def normalize_ai_message(
    response: Any,
    postprocess_func: Callable[[str], str],
    *,
    text_override: str | None = None,
    reasoning_override: str | None = None,
) -> AIMessage:
    """Chuẩn hóa phản hồi model thành `AIMessage` native có `id` mới và giữ nguyên JSON tool lỗi."""
    if response is None:
        return AIMessage(content="")

    raw_content = getattr(response, "content", None)
    raw_blocks = (
        [
            (
                str(block.get("call_id") or block.get("id") or ""),
                str(block.get("name") or ""),
                str(block.get("arguments") or ""),
            )
            for block in raw_content
            if isinstance(block, Mapping) and block.get("type") == "function_call"
        ]
        if isinstance(raw_content, list)
        else []
    )
    source_calls = raw_blocks or [
        (str(call.get("id") or ""), str(call.get("name") or ""), call.get("args") or {})
        for call in response.tool_calls or ()
    ] + [
        (str(call.get("id") or ""), str(call.get("name") or ""), str(call.get("args") or ""))
        for call in response.invalid_tool_calls or ()
    ]
    valid_calls, invalid_calls, call_order = _split_tool_calls(source_calls)

    raw_text = response.text if text_override is None else text_override
    reasoning = (
        extract_reasoning_text(response.content_blocks)
        if reasoning_override is None
        else reasoning_override
    )
    extra: dict[str, Any] = {}
    if reasoning.strip():
        extra["reasoning_content"] = reasoning
    if call_order is not None:
        extra["_call_order"] = call_order

    return AIMessage(
        content=postprocess_func(raw_text).strip(),
        tool_calls=valid_calls,
        invalid_tool_calls=invalid_calls,
        additional_kwargs=extra,
    )


async def consume_model_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    *,
    on_text: Callable[[str], None] | None = None,
    on_reasoning: Callable[[str], None] | None = None,
) -> tuple[AIMessage, str, float | None, float, str, str, str, tuple[int, int, int]]:
    """Đọc stream `AIMessageChunk`, bắn callback theo thời gian thực và trả về `AIMessage` gộp."""
    text_content = ""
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
            text_content += text_delta
        if reasoning_delta:
            if on_reasoning is not None:
                on_reasoning(reasoning_delta)
            reasoning_content += reasoning_delta
        final_response = chunk if final_response is None else final_response + chunk

    ai_message = normalize_ai_message(
        final_response,
        postprocess_func,
        text_override=text_content,
        reasoning_override=reasoning_content,
    )
    has_calls = bool(ai_message.tool_calls or ai_message.invalid_tool_calls)
    finish_reason = finish_reason_from_response(final_response, has_calls)
    response_id, response_model, usage_tokens = extract_response_metadata(final_response)
    return (
        ai_message,
        reasoning_content,
        first_response_time,
        time.perf_counter(),
        response_id,
        response_model,
        finish_reason,
        usage_tokens or (0, 0, 0),
    )


def messages_from_dicts(raw_messages: Sequence[Mapping[str, Any]]) -> list[AnyMessage]:
    """Chuyển lịch sử dict đầu vào từ API sang danh sách `BaseMessage` native cho `StateGraph`."""
    converted: list[AnyMessage] = []
    for raw in raw_messages:
        role = raw.get("role")
        content = "" if raw.get("content") is None else raw.get("content")
        if role == "system":
            converted.append(SystemMessage(content=content))
        elif role == "user":
            converted.append(HumanMessage(content=content))
        elif role == "tool":
            converted.append(
                ToolMessage(
                    content=content,
                    tool_call_id=str(raw.get("tool_call_id") or ""),
                    name=str(raw.get("name") or ""),
                    artifact=raw.get("additional_data"),
                )
            )
        elif role == "assistant":
            pairs: list[tuple[str, str, Any]] = []
            for raw_call in raw.get("tool_calls") or ():
                call = raw_call.model_dump() if isinstance(raw_call, BaseModel) else raw_call
                if not isinstance(call, Mapping):
                    continue
                if "function" in call:
                    fn = call.get("function") or {}
                    pairs.append((str(call.get("id") or ""), str(fn.get("name") or ""), fn.get("arguments")))
                else:
                    pairs.append((str(call.get("id") or ""), str(call.get("name") or ""), call.get("args")))
            valid_calls, invalid_calls, call_order = _split_tool_calls(pairs)
            extra = {"_call_order": call_order} if call_order is not None else {}
            converted.append(
                AIMessage(
                    content=content,
                    tool_calls=valid_calls,
                    invalid_tool_calls=invalid_calls,
                    additional_kwargs=extra,
                )
            )
        else:
            converted.append(ChatMessage(role=str(role or "user"), content=content))
    return converted


def message_to_dict(
    message: AnyMessage,
    *,
    include_artifact: bool = False,
    omit_empty_tool_calls: bool = False,
) -> dict[str, Any]:
    """Serialize một `BaseMessage` sang dict chat JSON chuẩn cho client và OpenTelemetry."""
    if isinstance(message, SystemMessage):
        return {"role": "system", "content": message.content}
    if isinstance(message, HumanMessage):
        return {"role": "user", "content": message.content}
    if isinstance(message, ToolMessage):
        payload: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": message.content,
        }
        if include_artifact and message.artifact is not None:
            payload["additional_data"] = to_jsonable(message.artifact)
        return payload
    if isinstance(message, AIMessage):
        serialized_calls = [
            {
                "id": str(call.get("id") or ""),
                "function": {
                    "name": str(call.get("name") or ""),
                    "arguments": (
                        json.dumps(call.get("args") or {}, ensure_ascii=False)
                        if is_valid
                        else str(call.get("args") or "")
                    ),
                },
            }
            for is_valid, call in iter_ai_tool_calls(message)
        ]
        payload = {"role": "assistant", "content": message.content}
        if serialized_calls or not omit_empty_tool_calls:
            payload["tool_calls"] = serialized_calls
        return payload
    return {"role": message.role, "content": message.content}


def messages_to_dicts(
    messages: Sequence[AnyMessage],
    *,
    include_artifact: bool = False,
) -> list[dict[str, Any]]:
    """Serialize chuỗi `BaseMessage` sang danh sách dict chuẩn (ẩn `artifact` khi không bật cờ)."""
    return [message_to_dict(message, include_artifact=include_artifact) for message in messages]


# --- Thuật ngữ & dựng input gửi model ---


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


def _build_terminology_hint(messages: Sequence[AnyMessage], abbreviations: Mapping[str, str]) -> str:
    """Tạo đoạn gợi ý từ viết tắt khớp trong nội dung các message hiện có."""
    combined_text = " ".join(message.content for message in messages if isinstance(message.content, str))
    normalized_text = _normalize_text(combined_text)
    matched = [
        f"- {key}: {definition}"
        for key, definition in abbreviations.items()
        if re.search(r"\b" + re.escape(_normalize_text(key)) + r"\b", normalized_text)
    ]
    return "\nMột số từ viết tắt, thuật ngữ:\n" + "\n".join(matched) if matched else ""


def build_llm_messages(
    state_messages: Sequence[AnyMessage],
    base_system_message: str,
    abbreviations: Mapping[str, str],
) -> list[AnyMessage]:
    """Tạo bản `list[AnyMessage]` gửi LLM: chèn `SystemMessage` (kèm thuật ngữ) và khối `<think>`."""
    llm_messages: list[AnyMessage] = [SystemMessage(content=base_system_message)] if base_system_message else []
    for message in state_messages:
        if isinstance(message, AIMessage) and message.additional_kwargs:
            reasoning = message.additional_kwargs.get("reasoning_content", "")
            content = f"<think>\n{reasoning}\n</think>\n\n{message.content}" if reasoning else message.content
            llm_messages.append(message.model_copy(update={"content": content, "additional_kwargs": {}}))
        else:
            llm_messages.append(message)

    if llm_messages and isinstance(llm_messages[0], SystemMessage) and abbreviations:
        system_base = base_system_message or str(llm_messages[0].content)
        llm_messages[0] = SystemMessage(
            content=system_base + _build_terminology_hint(llm_messages, abbreviations)
        )
    return llm_messages


# --- OpenTelemetry (`gen_ai.*` semantic conventions) ---


def extract_parent_span_context(meta: dict[str, Any]) -> Context | None:
    """Trích xuất parent span context từ carrier `meta["otel_context"]` khi hợp lệ."""
    extracted = propagate.extract(meta.get("otel_context") or {})
    return extracted if trace.get_current_span(extracted).get_span_context().is_valid else None


def set_root_span_input(span: Any, user_question: Any, meta: dict[str, Any]) -> None:
    """Gắn input và metadata định danh lên root HTTP span đúng một lần."""
    if span.is_recording() and "gen_ai.input.messages" not in span.attributes:
        span.set_attribute(
            "gen_ai.input.messages",
            json.dumps({"messages": [{"role": "user", "content": user_question}]}, ensure_ascii=False),
        )
        set_request_attributes(span, meta)


def set_root_span_output(span: Any, new_messages: Sequence[dict[str, Any]]) -> None:
    """Gắn câu trả lời assistant cuối cùng lên root HTTP span đúng một lần."""
    if span.is_recording() and "gen_ai.output.messages" not in span.attributes:
        final_answer = next(
            (msg.get("content") or "" for msg in reversed(new_messages) if msg.get("role") == "assistant"),
            "",
        )
        span.set_attribute(
            "gen_ai.output.messages",
            json.dumps({"messages": [{"role": "assistant", "content": final_answer}]}, ensure_ascii=False),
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


def _set_genai_usage(span: Any, *, input_tokens: int, output_tokens: int, total_tokens: int) -> None:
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
    user_question: Any,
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
    ai_message: AIMessage,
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
        _set_genai_usage(span, input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens)
    output_dict = message_to_dict(ai_message, omit_empty_tool_calls=True)
    span.set_attribute("gen_ai.output.messages", json.dumps([output_dict], ensure_ascii=False))
    if first_token_wall is not None:
        span.set_attribute(
            "gen_ai.response.first_token_time",
            datetime.fromtimestamp(first_token_wall, tz=timezone.utc).isoformat(),
        )
