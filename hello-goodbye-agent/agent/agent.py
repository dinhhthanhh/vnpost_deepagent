"""Lớp điều phối trung tâm `Agent` kết nối đồ thị LangGraph, model LangChain, MCP và A2A."""

import json
import logging
import time
import traceback
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any

from a2a.types import AgentCard
from fastapi import FastAPI
from langgraph.errors import GraphRecursionError
from openai import AsyncOpenAI
from opentelemetry import trace

from .a2a_client import CustomA2AClient
from .graph import AgentContext, AgentState, DEFAULT_RECURSION_LIMIT, build_agent_graph
from .mcp_client import (
    MCPServerSpec,
    SSEMCPClient,
    STDIOMCPClient,
    StreamableHTTPMCPClient,
    create_mcp_client,
    load_mcp_servers_config,
    parse_mcp_servers_config,
)
from .model import (
    ContextLengthExceededError,
    RequestOptions,
    build_chat_model,
    parse_request_options,
)
from .servers import build_a2a_app, build_chat_app
from .tool import Tool
from .utils import (
    _set_genai_request_params,
    _set_genai_usage,
    extract_last_user_question,
    extract_parent_span_context,
    load_terminology,
    set_root_span_input,
    set_root_span_output,
    to_jsonable,
)

__all__ = [
    "Agent",
    "ContextLengthExceededError",
    "_set_genai_request_params",
    "_set_genai_usage",
]

llm_logger = logging.getLogger("LLM")
_tracer = trace.get_tracer(__name__)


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


def _format_sse(payload: dict[str, Any]) -> str:
    """Đóng gói một payload dict thành thông điệp Server-Sent Events."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class Agent:
    """Điều phối hội thoại LLM kết hợp công cụ Python cục bộ, MCP server và remote agent A2A.

    Cả `invoke` (trả JSON danh sách message mới) và `stream_invoke` (phát SSE theo thời gian
    thực) đều chạy trên cùng một đồ thị `StateGraph` được biên dịch một lần tại `self.graph`.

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
        recursion_limit: Số bước thực thi tối đa của `StateGraph` cho mỗi request.
        graph: Đồ thị LangGraph đã biên dịch dùng chung cho mọi request.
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
        recursion_limit: int = DEFAULT_RECURSION_LIMIT,
    ) -> None:
        if isinstance(recursion_limit, bool) or recursion_limit < 2:
            raise ValueError("recursion_limit phải là số nguyên lớn hơn hoặc bằng 2.")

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
        self.recursion_limit = recursion_limit
        self.mcp_servers: list[Any] = []
        self.abbr: dict[str, str] = {}
        self.a2a_client: CustomA2AClient | None = None
        self.graph = build_agent_graph()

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
                logging.info("⏭️ Bỏ qua MCP server đang tắt: %s", spec.name)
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

    def _prepare_execution(
        self,
        messages: Sequence[dict[str, Any]],
        meta: dict[str, Any] | None,
        *,
        use_model_stream: bool,
        emit_stream_events: bool,
    ) -> tuple[AgentState, AgentContext, Any]:
        """Khởi tạo state ban đầu, `AgentContext` theo request và thuộc tính root span OTel."""
        turn_messages = [dict(message) for message in messages]
        request_meta = dict(meta) if meta else {}
        options = parse_request_options(
            request_meta,
            self._default_request_options(),
            self.default_allowed_agents,
        )
        request_meta["_effective_allowed_agents"] = options.effective_allowed_agents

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

        context = AgentContext(
            model=model,
            model_name=self.model_name,
            api_base=str(self.openai_client.base_url),
            options=options,
            base_system_message=base_system_message,
            tool_defines_json=tool_defines_json,
            structured_tools=structured_tools,
            request_meta=request_meta,
            parent_span_context=extract_parent_span_context(request_meta),
            user_question=user_question,
            use_model_stream=use_model_stream,
            emit_stream_events=emit_stream_events,
            verify_prompt=self.verify_prompt,
            abbreviations=self.abbr,
            postprocess_func=self.postprocess_func,
            build_announcement_prefix=self.a2a_client.build_announcement_prefix,
            tracer=_tracer,
            logger=llm_logger,
        )
        if emit_stream_events:
            # `to_structured_tool()` giữ tham chiếu tới `request_meta`, nên gắn callback tại đây
            # cho phép remote agent A2A đẩy token thẳng vào `runtime.stream_writer` của đồ thị.
            request_meta["_on_chunk"] = context.emit_remote_chunk

        initial_state: AgentState = {
            "messages": turn_messages,
            "new_messages": [],
            "pending_tool_calls": [],
            "verified_answer": "",
            "should_stop": False,
            "step_logs": [],
        }
        return initial_state, context, root_span

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Chạy `StateGraph` tới khi hoàn tất và trả về danh sách message mới phát sinh.

        Args:
            messages: Lịch sử hội thoại đầu vào (không bị mutate).
            meta: Metadata theo request (ví dụ `allowed_agents`, `session_id`, tham số sampling).

        Returns:
            list[dict]: Các message phát sinh trong lượt xử lý, giữ `additional_data` trên tool
            message khi có.
        """
        initial_state, context, root_span = self._prepare_execution(
            messages,
            meta,
            use_model_stream=self.stream,
            emit_stream_events=False,
        )
        started_at = time.perf_counter()
        final_state = await self.graph.ainvoke(
            initial_state,
            context=context,
            config={"recursion_limit": self.recursion_limit},
        )
        steps_detail = "\n\t".join(final_state["step_logs"])
        llm_logger.info(
            f"Câu hỏi: {context.user_question} | "
            f"Tổng thời gian: {time.perf_counter() - started_at:.4f}s\n\t{steps_detail}"
        )
        new_messages = final_state["new_messages"]
        set_root_span_output(root_span, new_messages)
        return to_jsonable(new_messages)

    async def stream_invoke(
        self,
        messages: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """Chạy `StateGraph` ở chế độ stream và phát SSE (`token`, `reasoning`, tool, `done`)."""
        initial_state, context, root_span = self._prepare_execution(
            messages,
            meta,
            use_model_stream=True,
            emit_stream_events=True,
        )
        final_state = initial_state
        try:
            async for mode, data in self.graph.astream(
                initial_state,
                context=context,
                config={"recursion_limit": self.recursion_limit},
                stream_mode=["custom", "values"],
            ):
                if mode == "custom":
                    yield _format_sse(data)
                elif mode == "values":
                    final_state = data
        except ContextLengthExceededError:
            yield _format_sse({"type": "error", "detail": "Context length exceeded"})
            return
        except GraphRecursionError:
            yield _format_sse({"type": "error", "detail": "Maximum agent steps exceeded"})
            return

        new_messages = final_state["new_messages"]
        set_root_span_output(root_span, new_messages)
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
