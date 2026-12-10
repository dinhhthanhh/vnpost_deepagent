"""Định nghĩa công cụ `Tool`, chuyển đổi `StructuredTool` và thực thi song song tool call."""

import asyncio
import inspect
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from opentelemetry import trace
from opentelemetry.context import Context
from otel_helpers import set_request_attributes

from .utils import FunctionCall, normalize_tool_name

_TOOL_ERROR_MESSAGE = "Đã xảy ra lỗi khi gọi tool"


def unpack_tool_output(raw_output: Any) -> tuple[str, Any]:
    """Tách kết quả tool thành cặp `(content, artifact)` theo quy ước `content_and_artifact`.

    Hỗ trợ 2 định dạng JSON của MCP server và remote agent A2A:
    - `{"result": ...}`: mở bọc giá trị `result` thành chuỗi JSON cho `ToolMessage.content`,
      `artifact` bằng `None`.
    - `{"result": ..., "additional_data": ...}`: đưa `result` vào `ToolMessage.content` (gửi
      cho LLM) và tách `additional_data` sang `ToolMessage.artifact` (dùng cho UI / A2A để
      tránh tiêu tốn token ngữ cảnh).
    Các đầu ra khác được giữ nguyên dạng chuỗi `str(raw_output)` với `artifact = None`.
    """
    content = str(raw_output)
    if isinstance(raw_output, dict):
        parsed: Any = raw_output
    else:
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError, ValueError):
            return content, None

    if isinstance(parsed, dict):
        keys = set(parsed.keys())
        if keys == {"result", "additional_data"}:
            result_content = parsed["result"]
            formatted_content = (
                result_content
                if isinstance(result_content, str)
                else json.dumps(result_content, ensure_ascii=False, indent=2)
            )
            return formatted_content, parsed["additional_data"]
        if keys == {"result"}:
            return json.dumps(parsed["result"], ensure_ascii=False, indent=2), None

    return content, None


class Tool:
    """Đóng gói định nghĩa schema và hàm thực thi của một công cụ cung cấp cho LLM.

    Thống nhất giao diện giữa công cụ từ MCP server, công cụ `call_agent` của A2A client và
    hàm Python cục bộ gắn decorator `@tool`, đồng thời xuất sang `StructuredTool` khi gắn vào
    chat model và thực thi.

    Attributes:
        tool_name: Tên duy nhất của công cụ.
        tool_define: JSON Schema mô tả công cụ dùng cho LLM và ghi nhận OpenTelemetry.
        call_tool_function: Hàm thực thi logic của công cụ.
    """

    def __init__(
        self,
        tool_name: str,
        tool_define: dict[str, Any],
        call_tool_function: Callable[..., Any],
    ) -> None:
        self.tool_name = tool_name
        self.tool_define = tool_define
        self.call_tool_function = call_tool_function
        self._structured_tool: BaseTool | None = None

    @classmethod
    def from_function(cls, tool_source: BaseTool | Callable[..., Any]) -> "Tool":
        """Tạo `Tool` từ đối tượng `BaseTool` (decorator `@tool`) hoặc hàm Python thường."""
        base_tool = tool_source if isinstance(tool_source, BaseTool) else tool(tool_source)
        function_schema = convert_to_openai_tool(base_tool)["function"]
        instance = cls(
            tool_name=base_tool.name,
            tool_define={"type": "function", **function_schema},
            call_tool_function=lambda arguments, meta=None: base_tool.ainvoke(arguments),
        )
        instance._structured_tool = base_tool
        return instance

    def to_structured_tool(self, meta: dict[str, Any] | None = None) -> BaseTool:
        """Chuyển công cụ sang `StructuredTool` dùng cơ chế `content_and_artifact`.

        Args:
            meta: Metadata của request truyền kèm xuống MCP server hoặc remote agent A2A.
        """
        if self._structured_tool is not None:
            if self._structured_tool.response_format == "content_and_artifact":
                return self._structured_tool
            base_tool = self._structured_tool

            async def _run_local(**kwargs: Any) -> tuple[str, Any]:
                return unpack_tool_output(await base_tool.ainvoke(kwargs))

            return StructuredTool.from_function(
                coroutine=_run_local,
                name=base_tool.name,
                description=base_tool.description or "",
                args_schema=base_tool.args_schema,
                response_format="content_and_artifact",
            )

        schema = self.tool_define.get("function", self.tool_define)

        async def _arun(**kwargs: Any) -> tuple[str, Any]:
            result = self.call_tool_function(kwargs, meta=meta)
            if inspect.isawaitable(result):
                result = await result
            return unpack_tool_output(result)

        return StructuredTool.from_function(
            coroutine=_arun,
            name=self.tool_name,
            description=schema.get("description") or "",
            args_schema=schema.get("parameters") or {"type": "object", "properties": {}},
            response_format="content_and_artifact",
        )

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Thực thi trực tiếp `call_tool_function` cho các lời gọi công cụ độc lập."""
        return self.call_tool_function(*args, **kwargs)


@dataclass(frozen=True)
class ToolExecutionResult:
    """Kết quả sau khi kiểm tra tham số và thực thi một tool call."""

    tool_call_id: str
    name: str
    args: dict[str, Any] | None
    formatted_arguments: str
    content: str
    additional_data: Any
    elapsed_seconds: float


async def _invoke_structured_tool(
    structured_tool: BaseTool,
    tool_call_id: str,
    name: str,
    arguments: dict[str, Any],
) -> tuple[str, Any]:
    """Gọi `BaseTool.ainvoke` với payload `ToolCall` chuẩn để nhận `(content, artifact)`."""
    tool_message = await structured_tool.ainvoke(
        {"name": name, "args": arguments, "id": tool_call_id, "type": "tool_call"}
    )
    return str(tool_message.content), tool_message.artifact


async def execute_tool_call(
    tool_call: FunctionCall,
    structured_tools: Mapping[str, BaseTool],
    meta: dict[str, Any],
    parent_span_context: Context | None,
    tracer: trace.Tracer,
) -> ToolExecutionResult:
    """Kiểm tra tham số JSON object, ghi nhận span OTel và thực thi một tool call.

    Riêng tool `call_agent` không bọc thêm span `call-tool` vì `CustomA2AClient` đã tự tạo
    span `invoke_agent` gắn cùng trace cha.
    """
    started_at = time.perf_counter()
    name = normalize_tool_name(tool_call.function.name)
    raw_arguments = tool_call.function.arguments
    arguments: dict[str, Any] | None = None
    additional_data: Any = None

    try:
        parsed_arguments = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError, ValueError):
        content = f"Argument không hợp lệ: {raw_arguments}"
    else:
        if not isinstance(parsed_arguments, dict):
            content = f"Argument không hợp lệ: {raw_arguments}"
        elif name not in structured_tools:
            arguments = parsed_arguments
            content = f"Tool {name} không tồn tại"
        else:
            arguments = parsed_arguments
            structured_tool = structured_tools[name]
            if name == "call_agent":
                try:
                    content, additional_data = await _invoke_structured_tool(
                        structured_tool, tool_call.id, name, arguments
                    )
                except Exception:
                    content = _TOOL_ERROR_MESSAGE
            else:
                # Truyền explicit `context=parent_span_context` để span tool là sibling của
                # `generate-response` trong luồng A2A (khi current context rỗng).
                with tracer.start_as_current_span(
                    f"call-tool {name}", context=parent_span_context
                ) as span:
                    span.set_attribute("gen_ai.operation.name", "execute_tool")
                    span.set_attribute("gen_ai.tool.name", name)
                    span.set_attribute(
                        "gen_ai.tool.call.arguments",
                        json.dumps(arguments, ensure_ascii=False),
                    )
                    set_request_attributes(span, meta)
                    try:
                        content, additional_data = await _invoke_structured_tool(
                            structured_tool, tool_call.id, name, arguments
                        )
                    except Exception:
                        content = _TOOL_ERROR_MESSAGE
                        span.set_attribute("gen_ai.tool.call.result", content)
                        span.set_status(
                            trace.Status(trace.StatusCode.ERROR, "Tool execution failed")
                        )
                    else:
                        span.set_attribute("gen_ai.tool.call.result", content)

    formatted_arguments = (
        json.dumps(arguments, ensure_ascii=False) if arguments is not None else raw_arguments
    )
    return ToolExecutionResult(
        tool_call_id=tool_call.id,
        name=name,
        args=arguments,
        formatted_arguments=formatted_arguments,
        content=content,
        additional_data=additional_data,
        elapsed_seconds=time.perf_counter() - started_at,
    )


async def execute_tool_calls(
    tool_calls: Sequence[FunctionCall],
    structured_tools: Mapping[str, BaseTool],
    meta: dict[str, Any],
    parent_span_context: Context | None,
    tracer: trace.Tracer,
) -> list[ToolExecutionResult]:
    """Chạy song song các tool call độc lập trong cùng một lượt LLM và giữ nguyên thứ tự gốc."""
    return list(
        await asyncio.gather(
            *(
                execute_tool_call(tool_call, structured_tools, meta, parent_span_context, tracer)
                for tool_call in tool_calls
            )
        )
    )


def build_tool_messages(result: ToolExecutionResult) -> tuple[dict[str, Any], dict[str, Any]]:
    """Tạo cặp `(llm_message, client_message)` từ kết quả thực thi tool.

    `llm_message` chỉ giữ `content` đưa vào ngữ cảnh model; `client_message` đính kèm thêm
    `additional_data` (nếu có) phục vụ hiển thị UI hoặc agent gọi phía trên.
    """
    llm_message: dict[str, Any] = {
        "role": "tool",
        "tool_call_id": result.tool_call_id,
        "content": result.content,
    }
    client_message = dict(llm_message)
    if result.additional_data is not None:
        client_message["additional_data"] = result.additional_data
    return llm_message, client_message


def extract_final_agent_forward(
    result: ToolExecutionResult,
    build_announcement_prefix: Callable[[Any], str],
) -> str | None:
    """Trả về nội dung chuyển tiếp thẳng cho người dùng khi `call_agent` đặt `is_final_answer=True`.

    Phần announcement nội bộ (dùng để host LLM biết dữ liệu nào đã hiển thị cho người dùng ở
    các lượt chat sau) được gỡ bỏ khỏi bản trả trực tiếp.
    """
    if result.name != "call_agent" or result.args is None or not result.args.get("is_final_answer"):
        return None

    prefix = build_announcement_prefix(result.additional_data)
    return result.content.removeprefix(prefix) if prefix else result.content
