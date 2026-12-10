"""Đồ thị trạng thái LangGraph (`StateGraph`) điều phối vòng suy luận, gọi tool và verify."""

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from openai import APIStatusError
from opentelemetry import trace
from opentelemetry.context import Context

from .model import ContextLengthExceededError, RequestOptions, is_context_length_error
from .tool import build_tool_messages, execute_tool_calls, extract_final_agent_forward
from .utils import (
    FunctionCall,
    apply_terminology_hint,
    extract_response_metadata,
    finish_reason_from_response,
    process_responses_stream,
    responses_to_message,
    set_generation_request_attributes,
    set_generation_response_attributes,
    to_jsonable,
    to_model_messages,
)

# Mỗi lượt gọi tool tiêu tốn 2 bước (`call_model` và `execute_tools`); giới hạn 50 cho phép tối
# đa 24 vòng gọi tool liên tiếp trước khi ngắt bằng `GraphRecursionError`.
DEFAULT_RECURSION_LIMIT = 50

_VERIFIED_OK_TEXT = "câu trả lời chính xác"
_REVISED_ANSWER_PREFIX = "Câu trả lời đã sửa lại:"


class AgentState(TypedDict):
    """Trạng thái tuần tự truyền qua các node trong suốt một request."""

    messages: list[dict[str, Any]]
    new_messages: list[dict[str, Any]]
    pending_tool_calls: list[FunctionCall]
    verified_answer: str
    should_stop: bool
    step_logs: list[str]


@dataclass
class AgentContext:
    """Phụ thuộc tĩnh theo phạm vi một request, inject vào từng node qua `Runtime[AgentContext]`."""

    model: Any
    model_name: str
    api_base: str
    options: RequestOptions
    base_system_message: str
    tool_defines_json: str
    structured_tools: Mapping[str, BaseTool]
    request_meta: dict[str, Any]
    parent_span_context: Context | None
    user_question: str
    use_model_stream: bool
    emit_stream_events: bool
    verify_prompt: str
    abbreviations: Mapping[str, str]
    postprocess_func: Callable[[str], str]
    build_announcement_prefix: Callable[[Any], str]
    tracer: trace.Tracer
    logger: logging.Logger
    stream_writer: Callable[[dict[str, Any]], None] | None = None

    def emit_remote_chunk(self, chunk_text: str) -> None:
        """Chuyển tiếp token streaming từ remote agent A2A sang luồng sự kiện `custom`."""
        if self.stream_writer is not None:
            self.stream_writer({"type": "token", "content": chunk_text})


def _format_assistant_for_history(
    message: dict[str, Any],
    reasoning_content: str,
) -> dict[str, Any]:
    """Gắn khối `<think>...</think>` cho bản lưu ngữ cảnh LLM khi lượt trả lời có suy luận."""
    if reasoning_content.strip():
        return {
            **message,
            "content": f"<think>\n{reasoning_content}\n</think>\n\n{message['content']}",
        }
    return message


async def _call_model_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Cập nhật gợi ý thuật ngữ, gọi LLM (stream hoặc non-stream) và ghi nhận span OTel."""
    context = runtime.context
    step_started_at = time.perf_counter()

    messages = list(state["messages"])
    if messages and messages[0].get("role") == "system" and context.abbreviations:
        messages[0] = dict(messages[0])
        apply_terminology_hint(messages, context.base_system_message, context.abbreviations)

    serialized_messages = to_jsonable(messages)
    model_messages = to_model_messages(serialized_messages)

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
            serialized_messages=serialized_messages,
            user_question=context.user_question,
            meta=context.request_meta,
        )

        request_started_at = time.perf_counter()
        try:
            if context.use_model_stream:
                request_started_wall = time.time()
                writer = runtime.stream_writer if context.emit_stream_events else None
                (
                    reasoning_content,
                    message,
                    first_response_time,
                    end_response_time,
                    stream_meta,
                ) = await process_responses_stream(
                    context.model.astream(model_messages),
                    postprocess_func=context.postprocess_func,
                    on_text=(
                        (lambda delta: writer({"type": "token", "content": delta}))
                        if writer is not None
                        else None
                    ),
                    on_reasoning=(
                        (lambda delta: writer({"type": "reasoning", "content": delta}))
                        if writer is not None
                        else None
                    ),
                )
                tool_calls = message["tool_calls"]
                finish_reason = stream_meta["finish_reason"]
                response_id = stream_meta["response_id"]
                response_model = stream_meta["model"]
                usage_tokens: tuple[int, int, int] | None = (
                    stream_meta["input_tokens"],
                    stream_meta["output_tokens"],
                    stream_meta["total_tokens"],
                )
                first_token_wall = (
                    request_started_wall + (first_response_time - request_started_at)
                    if first_response_time is not None
                    else None
                )
            else:
                response = await context.model.ainvoke(model_messages)
                first_response_time = end_response_time = time.perf_counter()
                reasoning_content, content, tool_calls = responses_to_message(
                    response, context.postprocess_func
                )
                message = {"role": "assistant", "content": content, "tool_calls": tool_calls}
                finish_reason = finish_reason_from_response(response, bool(tool_calls))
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
            message=message,
            usage_tokens=usage_tokens,
            first_token_wall=first_token_wall,
        )

    if finish_reason == "length":
        raise ContextLengthExceededError()

    updated_messages = [*messages, _format_assistant_for_history(message, reasoning_content)]
    updated_new_messages = [*state["new_messages"], message]
    updated_step_logs = list(state["step_logs"])
    if not context.emit_stream_events:
        first_token_at = (
            first_response_time if first_response_time is not None else end_response_time
        )
        updated_step_logs.append(f"Phản hồi từ LLM: {time.perf_counter() - step_started_at:.4f}s")
        if context.logger.isEnabledFor(logging.DEBUG):
            context.logger.debug(
                f"\n\tBắt đầu phản hồi: {first_token_at - request_started_at:.4f}s"
                f"\n\tTổng thời gian: {end_response_time - request_started_at:.4f}s"
                f"\n\tTemperature: {context.options.temperature}"
                f"\n\tReasoning effort: {context.options.reasoning_effort}"
                f"\n\tMetadata: {context.request_meta}"
                f"\n\tTools: {context.tool_defines_json}"
                f"\n\tMessages: {json.dumps(to_jsonable(updated_messages), ensure_ascii=False)}"
            )

    return {
        "messages": updated_messages,
        "new_messages": updated_new_messages,
        "pending_tool_calls": tool_calls,
        "step_logs": updated_step_logs,
    }


async def _execute_tools_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Chạy song song `pending_tool_calls`, phát sự kiện stream và xử lý chuyển tiếp A2A."""
    context = runtime.context
    tool_calls = state["pending_tool_calls"]
    writer = runtime.stream_writer if context.emit_stream_events else None

    if writer is not None:
        context.stream_writer = writer
        writer({"type": "tool_start", "tools": [tool_call.function.name for tool_call in tool_calls]})
    try:
        results = await execute_tool_calls(
            tool_calls,
            context.structured_tools,
            context.request_meta,
            context.parent_span_context,
            context.tracer,
        )
    finally:
        context.stream_writer = None

    messages = list(state["messages"])
    new_messages = list(state["new_messages"])
    step_logs = list(state["step_logs"])
    should_stop = False

    for result in results:
        llm_message, client_message = build_tool_messages(result)
        messages.append(llm_message)
        new_messages.append(client_message)

        if writer is None:
            step_logs.append(
                f'Gọi tool "{result.name}" với tham số {result.formatted_arguments}: '
                f"{result.elapsed_seconds:.4f}s"
            )
        else:
            writer({"type": "tool_result", "name": result.name, "result": result.content})

        forwarded = extract_final_agent_forward(result, context.build_announcement_prefix)
        if forwarded is not None:
            assistant_message = {"role": "assistant", "content": forwarded, "tool_calls": []}
            new_messages.append(assistant_message)
            messages.append(dict(assistant_message))
            if writer is None:
                if context.logger.isEnabledFor(logging.DEBUG):
                    context.logger.debug(
                        "\n\tForward trực tiếp kết quả từ remote agent cho người dùng."
                        f"\n\tMessages: {json.dumps(to_jsonable(messages), ensure_ascii=False)}"
                    )
                step_logs.append("Forward trực tiếp kết quả từ remote agent cho người dùng.")
            should_stop = True
            break

    return {
        "messages": messages,
        "new_messages": new_messages,
        "pending_tool_calls": [],
        "should_stop": should_stop,
        "step_logs": step_logs,
    }


def _verify_answer_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Đối chiếu câu trả lời cuối với `verify_prompt` ở chế độ không stream."""
    verify_prompt = runtime.context.verify_prompt
    messages = list(state["messages"])
    new_messages = list(state["new_messages"])
    verified_answer = state["verified_answer"]
    message_content = messages[-1]["content"]

    if not verified_answer:
        messages[-1] = {"role": "system", "content": verify_prompt.format(answer=message_content)}
        return {"messages": messages, "verified_answer": message_content, "should_stop": False}

    stripped = message_content.strip()
    if stripped.strip(".").lower() == _VERIFIED_OK_TEXT:
        messages[-1] = {**messages[-1], "content": verified_answer}
        new_messages[-1] = {**new_messages[-1], "content": verified_answer}
        return {"messages": messages, "new_messages": new_messages, "should_stop": True}

    if stripped.startswith(_REVISED_ANSWER_PREFIX):
        revised = stripped.removeprefix(_REVISED_ANSWER_PREFIX).strip()
        if revised == verified_answer:
            messages[-1] = {"role": "assistant", "content": verified_answer, "tool_calls": []}
            return {"messages": messages, "should_stop": True}
        messages[-1] = {"role": "system", "content": verify_prompt.format(answer=revised)}
        return {"messages": messages, "verified_answer": revised, "should_stop": False}

    messages[-1] = {"role": "system", "content": "Hãy trả lời đúng định dạng"}
    return {"messages": messages, "should_stop": False}


def _route_after_model(
    state: AgentState,
    runtime: Runtime[AgentContext],
) -> Literal["execute_tools", "verify_answer", "__end__"]:
    """Chọn nhánh sau `call_model`: thực thi tool, kiểm chứng câu trả lời hoặc kết thúc."""
    if state["pending_tool_calls"]:
        return "execute_tools"
    if not runtime.context.use_model_stream and runtime.context.verify_prompt:
        return "verify_answer"
    return END


def _route_continue_or_end(state: AgentState) -> Literal["call_model", "__end__"]:
    """Kết thúc đồ thị khi `should_stop` được bật; ngược lại quay về `call_model`."""
    return END if state["should_stop"] else "call_model"


def build_agent_graph() -> Any:
    """Biên dịch đồ thị `StateGraph` dùng chung cho cả `Agent.invoke` và `Agent.stream_invoke`."""
    builder = StateGraph(state_schema=AgentState, context_schema=AgentContext)
    builder.add_node("call_model", _call_model_node)
    builder.add_node("execute_tools", _execute_tools_node)
    builder.add_node("verify_answer", _verify_answer_node)

    builder.add_edge(START, "call_model")
    builder.add_conditional_edges(
        "call_model",
        _route_after_model,
        {
            "execute_tools": "execute_tools",
            "verify_answer": "verify_answer",
            END: END,
        },
    )
    builder.add_conditional_edges(
        "execute_tools",
        _route_continue_or_end,
        {"call_model": "call_model", END: END},
    )
    builder.add_conditional_edges(
        "verify_answer",
        _route_continue_or_end,
        {"call_model": "call_model", END: END},
    )
    return builder.compile()
