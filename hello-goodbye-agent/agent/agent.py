"""Lớp điều phối trung tâm `Agent` kết nối model LangChain, công cụ cục bộ, MCP và A2A."""

import asyncio
import json
import logging
import time
import traceback
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from a2a.types import AgentCard
from fastapi import FastAPI
from langchain_core.messages import AIMessageChunk
from langchain_core.tools import BaseTool
from openai import APIStatusError, AsyncOpenAI
from opentelemetry import trace
from opentelemetry.context import Context

from .a2a_client import CustomA2AClient
from .mcp_client import (
    MCPServerSpec,
    SSEMCPClient,
    STDIOMCPClient,
    StreamableHTTPMCPClient,
    create_mcp_client,
    load_mcp_servers_config,
    log_disabled_mcp_server,
    parse_mcp_servers_config,
)
from .model import (
    ContextLengthExceededError,
    RequestOptions,
    build_chat_model,
    is_context_length_error,
    parse_request_options,
)
from .servers import build_a2a_app, build_chat_app
from .tool import (
    Tool,
    ToolExecutionResult,
    build_tool_messages,
    execute_tool_calls,
    extract_final_agent_forward,
    normalize_tool_name,
)
from .utils import (
    _set_genai_request_params,
    _set_genai_usage,
    apply_terminology_hint,
    extract_last_user_question,
    extract_parent_span_context,
    extract_reasoning_text,
    extract_response_metadata,
    finish_reason_from_response,
    load_terminology,
    process_responses_stream,
    responses_to_message,
    set_generation_request_attributes,
    set_generation_response_attributes,
    set_root_span_input,
    set_root_span_output,
    to_jsonable,
    to_model_messages,
)

__all__ = [
    "Agent",
    "ContextLengthExceededError",
    "_set_genai_request_params",
    "_set_genai_usage",
]

llm_logger = logging.getLogger("LLM")
_tracer = trace.get_tracer(__name__)

_VERIFIED_OK_TEXT = "câu trả lời chính xác"
_REVISED_ANSWER_PREFIX = "Câu trả lời đã sửa lại:"
_STREAM_QUEUE_POLL_INTERVAL = 0.05


@dataclass
class _PreparedTurn:
    """Ngữ cảnh đã chuẩn hóa và khởi tạo một lần cho toàn bộ vòng lặp của một request."""

    messages: list[dict[str, Any]]
    base_system_message: str
    request_meta: dict[str, Any]
    options: RequestOptions
    tool_defines_json: str
    structured_tools: dict[str, BaseTool]
    model: Any
    parent_span_context: Context | None
    root_span: Any
    user_question: str


def _register_initial_tools(
    tools: Mapping[str, Any] | Sequence[Any] | None,
) -> dict[str, Tool]:
    """Chuẩn hóa danh sách tool truyền vào constructor thành map theo tên và chặn trùng lặp."""
    registry: dict[str, Tool] = {}
    items = tools.values() if isinstance(tools, Mapping) else (tools or ())
    for item in items:
        tool_item = item if isinstance(item, Tool) else Tool.from_function(item)
        if tool_item.tool_name in registry:
            raise KeyError(f"❌ Tool trùng lặp: {tool_item.tool_name}")
        registry[tool_item.tool_name] = tool_item
    return registry


def _format_assistant_for_history(
    message: dict[str, Any],
    reasoning_content: str,
) -> dict[str, Any]:
    """Gắn khối `<think>...</think>` cho bản lưu ngữ cảnh LLM khi lượt trả lời có suy luận."""
    if reasoning_content and reasoning_content.strip():
        return {
            **message,
            "content": f"<think>\n{reasoning_content}\n</think>\n\n{message['content']}",
        }
    return message


def _format_sse(payload: dict[str, Any]) -> str:
    """Đóng gói một payload dict thành thông điệp Server-Sent Events."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class Agent:
    """Điều phối hội thoại LLM kết hợp công cụ Python cục bộ, MCP server và remote agent A2A.

    Agent hỗ trợ hai chế độ gọi (`invoke` trả JSON danh sách message mới và `stream_invoke`
    phát SSE theo thời gian thực), nạp MCP server từ file `.mcp.json` (hoặc tham số danh sách
    trực tiếp), và có thể xuất thành dịch vụ HTTP chat hoặc remote agent chuẩn A2A.

    Attributes:
        openai_client: Client async tương thích OpenAI dùng làm lớp vận chuyển gọi LLM.
        model_name: Tên mô hình LLM sử dụng.
        temperature: Độ ngẫu nhiên mặc định khi sinh văn bản.
        get_system_message: Hàm nhận `meta` của request và trả về system prompt tương ứng.
        reasoning_effort: Mức suy luận mặc định gửi tới model hoặc backend vLLM.
        stream: Bật streaming nội bộ cho `invoke`. Tự tắt khi cấu hình `verify_prompt`.
        tools: Bảng ánh xạ `tool_name -> Tool` đã đăng ký từ hàm cục bộ, MCP và A2A.
        postprocess_func: Hàm hậu xử lý văn bản trả lời trước khi lưu và phát ra ngoài.
        verify_prompt: Prompt mẫu dùng kiểm tra lại câu trả lời ở chế độ không stream.
        mcp_config_file: Đường dẫn file cấu hình `.mcp.json` chuẩn `{"mcpServers": {...}}`.
        mcp_servers_config: Dictionary cấu hình MCP chuẩn `{"mcpServers": {...}}` truyền trực tiếp.
        stdio_mcp_server_commands: Danh sách cấu hình khởi chạy STDIO MCP server.
        sse_mcp_server_urls: Danh sách URL SSE MCP server.
        streamable_http_mcp_server_urls: Danh sách URL Streamable HTTP MCP server.
        remote_agent_urls: Danh sách URL remote agent A2A được cung cấp qua tool `call_agent`.
        default_allowed_agents: Danh sách tên remote agent luôn được phép truy cập cục bộ.
        terminology_file: Đường dẫn file JSON chứa bảng thuật ngữ và từ viết tắt.
    """

    def __init__(
        self,
        openai_client: AsyncOpenAI,
        model_name: str,
        temperature: float,
        get_system_message: Callable[[dict[str, Any]], str],
        top_k: int | None = None,
        top_p: float | None = None,
        min_p: float | None = None,
        presence_penalty: float | None = None,
        frequency_penalty: float | None = None,
        repetition_penalty: float | None = None,
        reasoning_effort: str = "",
        stream: bool = False,
        tools: Mapping[str, Any] | Sequence[Any] | None = None,
        postprocess_func: Callable[[str], str] = lambda text: text,
        verify_prompt: str = "",
        mcp_config_file: str | None = None,
        mcp_servers_config: Mapping[str, Any] | None = None,
        stdio_mcp_server_commands: Sequence[list[Any]] | None = None,
        sse_mcp_server_urls: Sequence[str] | None = None,
        streamable_http_mcp_server_urls: Sequence[str] | None = None,
        remote_agent_urls: Sequence[str] | None = None,
        default_allowed_agents: Sequence[str] | None = None,
        terminology_file: str = "terminology.json",
    ) -> None:
        self.openai_client = openai_client
        self.model_name = model_name
        self.temperature = temperature
        self.top_k = top_k
        self.top_p = top_p
        self.min_p = min_p
        self.presence_penalty = presence_penalty
        self.frequency_penalty = frequency_penalty
        self.repetition_penalty = repetition_penalty
        self.get_system_message = get_system_message
        self.reasoning_effort = reasoning_effort
        self.stream = False if verify_prompt else stream
        self.tools = _register_initial_tools(tools)
        self.postprocess_func = postprocess_func
        self.verify_prompt = verify_prompt
        self.mcp_config_file = mcp_config_file
        self.mcp_servers_config = mcp_servers_config
        self.stdio_mcp_server_commands = list(stdio_mcp_server_commands or ())
        self.sse_mcp_server_urls = list(sse_mcp_server_urls or ())
        self.streamable_http_mcp_server_urls = list(streamable_http_mcp_server_urls or ())
        self.remote_agent_urls = list(remote_agent_urls or ())
        self.default_allowed_agents = list(default_allowed_agents or ())
        self.terminology_file = terminology_file
        self.mcp_servers: list[Any] = []
        self.abbr: dict[str, str] = {}
        self.a2a_client: CustomA2AClient | None = None

    @classmethod
    async def create(cls, *args: Any, **kwargs: Any) -> "Agent":
        """Khởi tạo `Agent` cùng bảng thuật ngữ, các MCP server và kết nối remote agent A2A.

        Dùng factory async này thay cho `__init__` để mở kết nối bất đồng bộ tới MCP và A2A.

        Raises:
            KeyError: Khi phát hiện tên tool trùng lặp giữa các nguồn đăng ký.
        """
        instance = cls(*args, **kwargs)
        instance.abbr = load_terminology(instance.terminology_file)

        configured_specs: list[MCPServerSpec] = []
        if instance.mcp_config_file:
            configured_specs.extend(load_mcp_servers_config(instance.mcp_config_file))
        if instance.mcp_servers_config is not None:
            configured_specs.extend(parse_mcp_servers_config(instance.mcp_servers_config))

        for spec in configured_specs:
            if spec.disabled:
                log_disabled_mcp_server(spec.name)
                continue
            await instance._register_mcp_client(create_mcp_client, spec.transport, spec.name, spec)

        for command in instance.stdio_mcp_server_commands:
            await instance._register_mcp_client(STDIOMCPClient.create, "stdio", command, *command)
        for url in instance.sse_mcp_server_urls:
            await instance._register_mcp_client(SSEMCPClient.create, "SSE", url, url)
        for url in instance.streamable_http_mcp_server_urls:
            await instance._register_mcp_client(
                StreamableHTTPMCPClient.create, "Streamable HTTP", url, url
            )

        try:
            instance.a2a_client = await CustomA2AClient.create(
                a2a_server_urls=instance.remote_agent_urls
            )
            conflict = set(instance.tools) & set(instance.a2a_client.tools)
            if conflict:
                raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")
            instance.tools.update(instance.a2a_client.tools)
        except Exception:
            logging.error(
                f"❌ Thêm remote agent thất bại: {instance.remote_agent_urls}\n"
                f"{traceback.format_exc()}"
            )
            raise

        return instance

    async def _register_mcp_client(
        self,
        factory: Callable[..., Any],
        label: str,
        target: Any,
        *args: Any,
    ) -> None:
        """Kết nối một MCP server, kiểm tra xung đột tên tool và đóng kết nối nếu xảy ra lỗi."""
        client = None
        try:
            client = await factory(*args)
            conflict = set(self.tools) & set(client.tools)
            if conflict:
                raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")
            self.mcp_servers.append(client)
            self.tools.update(client.tools)
            logging.info(
                f"✅ Đã thêm {label} MCP server: {target} với tools: {list(client.tools.keys())}"
            )
        except Exception:
            logging.error(
                f"❌ Thêm {label} MCP server thất bại: {target}\n{traceback.format_exc()}"
            )
            if client is not None:
                await client.close()
            raise

    def get_filtered_tools(self, effective_allowed_agents: list[str]) -> dict[str, Tool]:
        """Trả về bảng tool đã lọc riêng `call_agent` theo danh sách remote agent được phép gọi."""
        filtered_tools = {
            name: item for name, item in self.tools.items() if name != "call_agent"
        }
        filtered_tools.update(self.a2a_client.get_filtered_tools(effective_allowed_agents))
        return filtered_tools

    def _default_request_options(self) -> RequestOptions:
        """Tạo snapshot tham số sampling mặc định từ cấu hình hiện tại của `Agent`."""
        return RequestOptions(
            temperature=self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            min_p=self.min_p,
            presence_penalty=self.presence_penalty,
            frequency_penalty=self.frequency_penalty,
            repetition_penalty=self.repetition_penalty,
            reasoning_effort=self.reasoning_effort,
            effective_allowed_agents=list(self.default_allowed_agents),
        )

    def _prepare_turn(
        self,
        messages: Sequence[dict[str, Any]],
        meta: dict[str, Any] | None,
        on_chunk: Callable[[str], None] | None = None,
    ) -> _PreparedTurn:
        """Sao chép input, chuẩn hóa tham số request, dựng model LangChain và ngữ cảnh OTel.

        `base_system_message`, `tool_defines_json` và `structured_tools` được tính đúng một lần
        cho toàn bộ request để tránh gọi trùng MLflow/serialize lặp lại qua nhiều vòng tool call.
        """
        turn_messages = [dict(message) for message in messages]
        request_meta = dict(meta) if meta else {}
        options = parse_request_options(
            request_meta,
            self._default_request_options(),
            self.default_allowed_agents,
        )
        request_meta["_effective_allowed_agents"] = options.effective_allowed_agents
        if on_chunk is not None:
            request_meta["_on_chunk"] = on_chunk

        filtered_tools = self.get_filtered_tools(options.effective_allowed_agents)
        tool_defines_json = json.dumps(
            to_jsonable([item.tool_define for item in filtered_tools.values()]),
            ensure_ascii=False,
        )
        structured_tools = {
            name: item.to_structured_tool(meta=request_meta)
            for name, item in filtered_tools.items()
        }
        model = build_chat_model(
            openai_client=self.openai_client,
            model_name=self.model_name,
            options=options,
            structured_tools=list(structured_tools.values()),
        )

        base_system_message = self.get_system_message(request_meta)
        if base_system_message:
            turn_messages.insert(0, {"role": "system", "content": base_system_message})

        user_question = extract_last_user_question(turn_messages)
        root_span = trace.get_current_span()
        set_root_span_input(root_span, user_question, request_meta)

        return _PreparedTurn(
            messages=turn_messages,
            base_system_message=base_system_message,
            request_meta=request_meta,
            options=options,
            tool_defines_json=tool_defines_json,
            structured_tools=structured_tools,
            model=model,
            parent_span_context=extract_parent_span_context(request_meta),
            root_span=root_span,
            user_question=user_question,
        )

    def _step_verify_answer(
        self,
        messages: list[dict[str, Any]],
        llm_answer: str,
    ) -> tuple[bool, str]:
        """Thực hiện một bước kiểm chứng câu trả lời bằng `verify_prompt`.

        Returns:
            tuple: `(should_stop, updated_llm_answer)`.
        """
        message_content = messages[-1]["content"]
        if not llm_answer:
            messages[-1] = {
                "role": "system",
                "content": self.verify_prompt.format(answer=message_content),
            }
            return False, message_content

        stripped = message_content.strip()
        if stripped.strip(".").lower() == _VERIFIED_OK_TEXT:
            messages[-1]["content"] = llm_answer
            return True, llm_answer

        if stripped.startswith(_REVISED_ANSWER_PREFIX):
            revised = stripped.removeprefix(_REVISED_ANSWER_PREFIX).strip()
            if revised == llm_answer:
                messages[-1] = {"role": "assistant", "content": llm_answer, "tool_calls": []}
                return True, llm_answer
            messages[-1] = {
                "role": "system",
                "content": self.verify_prompt.format(answer=revised),
            }
            return False, revised

        messages[-1] = {"role": "system", "content": "Hãy trả lời đúng định dạng"}
        return False, llm_answer

    def _apply_tool_results(
        self,
        results: list[ToolExecutionResult],
        messages: list[dict[str, Any]],
        new_messages: list[dict[str, Any]],
        step_logs: list[str] | None = None,
    ) -> tuple[list[ToolExecutionResult], bool]:
        """Ghi nhận kết quả tool theo thứ tự gốc và dừng sớm nếu remote agent trả lời cuối."""
        applied: list[ToolExecutionResult] = []
        for result in results:
            llm_message, client_message = build_tool_messages(result)
            messages.append(llm_message)
            new_messages.append(client_message)
            applied.append(result)

            if step_logs is not None:
                step_logs.append(
                    f'Gọi tool "{result.name}" với tham số {result.formatted_arguments}: '
                    f"{result.elapsed_seconds:.4f}s"
                )

            forwarded = extract_final_agent_forward(
                result, self.a2a_client.build_announcement_prefix
            )
            if forwarded is not None:
                assistant_message = {"role": "assistant", "content": forwarded, "tool_calls": []}
                new_messages.append(assistant_message)
                messages.append(dict(assistant_message))
                if step_logs is not None:
                    llm_logger.debug(
                        "\n\tForward trực tiếp kết quả từ remote agent cho người dùng."
                        f"\n\tMessages: {json.dumps(to_jsonable(messages), ensure_ascii=False)}"
                    )
                    step_logs.append("Forward trực tiếp kết quả từ remote agent cho người dùng.")
                return applied, True

        return applied, False

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Gọi LLM, thực thi tuần tự các vòng tool call và trả về danh sách message mới.

        Args:
            messages: Lịch sử hội thoại đầu vào (không bị mutate).
            meta: Metadata theo request (ví dụ `allowed_agents`, `session_id`, tham số sampling).

        Returns:
            list[dict]: Các message phát sinh trong lượt xử lý, giữ `additional_data` trên tool
            message khi có.
        """
        turn = self._prepare_turn(messages, meta)
        llm_answer = ""
        new_messages: list[dict[str, Any]] = []
        started_at = time.perf_counter()
        step_logs: list[str] = []

        while True:
            step_started_at = time.perf_counter()
            apply_terminology_hint(turn.messages, turn.base_system_message, self.abbr)
            serialized_messages = to_jsonable(turn.messages)
            model_messages = to_model_messages(serialized_messages)

            with _tracer.start_as_current_span(
                "generate-response", context=turn.parent_span_context
            ) as span:
                set_generation_request_attributes(
                    span,
                    model_name=self.model_name,
                    api_base=str(self.openai_client.base_url),
                    options=turn.options,
                    is_streaming=self.stream,
                    tool_defines_json=turn.tool_defines_json,
                    serialized_messages=serialized_messages,
                    user_question=turn.user_question,
                    meta=turn.request_meta,
                )

                request_started_at = time.perf_counter()
                if self.stream:
                    request_started_wall = time.time()
                    try:
                        (
                            reasoning_content,
                            message,
                            first_response_time,
                            end_response_time,
                            stream_meta,
                        ) = await process_responses_stream(
                            turn.model.astream(model_messages),
                            postprocess_func=self.postprocess_func,
                            print_output=False,
                        )
                    except APIStatusError as error:
                        if is_context_length_error(error):
                            raise ContextLengthExceededError() from error
                        raise

                    tool_calls = message["tool_calls"]
                    finish_reason = stream_meta["finish_reason"]
                    first_token_wall = (
                        request_started_wall + (first_response_time - request_started_at)
                        if first_response_time is not None
                        else None
                    )
                    set_generation_response_attributes(
                        span,
                        response_id=stream_meta["response_id"],
                        response_model=stream_meta["model"],
                        finish_reason=finish_reason,
                        reasoning_content=reasoning_content,
                        message=message,
                        usage_tokens=(
                            stream_meta["input_tokens"],
                            stream_meta["output_tokens"],
                            stream_meta["total_tokens"],
                        ),
                        first_token_wall=first_token_wall,
                    )
                else:
                    try:
                        response = await turn.model.ainvoke(model_messages)
                    except APIStatusError as error:
                        if is_context_length_error(error):
                            raise ContextLengthExceededError() from error
                        raise

                    first_response_time = end_response_time = time.perf_counter()
                    reasoning_content, content, tool_calls = responses_to_message(
                        response, self.postprocess_func
                    )
                    message = {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": tool_calls,
                    }
                    finish_reason = finish_reason_from_response(response, bool(tool_calls))
                    response_id, response_model, usage_tokens = extract_response_metadata(response)
                    set_generation_response_attributes(
                        span,
                        response_id=response_id,
                        response_model=response_model,
                        finish_reason=finish_reason,
                        reasoning_content=reasoning_content,
                        message=message,
                        usage_tokens=usage_tokens,
                    )

            if finish_reason == "length":
                raise ContextLengthExceededError()

            turn.messages.append(_format_assistant_for_history(message, reasoning_content))
            new_messages.append(message)

            first_token_at = (
                first_response_time if first_response_time is not None else end_response_time
            )
            step_logs.append(f"Phản hồi từ LLM: {time.perf_counter() - step_started_at:.4f}s")
            if llm_logger.isEnabledFor(logging.DEBUG):
                llm_logger.debug(
                    f"\n\tBắt đầu phản hồi: {first_token_at - request_started_at:.4f}s"
                    f"\n\tTổng thời gian: {end_response_time - request_started_at:.4f}s"
                    f"\n\tTemperature: {turn.options.temperature}"
                    f"\n\tReasoning effort: {turn.options.reasoning_effort}"
                    f"\n\tMetadata: {turn.request_meta}"
                    f"\n\tTools: {turn.tool_defines_json}"
                    f"\n\tMessages: {json.dumps(to_jsonable(turn.messages), ensure_ascii=False)}"
                )

            if not tool_calls:
                if self.stream or not self.verify_prompt:
                    break
                should_stop, llm_answer = self._step_verify_answer(turn.messages, llm_answer)
                if should_stop:
                    break
                continue

            results = await execute_tool_calls(
                tool_calls,
                turn.structured_tools,
                turn.request_meta,
                turn.parent_span_context,
                _tracer,
            )
            _, should_stop = self._apply_tool_results(
                results, turn.messages, new_messages, step_logs
            )
            if should_stop:
                break

        steps_detail = "\n\t".join(step_logs)
        llm_logger.info(
            f"Câu hỏi: {turn.user_question} | "
            f"Tổng thời gian: {time.perf_counter() - started_at:.4f}s\n\t{steps_detail}"
        )
        set_root_span_output(turn.root_span, new_messages)
        return to_jsonable(new_messages)

    async def stream_invoke(
        self,
        messages: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """Stream từng token, suy luận, trạng thái thực thi tool và kết quả cuối dưới dạng SSE."""
        token_queue: asyncio.Queue[str] = asyncio.Queue()
        turn = self._prepare_turn(messages, meta, on_chunk=token_queue.put_nowait)
        new_messages: list[dict[str, Any]] = []

        while True:
            apply_terminology_hint(turn.messages, turn.base_system_message, self.abbr)
            serialized_messages = to_jsonable(turn.messages)
            model_messages = to_model_messages(serialized_messages)
            reasoning_content = ""
            message_content = ""

            with _tracer.start_as_current_span(
                "generate-response", context=turn.parent_span_context
            ) as span:
                set_generation_request_attributes(
                    span,
                    model_name=self.model_name,
                    api_base=str(self.openai_client.base_url),
                    options=turn.options,
                    is_streaming=True,
                    tool_defines_json=turn.tool_defines_json,
                    serialized_messages=serialized_messages,
                    user_question=turn.user_question,
                    meta=turn.request_meta,
                )

                first_token_wall: float | None = None
                final_response: AIMessageChunk | None = None

                try:
                    async for chunk in turn.model.astream(model_messages):
                        text_delta = chunk.text
                        reasoning_delta = extract_reasoning_text(chunk.content_blocks)
                        if (
                            reasoning_delta
                            or text_delta
                            or chunk.tool_call_chunks
                            or chunk.tool_calls
                        ) and first_token_wall is None:
                            first_token_wall = time.time()
                        if text_delta:
                            message_content += text_delta
                            yield _format_sse({"type": "token", "content": text_delta})
                        if reasoning_delta:
                            reasoning_content += reasoning_delta
                            yield _format_sse({"type": "reasoning", "content": reasoning_delta})
                        final_response = chunk if final_response is None else final_response + chunk
                except APIStatusError as error:
                    if is_context_length_error(error):
                        span.set_status(
                            trace.Status(trace.StatusCode.ERROR, "Context length exceeded")
                        )
                        yield _format_sse({"type": "error", "detail": "Context length exceeded"})
                        return
                    raise

                _, _, tool_calls = responses_to_message(final_response, self.postprocess_func)
                finish_reason = finish_reason_from_response(final_response, bool(tool_calls))
                message = {
                    "role": "assistant",
                    "content": self.postprocess_func(message_content).strip(),
                    "tool_calls": tool_calls,
                }
                response_id, response_model, usage_tokens = extract_response_metadata(
                    final_response
                )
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
                yield _format_sse({"type": "error", "detail": "Context length exceeded"})
                return

            turn.messages.append(_format_assistant_for_history(message, reasoning_content))
            new_messages.append(message)

            if not tool_calls:
                break

            yield _format_sse(
                {
                    "type": "tool_start",
                    "tools": [
                        normalize_tool_name(tool_call.function.name) for tool_call in tool_calls
                    ],
                }
            )

            tool_task = asyncio.create_task(
                execute_tool_calls(
                    tool_calls,
                    turn.structured_tools,
                    turn.request_meta,
                    turn.parent_span_context,
                    _tracer,
                )
            )
            while not tool_task.done():
                try:
                    chunk_text = await asyncio.wait_for(
                        token_queue.get(), timeout=_STREAM_QUEUE_POLL_INTERVAL
                    )
                    yield _format_sse({"type": "token", "content": chunk_text})
                except asyncio.TimeoutError:
                    pass

            while not token_queue.empty():
                yield _format_sse({"type": "token", "content": token_queue.get_nowait()})

            results = await tool_task
            applied, should_stop = self._apply_tool_results(results, turn.messages, new_messages)
            for item in applied:
                yield _format_sse({"type": "tool_result", "name": item.name, "result": item.content})
            if should_stop:
                break

        set_root_span_output(turn.root_span, new_messages)
        yield _format_sse({"type": "done", "new_messages": to_jsonable(new_messages)})
        yield "data: [DONE]\n\n"

    async def close(self) -> None:
        """Đóng toàn bộ kết nối tới các MCP server đang hoạt động."""
        for mcp_server in self.mcp_servers:
            await mcp_server.close()

    def get_remote_agent_instance(self, agent_card: AgentCard) -> Any:
        """Trả về ứng dụng Starlette phục vụ agent này theo giao thức A2A."""
        return build_a2a_app(self, agent_card)

    def get_chat_server_instance(self) -> FastAPI:
        """Trả về FastAPI sub-app phục vụ các endpoint HTTP chat."""
        return build_chat_app(self)
