"""Đồ thị trạng thái LangGraph (`StateGraph`) dùng `AnyMessage` native với reducer `add_messages`."""

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from openai import APIStatusError
from opentelemetry import trace
from opentelemetry.context import Context

from .model import ContextLengthExceededError, RequestOptions, is_context_length_error
from .tool import execute_tool_calls, extract_final_agent_forward
from .utils import (
    build_llm_messages,
    consume_model_stream,
    extract_reasoning_text,
    extract_response_metadata,
    finish_reason_from_response,
    iter_ai_tool_calls,
    message_to_dict,
    messages_to_dicts,
    normalize_ai_message,
    set_generation_request_attributes,
    set_generation_response_attributes,
)

# Mỗi lượt gọi tool tiêu tốn 2 bước (`call_model` và `execute_tools`); giới hạn 50 cho phép tối
# đa 24 vòng gọi tool liên tiếp trước khi ngắt bằng `GraphRecursionError`.
DEFAULT_RECURSION_LIMIT = 50


class AgentState(TypedDict):
    """Trạng thái `BaseMessage` native được LangGraph nối tự động qua `add_messages`."""

    messages: Annotated[list[AnyMessage], add_messages]


@dataclass
class AgentContext:
    """Phụ thuộc tĩnh và buffer log theo phạm vi một request, inject qua `Runtime[AgentContext]`."""

    model: Any
    model_name: str
    api_base: str
    options: RequestOptions
    base_system_message: str
    tool_defines_json: str
    structured_tools: Mapping[str, BaseTool]
    request_meta: dict[str, Any]
    parent_span_context: Context | None
    user_question: Any
    use_model_stream: bool
    emit_stream_events: bool
    abbreviations: Mapping[str, str]
    postprocess_func: Callable[[str], str]
    build_announcement_prefix: Callable[[Any], str]
    tracer: trace.Tracer
    logger: logging.Logger
    step_logs: list[str] = field(default_factory=list)
    stream_writer: Callable[[dict[str, Any]], None] | None = None

    def emit_remote_chunk(self, chunk_text: str) -> None:
        """Chuyển tiếp token streaming từ remote agent A2A sang luồng sự kiện `custom`."""
        if self.stream_writer is not None:
            self.stream_writer({"type": "token", "content": chunk_text})


async def _call_model_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Dựng ngữ cảnh LLM (kèm thuật ngữ và `<think>`), gọi model và ghi nhận span OTel."""
    context = runtime.context
    step_started_at = time.perf_counter()
    llm_messages = build_llm_messages(state["messages"], context.base_system_message, context.abbreviations)
    serialized_input = messages_to_dicts(llm_messages)

    with context.tracer.start_as_current_span(
        "generate-response", context=context.parent_span_context
    ) as span:
        set_generation_request_attributes(
            span,
            model_name=context.model_name,
            api_base=context.api_base,
            options=context.options,
            is_streaming=context.use_model_stream,
            tool_defines_json=context.tool_defines_json,
            serialized_messages=serialized_input,
            user_question=context.user_question,
            meta=context.request_meta,
        )

        request_started_at = time.perf_counter()
        try:
            if context.use_model_stream:
                request_started_wall = time.time()
                writer = runtime.stream_writer if context.emit_stream_events else None
                (
                    ai_message,
                    reasoning_content,
                    first_response_time,
                    end_response_time,
                    response_id,
                    response_model,
                    finish_reason,
                    usage_tokens,
                ) = await consume_model_stream(
                    context.model.astream(llm_messages),
                    context.postprocess_func,
                    on_text=(lambda delta: writer({"type": "token", "content": delta})) if writer else None,
                    on_reasoning=(lambda delta: writer({"type": "reasoning", "content": delta})) if writer else None,
                )
                first_token_wall = (
                    request_started_wall + (first_response_time - request_started_at)
                    if first_response_time is not None
                    else None
                )
            else:
                response = await context.model.ainvoke(llm_messages)
                first_response_time = end_response_time = time.perf_counter()
                reasoning_content = extract_reasoning_text(response.content_blocks)
                ai_message = normalize_ai_message(
                    response, context.postprocess_func, reasoning_override=reasoning_content
                )
                has_calls = bool(ai_message.tool_calls or ai_message.invalid_tool_calls)
                finish_reason = finish_reason_from_response(response, has_calls)
                response_id, response_model, usage_tokens = extract_response_metadata(response)
                first_token_wall = None
        except APIStatusError as error:
            if is_context_length_error(error):
                if context.emit_stream_events:
                    span.set_status(trace.Status(trace.StatusCode.ERROR, "Context length exceeded"))
                raise ContextLengthExceededError() from error
            raise

        set_generation_response_attributes(
            span,
            response_id=response_id,
            response_model=response_model,
            finish_reason=finish_reason,
            reasoning_content=reasoning_content,
            ai_message=ai_message,
            usage_tokens=usage_tokens,
            first_token_wall=first_token_wall,
        )

    if finish_reason == "length":
        raise ContextLengthExceededError()

    if not context.emit_stream_events:
        first_token_at = first_response_time if first_response_time is not None else end_response_time
        context.step_logs.append(f"Phản hồi từ LLM: {time.perf_counter() - step_started_at:.4f}s")
        if context.logger.isEnabledFor(logging.DEBUG):
            assistant_for_log = build_llm_messages([ai_message], "", {})[0]
            debug_messages = [*serialized_input, message_to_dict(assistant_for_log)]
            context.logger.debug(
                f"\n\tBắt đầu phản hồi: {first_token_at - request_started_at:.4f}s"
                f"\n\tTổng thời gian: {end_response_time - request_started_at:.4f}s"
                f"\n\tTemperature: {context.options.temperature}"
                f"\n\tReasoning effort: {context.options.reasoning_effort}"
                f"\n\tMetadata: {context.request_meta}"
                f"\n\tTools: {context.tool_defines_json}"
                f"\n\tMessages: {json.dumps(debug_messages, ensure_ascii=False)}"
            )

    return {"messages": [ai_message]}


async def _execute_tools_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Chạy song song mọi `tool_calls` và `invalid_tool_calls`, phát SSE và chuyển tiếp A2A."""
    context = runtime.context
    last_message = state["messages"][-1]
    assert isinstance(last_message, AIMessage)
    calls = iter_ai_tool_calls(last_message)
    writer = runtime.stream_writer if context.emit_stream_events else None

    if writer is not None:
        context.stream_writer = writer
        writer({"type": "tool_start", "tools": [str(call.get("name") or "") for _, call in calls]})
    try:
        results = await execute_tool_calls(
            calls,
            context.structured_tools,
            context.request_meta,
            context.parent_span_context,
            context.tracer,
        )
    finally:
        context.stream_writer = None

    output_messages: list[AnyMessage] = []
    for (is_valid, call), (tool_message, formatted_args, elapsed_seconds) in zip(calls, results):
        output_messages.append(tool_message)
        if writer is None:
            context.step_logs.append(
                f'Gọi tool "{tool_message.name}" với tham số {formatted_args}: {elapsed_seconds:.4f}s'
            )
        else:
            writer({"type": "tool_result", "name": tool_message.name, "result": str(tool_message.content)})

        forwarded = extract_final_agent_forward(is_valid, call, tool_message, context.build_announcement_prefix)
        if forwarded is not None:
            output_messages.append(AIMessage(content=forwarded))
            if writer is None:
                context.step_logs.append("Forward trực tiếp kết quả từ remote agent cho người dùng.")
            break

    return {"messages": output_messages}


def _route_after_model(state: AgentState) -> Literal["execute_tools", "__end__"]:
    """Chuyển sang `execute_tools` khi lượt `AIMessage` cuối có `tool_calls` hoặc `invalid_tool_calls`."""
    last_message = state["messages"][-1]
    if isinstance(last_message, AIMessage) and (last_message.tool_calls or last_message.invalid_tool_calls):
        return "execute_tools"
    return END


def _route_after_tools(state: AgentState) -> Literal["call_model", "__end__"]:
    """Kết thúc ngay nếu `execute_tools` đã nối câu trả lời cuối (`is_final_answer=True`)."""
    return END if isinstance(state["messages"][-1], AIMessage) else "call_model"


def build_agent_graph() -> Any:
    """Biên dịch đồ thị `StateGraph` dùng chung cho cả `Agent.invoke` và `Agent.stream_invoke`."""
    builder = StateGraph(state_schema=AgentState, context_schema=AgentContext)
    builder.add_node("call_model", _call_model_node)
    builder.add_node("execute_tools", _execute_tools_node)

    builder.add_edge(START, "call_model")
    builder.add_conditional_edges("call_model", _route_after_model, {"execute_tools": "execute_tools", END: END})
    builder.add_conditional_edges("execute_tools", _route_after_tools, {"call_model": "call_model", END: END})
    return builder.compile()
