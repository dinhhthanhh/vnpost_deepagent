import time
from collections.abc import Callable
from typing import Any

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


class ResponseToolAggregator:
    """Bộ gom tool call từ stream của `/responses`.

    Tool call tới qua 2 loại event rời rạc: `response.output_item.added` (id, tên)
    rồi nhiều `response.function_call_arguments.delta` (nối dần chuỗi arguments).
    Gom theo `output_index` — khoá duy nhất định danh tool call trong stream này.
    """

    def __init__(self) -> None:
        self._calls: dict[int, FunctionCall] = {}

    def add_item(self, output_index: int, item: Any) -> None:
        self._calls[output_index] = FunctionCall(
            id=item.call_id or item.id,
            function=FunctionCallFunction(name=item.name, arguments=item.arguments or ""),
        )

    def add_arguments_delta(self, output_index: int, delta: str) -> None:
        call = self._calls.get(output_index)
        if call is None:
            # Gateway nhiều khi gửi delta arguments trước event added; tạo chỗ trống
            # để không mất dữ liệu, tên sẽ được điền khi event added tới sau.
            call = FunctionCall(id="", function=FunctionCallFunction(name=""))
            self._calls[output_index] = call
        call.function.arguments += delta

    def aggregate(self) -> list[FunctionCall]:
        return list(self._calls.values())


def to_responses_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chuyển lịch sử hội thoại dạng chat/completions sang `input` của `/responses`.

    `/responses` không có `role: "tool"`; tool call và tool result đều là item có
    kiểu. Giữ `messages` ở shape chat/completions trong suốt vòng lặp agent (nhiều
    chỗ đọc `messages[0]["role"]`, và OTel cần shape này) — chuyển đổi tại chỗ
    gọi API.

    Args:
        messages: Lịch sử hội thoại, phần tử có `role` và `content`.

    Returns:
        list[dict]: Các item `message` / `function_call` / `function_call_output`.
    """
    items: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": msg.get("tool_call_id", ""),
                    "output": msg.get("content", ""),
                }
            )
            continue

        items.append({"role": role, "content": msg.get("content", "") or ""})

        # Assistant turn có tool call: mỗi tool call là một item riêng, không gộp
        # vào message (đây là khác biệt cấu trúc chính giữa hai API).
        # Lịch sử từ client gửi lại chứa tool_calls là dict (đã qua JSON round-trip
        # bằng `to_jsonable`); trong cùng turn là object FunctionCall — chấp nhận
        # cả hai shape.
        for tool_call in msg.get("tool_calls") or []:
            if isinstance(tool_call, dict):
                function = tool_call.get("function") or {}
                call_id = tool_call.get("id", "")
                name = function.get("name", "")
                arguments = function.get("arguments") or ""
            else:
                call_id = tool_call.id
                name = tool_call.function.name
                arguments = tool_call.function.arguments or ""
            items.append(
                {
                    "type": "function_call",
                    "call_id": call_id,
                    "name": name,
                    "arguments": arguments,
                }
            )
    return items


def to_responses_tools(tool_defines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Định nghĩa tool cho `/responses`.

    `Tool.tool_define` đã ở sẵn shape của `/responses` (`name`/`description`/
    `parameters` phẳng trên item, khác chat/completions vốn bọc trong `function`).
    Hàm này giữ ranh giới gọi API rõ ràng: nếu sau này đổi lại shape tool thì chỉ
    sửa ở đây.
    """
    return list(tool_defines)


# `/responses` không có `finish_reason`; chuẩn hoá về giá trị tương đương
# chat/completions để các call site kiểm tra `"length"` không phải sửa.
_FINISH_STOP = "stop"
_FINISH_TOOL_CALLS = "tool_calls"
_FINISH_LENGTH = "length"


def finish_reason_from_response(response: Any, has_tool_calls: bool) -> str:
    if response is not None and response.status == "incomplete":
        details = response.incomplete_details
        if details and details.reason == _INCOMPLETE_MAX_OUTPUT:
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP


async def process_responses_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    print_output: bool = False,
) -> tuple[str, dict[str, Any], float, float, dict[str, Any]]:
    """Đọc stream SSE của `/responses` và gom nội dung, reasoning, tool call.

    `/responses` stream là protocol event có kiểu thay vì `choices[0].delta`:
    mỗi loại thông tin một `event.type` riêng và xen kẽ nhau theo thứ tự phát ra.
    """
    message_content = ""
    reasoning_content = ""
    first_response_time: float = None
    response_id = ""
    response_model = ""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    finish_reason = _FINISH_STOP

    aggregator = ResponseToolAggregator()
    final_response = None

    async for event in stream:
        event_type = event.type

        if event_type == "response.created":
            response_id = event.response.id
            response_model = event.response.model

        elif event_type in (
            "response.output_text.delta",
            "response.reasoning_summary_text.delta",
            "response.reasoning_text.delta",
        ):
            if first_response_time is None:
                first_response_time = time.perf_counter()

            # Gateway có thể chỉ bật một trong hai loại reasoning event; gộp chung
            # để không phụ thuộc vào việc server bật summary hay raw text.
            if event_type == "response.output_text.delta":
                if print_output:
                    print(event.delta, end="", flush=True)
                message_content += event.delta
            else:
                reasoning_content += event.delta

        elif event_type == "response.output_item.added":
            if event.item.type == "function_call":
                aggregator.add_item(event.output_index, event.item)

        elif event_type == "response.function_call_arguments.delta":
            aggregator.add_arguments_delta(event.output_index, event.delta)

        elif event_type in ("response.completed", "response.incomplete"):
            final_response = event.response
            response_id = final_response.id or response_id
            response_model = final_response.model or response_model
            if final_response.usage:
                input_tokens = final_response.usage.input_tokens or 0
                output_tokens = final_response.usage.output_tokens or 0
                total_tokens = final_response.usage.total_tokens or 0

    message_content = postprocess_func(message_content)
    tool_calls = aggregator.aggregate()
    finish_reason = finish_reason_from_response(final_response, bool(tool_calls))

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
    """Tách text, reasoning và tool call từ response không stream của `/responses`.

    `output` là list item có kiểu; `reasoning` và `function_call` nằm chung danh
    sách với `message` nên phải lọc theo `type` thay vì đọc thuộc tính cố định.

    Returns:
        tuple: (reasoning_content, message_content, tool_calls).
    """
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[FunctionCall] = []

    for item in response.output or []:
        if item.type == "function_call":
            tool_calls.append(
                FunctionCall(
                    id=item.call_id or item.id,
                    function=FunctionCallFunction(
                        name=item.name, arguments=item.arguments or ""
                    ),
                )
            )
        elif item.type == "reasoning":
            for part in item.content or []:
                if part.text:
                    reasoning_parts.append(part.text)
        elif item.type == "message":
            for part in item.content or []:
                if getattr(part, "text", None):
                    text_parts.append(part.text)

    content = postprocess_func("".join(text_parts).strip())
    return "".join(reasoning_parts), content, tool_calls
