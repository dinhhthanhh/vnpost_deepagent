"""Định nghĩa `Tool`, chuyển đổi `StructuredTool` (`content_and_artifact`) và thực thi song song."""

import asyncio
import inspect
import json
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from opentelemetry import trace
from opentelemetry.context import Context
from otel_helpers import set_request_attributes

_TOOL_ERROR_MESSAGE = "Đã xảy ra lỗi khi gọi tool"


def unpack_tool_output(raw_output: Any) -> tuple[str, Any]:
    """Tách kết quả tool thành cặp `(content, artifact)` theo quy ước `content_and_artifact`.

    Hỗ trợ 2 định dạng JSON của MCP server, remote agent A2A và local tool:
    - `{"result": ...}`: mở bọc giá trị `result` thành chuỗi JSON cho `ToolMessage.content`.
    - `{"result": ..., "additional_data": ...}`: đưa `result` vào `ToolMessage.content` (gửi
      cho LLM) và tách `additional_data` sang `ToolMessage.artifact` (dùng cho UI / A2A).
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
    """Lớp bọc đồng nhất giữa công cụ MCP, tool `call_agent` của A2A và hàm Python `@tool`."""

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
        """Tạo `Tool` từ `BaseTool` (`@tool`) hoặc hàm Python thường và cache `StructuredTool`."""
        base_tool = tool_source if isinstance(tool_source, BaseTool) else tool(tool_source)
        function_schema = convert_to_openai_tool(base_tool)["function"]
        instance = cls(
            tool_name=base_tool.name,
            tool_define={"type": "function", **function_schema},
            call_tool_function=lambda arguments, meta=None: base_tool.ainvoke(arguments),
        )
        if base_tool.response_format == "content_and_artifact":
            instance._structured_tool = base_tool
        else:

            async def _run_local(**kwargs: Any) -> tuple[str, Any]:
                return unpack_tool_output(await base_tool.ainvoke(kwargs))

            instance._structured_tool = StructuredTool.from_function(
                coroutine=_run_local,
                name=base_tool.name,
                description=base_tool.description or "",
                args_schema=base_tool.args_schema,
                response_format="content_and_artifact",
            )
        return instance

    def to_structured_tool(self, meta: dict[str, Any] | None = None) -> BaseTool:
        """Trả về `StructuredTool` chuẩn LangChain (`content_and_artifact`) gắn `meta` request."""
        if self._structured_tool is not None:
            return self._structured_tool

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
        """Thực thi trực tiếp `call_tool_function`."""
        return self.call_tool_function(*args, **kwargs)


async def _execute_one(
    is_valid: bool,
    call: Mapping[str, Any],
    structured_tools: Mapping[str, BaseTool],
    meta: dict[str, Any],
    parent_span_context: Context | None,
    tracer: trace.Tracer,
) -> tuple[ToolMessage, str, float]:
    """Thực thi một `ToolCall` / `InvalidToolCall` và trả về `(ToolMessage, args_str, elapsed)`."""
    started_at = time.perf_counter()
    call_id = str(call.get("id") or "")
    name = str(call.get("name") or "")
    raw_arguments = call.get("args")
    artifact: Any = None

    if not is_valid:
        formatted_args = str(raw_arguments or "")
        content = f"Argument không hợp lệ: {formatted_args}"
    else:
        formatted_args = json.dumps(raw_arguments, ensure_ascii=False)
        structured_tool = structured_tools.get(name)
        if structured_tool is None:
            content = f"Tool {name} không tồn tại"
        else:
            # Riêng `call_agent` không bọc span `call-tool` vì `CustomA2AClient` tự tạo span `invoke_agent`.
            span_scope = (
                nullcontext()
                if name == "call_agent"
                else tracer.start_as_current_span(f"call-tool {name}", context=parent_span_context)
            )
            with span_scope as span:
                if span is not None:
                    span.set_attribute("gen_ai.operation.name", "execute_tool")
                    span.set_attribute("gen_ai.tool.name", name)
                    span.set_attribute("gen_ai.tool.call.arguments", formatted_args)
                    set_request_attributes(span, meta)
                try:
                    tool_message = await structured_tool.ainvoke(
                        {"name": name, "args": raw_arguments, "id": call_id, "type": "tool_call"}
                    )
                    content, artifact = str(tool_message.content), tool_message.artifact
                except Exception:
                    content = _TOOL_ERROR_MESSAGE
                    if span is not None:
                        span.set_status(trace.Status(trace.StatusCode.ERROR, "Tool execution failed"))
                if span is not None:
                    span.set_attribute("gen_ai.tool.call.result", content)

    return (
        ToolMessage(content=content, tool_call_id=call_id, name=name, artifact=artifact),
        formatted_args,
        time.perf_counter() - started_at,
    )


async def execute_tool_calls(
    calls: Sequence[tuple[bool, Mapping[str, Any]]],
    structured_tools: Mapping[str, BaseTool],
    meta: dict[str, Any],
    parent_span_context: Context | None,
    tracer: trace.Tracer,
) -> list[tuple[ToolMessage, str, float]]:
    """Chạy song song các tool call trong cùng lượt LLM và giữ đúng thứ tự ban đầu."""
    return list(
        await asyncio.gather(
            *(
                _execute_one(is_valid, call, structured_tools, meta, parent_span_context, tracer)
                for is_valid, call in calls
            )
        )
    )


def extract_final_agent_forward(
    is_valid: bool,
    call: Mapping[str, Any],
    tool_message: ToolMessage,
    build_announcement_prefix: Callable[[Any], str],
) -> str | None:
    """Trả về nội dung forward thẳng cho người dùng khi `call_agent` đặt `is_final_answer=True`."""
    arguments = call.get("args")
    if (
        not is_valid
        or tool_message.name != "call_agent"
        or not isinstance(arguments, dict)
        or not arguments.get("is_final_answer")
    ):
        return None

    prefix = build_announcement_prefix(tool_message.artifact)
    text = str(tool_message.content)
    return text.removeprefix(prefix) if prefix else text
