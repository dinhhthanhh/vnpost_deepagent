"""Chuẩn hóa tùy chọn gọi model, nhận diện lỗi ngữ cảnh và khởi tạo LangChain ChatModel."""

import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.tools import BaseTool
from openai import APIStatusError
from openai.types.responses import ResponseReasoningSummaryTextDeltaEvent

_ValueT = TypeVar("_ValueT")

# Khóa bọc tạm cho `function_call.arguments` là JSON hợp lệ nhưng không phải object (vd. list/số)
# nhằm tránh `langchain-openai` dựng `AIMessage(tool_calls=[...])` với `args` không phải dict.
NON_DICT_ARGS_KEY = "__non_dict_tool_arguments__"

_VALID_REASONING_EFFORTS = frozenset(
    {"", "minimal", "low", "medium", "high", "xhigh", "none", "enable", "disable"}
)


class ContextLengthExceededError(Exception):
    """Cuộc hội thoại vượt quá context window của model.

    Gom hai tình huống thành một tín hiệu nhất quán:
    - Input (messages + tool result) dài hơn context window khiến LLM trả HTTP 400 hoặc
      proxy trả HTTP 413 do body request quá lớn.
    - Input còn đủ nhưng phần model sinh ra chạm trần ngữ cảnh (`finish_reason == "length"`),
      bao gồm cả trường hợp bị cắt khi đang suy luận lẫn khi đang sinh câu trả lời.
    """


@dataclass(frozen=True)
class RequestOptions:
    """Tập tham số sampling và danh sách remote agent hợp lệ đã chuẩn hóa cho một request."""

    temperature: float
    top_p: float | None
    top_k: int | None
    min_p: float | None
    presence_penalty: float | None
    frequency_penalty: float | None
    repetition_penalty: float | None
    reasoning_effort: str
    effective_allowed_agents: list[str]


def _parse_optional(
    meta: dict[str, Any],
    key: str,
    caster: Callable[[Any], _ValueT],
    default: _ValueT,
) -> _ValueT:
    """Đọc và ép kiểu một trường từ `meta`; quay về `default` nếu thiếu hoặc sai kiểu."""
    value = meta.get(key)
    if value is None or isinstance(value, bool):
        return default
    try:
        return caster(value)
    except (TypeError, ValueError):
        return default


def parse_request_options(
    meta: dict[str, Any],
    defaults: RequestOptions,
    default_allowed_agents: Sequence[str],
) -> RequestOptions:
    """Hợp nhất và kiểm tra hợp lệ tham số request từ `meta` dựa trên cấu hình mặc định.

    Không ghi đè `meta["allowed_agents"]` để tránh lan truyền danh sách `default_allowed_agents`
    của agent hiện tại xuống các remote agent phía sau.
    """
    raw_allowed_agents = meta.get("allowed_agents")
    allowed_agents = (
        raw_allowed_agents
        if isinstance(raw_allowed_agents, list)
        and all(isinstance(agent_name, str) for agent_name in raw_allowed_agents)
        else []
    )
    effective_allowed_agents = list(set(allowed_agents) | set(default_allowed_agents))

    raw_reasoning_effort = meta.get("reasoning_effort")
    reasoning_effort = defaults.reasoning_effort
    if raw_reasoning_effort is not None:
        candidate = str(raw_reasoning_effort).strip().lower()
        if candidate in _VALID_REASONING_EFFORTS:
            reasoning_effort = candidate

    return RequestOptions(
        temperature=_parse_optional(meta, "temperature", float, defaults.temperature),
        top_p=_parse_optional(meta, "top_p", float, defaults.top_p),
        top_k=_parse_optional(meta, "top_k", int, defaults.top_k),
        min_p=_parse_optional(meta, "min_p", float, defaults.min_p),
        presence_penalty=_parse_optional(meta, "presence_penalty", float, defaults.presence_penalty),
        frequency_penalty=_parse_optional(
            meta, "frequency_penalty", float, defaults.frequency_penalty
        ),
        repetition_penalty=_parse_optional(
            meta, "repetition_penalty", float, defaults.repetition_penalty
        ),
        reasoning_effort=reasoning_effort,
        effective_allowed_agents=effective_allowed_agents,
    )


def is_context_length_error(error: APIStatusError) -> bool:
    """Kiểm tra lỗi HTTP từ LLM/proxy có xuất phát từ việc vượt context window hay không.

    Nhận diện nhiều dấu hiệu khác nhau giữa các phiên bản vLLM và proxy:
    - HTTP 413 Request Entity Too Large: proxy chặn do body request quá lớn.
    - HTTP 400 kèm thông điệp vượt độ dài ngữ cảnh hoặc ngân sách sinh token bằng 0.
    """
    status_code = getattr(error, "status_code", None)
    if status_code == 413:
        return True
    if status_code == 400:
        message = str(error).lower()
        return (
            "maximum context length" in message
            or "max_tokens must be at least 1" in message
            or "reduce the length" in message
        )
    return False


def build_responses_params(model_name: str, options: RequestOptions) -> dict[str, Any]:
    """Dựng tham số cấu hình cho `init_chat_model` khi gọi endpoint `/v1/responses`.

    Các tham số mà đặc tả `/responses` không khai báo trực tiếp (penalty, `top_k`, `min_p`,
    giá trị reasoning mở rộng và cờ `enable_thinking` của chat template) được gom vào
    `extra_body` để gateway chuyển tiếp xuống vLLM.
    """
    params: dict[str, Any] = {
        "model": model_name,
        "temperature": options.temperature,
        "store": False,
    }
    if options.top_p is not None:
        params["top_p"] = options.top_p

    extra_body = {
        name: value
        for name, value in (
            ("presence_penalty", options.presence_penalty),
            ("frequency_penalty", options.frequency_penalty),
            ("top_k", options.top_k),
            ("min_p", options.min_p),
            ("repetition_penalty", options.repetition_penalty),
        )
        if value is not None
    }

    # OpenAI `reasoning.effort` chỉ nhận các mức chuẩn; giá trị đặc thù backend được gửi qua extra_body.
    reasoning_effort = options.reasoning_effort
    if reasoning_effort in ("low", "medium", "high"):
        params["reasoning"] = {"effort": reasoning_effort}
    elif reasoning_effort in ("minimal", "xhigh", "none"):
        extra_body.setdefault("reasoning_effort", reasoning_effort)
    elif reasoning_effort == "enable":
        extra_body.setdefault("chat_template_kwargs", {"enable_thinking": True})
    elif reasoning_effort == "disable":
        extra_body.setdefault("chat_template_kwargs", {"enable_thinking": False})

    if extra_body:
        params["extra_body"] = extra_body

    return params


@asynccontextmanager
async def normalize_vllm_stream(stream: Any) -> AsyncIterator[AsyncIterator[Any]]:
    """Chuẩn hóa luồng sự kiện SSE từ vLLM `/v1/responses` trước khi `langchain-openai` đọc.

    Một số backend vLLM phát nội dung suy luận qua sự kiện `response.reasoning_text.delta`,
    trong khi `langchain-openai` chỉ gom `response.reasoning_summary_text.delta`. Hàm này
    đồng bộ tên sự kiện để không thất thoát dữ liệu suy luận vào `content_blocks`, đồng thời
    hỗ trợ cả async iterator không triển khai context manager.
    """

    async def _iter_events(source: Any) -> AsyncIterator[Any]:
        async for event in source:
            if getattr(event, "type", None) == "response.reasoning_text.delta":
                yield ResponseReasoningSummaryTextDeltaEvent.model_construct(
                    type="response.reasoning_summary_text.delta",
                    delta=getattr(event, "delta", ""),
                    item_id=getattr(event, "item_id", "rs_0"),
                    output_index=getattr(event, "output_index", 0),
                    sequence_number=getattr(event, "sequence_number", 0),
                    summary_index=getattr(event, "content_index", 0),
                )
            else:
                yield event

    if isinstance(stream, AbstractAsyncContextManager):
        async with stream as active_stream:
            yield _iter_events(active_stream)
    else:
        yield _iter_events(stream)


def _guard_non_dict_tool_arguments(response: Any) -> Any:
    """Bọc tạm `function_call.arguments` không phải JSON object trước khi `langchain-openai` parse."""
    output_items = getattr(response, "output", None)
    if not output_items:
        return response

    updated_items: list[Any] = []
    changed = False
    for item in output_items:
        raw_arguments = getattr(item, "arguments", None)
        if getattr(item, "type", None) == "function_call" and isinstance(raw_arguments, str):
            try:
                parsed_arguments = json.loads(raw_arguments, strict=False)
            except json.JSONDecodeError:
                updated_items.append(item)
                continue
            if not isinstance(parsed_arguments, dict):
                wrapped = json.dumps({NON_DICT_ARGS_KEY: raw_arguments}, ensure_ascii=False)
                updated_items.append(item.model_copy(update={"arguments": wrapped}))
                changed = True
                continue
        updated_items.append(item)

    return response.model_copy(update={"output": updated_items}) if changed else response


def adapt_openai_client(openai_client: Any) -> Any:
    """Bọc `AsyncOpenAI` sẵn có để tái sử dụng cho `init_chat_model`.

    Giữ nguyên cơ chế xác thực tùy chỉnh của client (header `apikey` thay vì Bearer token),
    chèn `normalize_vllm_stream` cho nhánh streaming, bọc tạm `function_call.arguments` không
    phải JSON object và tương thích với client giả lập không có `with_raw_response`.
    """
    original_responses = openai_client.responses

    async def _create(**kwargs: Any) -> Any:
        result = await original_responses.create(**kwargs)
        if kwargs.get("stream"):
            return normalize_vllm_stream(result)
        return _guard_non_dict_tool_arguments(result)

    async def _raw_create(**kwargs: Any) -> Any:
        if hasattr(original_responses, "with_raw_response") and not kwargs.get("stream"):
            raw_response = await original_responses.with_raw_response.create(**kwargs)
            return SimpleNamespace(
                parse=lambda: _guard_non_dict_tool_arguments(raw_response.parse()),
                headers=raw_response.headers,
            )
        parsed = await _create(**kwargs)
        return SimpleNamespace(parse=lambda: parsed, headers={})

    return SimpleNamespace(
        base_url=getattr(openai_client, "base_url", ""),
        responses=SimpleNamespace(
            create=_create,
            with_raw_response=SimpleNamespace(create=_raw_create),
        ),
    )


def build_chat_model(
    openai_client: Any,
    model_name: str,
    options: RequestOptions,
    structured_tools: Sequence[BaseTool],
) -> Any:
    """Khởi tạo chat model LangChain dùng Responses API và gắn danh sách `BaseTool`."""
    adapted_client = adapt_openai_client(openai_client)
    # Bắt buộc truyền cả `root_async_client` và `async_client` vì `BaseChatOpenAI.validate_environment`
    # sẽ khởi tạo lại `AsyncOpenAI` mặc định và ghi đè `root_async_client` nếu `async_client` rỗng.
    model = init_chat_model(
        model_provider="openai",
        root_async_client=adapted_client,
        async_client=adapted_client,
        use_responses_api=True,
        output_version="responses/v1",
        **build_responses_params(model_name=model_name, options=options),
    )
    return model.bind_tools(list(structured_tools)) if structured_tools else model
